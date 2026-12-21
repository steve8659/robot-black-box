import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, cast

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError

from .models import MAX_SAFE_INTEGER, Channel, Recording, RunId, RunSummary, Sample
from .storage import RecordingConflictError, TelemetryStore

WindowBound = Annotated[int | None, Query(ge=0, le=MAX_SAFE_INTEGER)]


def get_store(request: Request) -> TelemetryStore:
    return cast(TelemetryStore, request.app.state.store)


Store = Annotated[TelemetryStore, Depends(get_store)]


def create_app(
    database_url: str | None = None,
    *,
    demo_recordings_dir: Path | None = None,
    enable_ingest: bool | None = None,
    explorer_dir: Path | None = None,
) -> FastAPI:
    if enable_ingest is None:
        enable_ingest = os.environ.get("ENABLE_INGEST", "true").lower() in {"true", "1", "yes", "on"}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configured_url = database_url or os.environ.get("DATABASE_URL")
        if not configured_url:
            raise RuntimeError("DATABASE_URL must be set to a PostgreSQL connection string")
        pool_size = int(os.environ.get("APP_DB_POOL_SIZE", "4"))
        if pool_size < 1:
            raise RuntimeError("APP_DB_POOL_SIZE must be a positive integer")
        store = TelemetryStore(configured_url, pool_size=pool_size)
        try:
            store.initialize()
            configured_demo_dir = demo_recordings_dir
            if configured_demo_dir is None and os.environ.get("DEMO_RECORDINGS_DIR"):
                configured_demo_dir = Path(os.environ["DEMO_RECORDINGS_DIR"])
            if configured_demo_dir is not None:
                recordings = sorted(configured_demo_dir.glob("run-*.json"))
                if not recordings:
                    raise RuntimeError(f"No demo recordings were found in {configured_demo_dir}")
                for path in recordings:
                    store.upload(Recording.model_validate_json(path.read_bytes()))
            app.state.store = store
            yield
        finally:
            store.close()

    app = FastAPI(title="Robot Black Box", version="0.1.0", lifespan=lifespan)
    if os.environ.get("ENABLE_METRICS", "").lower() in {"1", "true"}:
        from .observability import install_http_metrics

        install_http_metrics(app)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
        details = [
            {field: issue[field] for field in ("type", "loc", "msg")}
            for issue in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    @app.exception_handler(OperationalError)
    async def database_unavailable(_request: Request, _error: OperationalError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "Telemetry storage unavailable"})

    @app.get("/api/health")
    def health(store: Store) -> dict[str, str]:
        store.check_health()
        return {"status": "ok"}

    @app.get("/api/runs")
    def list_runs(store: Store) -> list[RunSummary]:
        return store.list_runs()

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: RunId, store: Store) -> RunSummary:
        recording = store.get_run(run_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return recording

    @app.get("/api/runs/{run_id}/samples")
    def get_samples(
        run_id: RunId,
        store: Store,
        start_ns: WindowBound = None,
        end_ns: WindowBound = None,
        channel: Channel | None = None,
    ) -> list[Sample]:
        if start_ns is not None and end_ns is not None and start_ns > end_ns:
            raise HTTPException(status_code=422, detail="start_ns must be at or before end_ns")
        samples = store.get_samples(run_id, start_ns, end_ns, channel)
        if samples is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return samples

    if enable_ingest:
        @app.post("/api/runs", status_code=201, responses={200: {"model": RunSummary}})
        def upload(recording: Recording, store: Store, response: Response) -> RunSummary:
            try:
                summary, created = store.upload(recording)
            except RecordingConflictError as error:
                raise HTTPException(
                    status_code=409, detail="Run ID already exists with different telemetry"
                ) from error
            response.status_code = 201 if created else 200
            return summary

    if os.environ.get("ENABLE_INCIDENT_SUMMARIES", "").lower() in {"1", "true"}:
        @app.get("/api/runs/{run_id}/summary")
        def get_incident_summary(run_id: RunId, store: Store) -> dict[str, object]:
            summary = store.get_incident_summary(run_id)
            if summary is None:
                raise HTTPException(status_code=404, detail="Incident summary is not available")
            return summary

    web_root = Path(__file__).resolve().parent.parent / "web"
    if explorer_dir is not None:
        web_root = explorer_dir
    elif os.environ.get("RUN_EXPLORER_DIR"):
        web_root = Path(os.environ["RUN_EXPLORER_DIR"])
    if web_root.is_dir():
        app.mount("/", StaticFiles(directory=web_root, html=True), name="explorer")

    return app


app = create_app()
