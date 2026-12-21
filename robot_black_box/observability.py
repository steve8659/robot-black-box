"""Opt-in HTTP metrics and request logs for the telemetry API."""

import json
import logging
import os
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest, multiprocess
from starlette.middleware.base import RequestResponseEndpoint

STANDARD_METHODS = {"GET", "POST", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"}


def install_http_metrics(app: FastAPI) -> None:
    registry = CollectorRegistry()
    logger = logging.getLogger("uvicorn.error")
    requests = Counter(
        "robot_black_box_http_requests_total", "Completed API requests",
        ("method", "route", "status"), registry=registry,
    )
    durations = Histogram(
        "robot_black_box_http_request_duration_seconds", "API response time in seconds",
        ("method", "route"), registry=registry,
    )

    @app.get("/internal/metrics", include_in_schema=False)
    def metrics() -> Response:
        scrape_registry = registry
        if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
            scrape_registry = CollectorRegistry()
            multiprocess.MultiProcessCollector(scrape_registry)  # type: ignore[no-untyped-call]
        return Response(generate_latest(scrape_registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    @app.middleware("http")
    async def record_api_metrics(request: Request, call_next: RequestResponseEndpoint) -> Response:
        if not request.url.path.startswith("/api/"):
            return await call_next(request)

        started = perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            elapsed = perf_counter() - started
            route = getattr(request.scope.get("route"), "path", "unmatched")
            method = request.method if request.method in STANDARD_METHODS else "OTHER"
            requests.labels(method, route, status).inc()
            durations.labels(method, route).observe(elapsed)
            if (method == "POST" and route == "/api/runs") or status >= 500:
                logger.info("%s", json.dumps({
                    "event": "telemetry_http_request",
                    "method": method,
                    "route": route,
                    "status": status,
                    "duration_ms": round(elapsed * 1000, 3),
                }, separators=(",", ":")))
