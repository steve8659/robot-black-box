"""Submit a fresh synthetic run and verify queue, API, and cited summary."""

from argparse import ArgumentParser
import json
from os import environ
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from projects.simulation_queue.postgres_queue import PostgresSimulationQueue


def verify_queued_replay(job_id: str, timeout: int) -> dict:
    api = environ["QUEUE_INGEST_URL"].rstrip("/")
    connection = build_opener(ProxyHandler({}))
    deadline = monotonic() + timeout

    def get_json(path: str) -> dict | None:
        try:
            with connection.open(f"{api}{path}", timeout=5) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 404:
                return None
            raise

    with PostgresSimulationQueue(environ["DATABASE_URL"]) as queue:
        if not queue.submit(job_id, seed=42, drop_imu=True):
            raise RuntimeError("smoke test requires a fresh job ID")
        while monotonic() < deadline:
            status = queue.status(job_id)
            if status["state"] == "failed" or status["delivery_state"] == "dead":
                raise RuntimeError(f"smoke job failed: {status['state']}/{status['delivery_state']}")
            if status["state"] == "completed" and status["delivery_state"] == "delivered":
                result = get_json(f"/api/runs/{job_id}/summary")
                if result is not None:
                    break
            sleep(0.5)
        else:
            raise TimeoutError(f"no completed cited summary for {job_id} within {timeout} seconds")

    recording = get_json(f"/api/runs/{job_id}")
    if recording is None or recording["run_id"] != job_id or recording["sample_count"] != 585:
        raise RuntimeError("smoke recording did not contain the expected 585 readings")
    summary = result["summary"]
    claims = summary["claims"]
    if summary["status"] != "incident" or len(claims) != 1:
        raise RuntimeError("smoke summary did not report exactly one incident finding")
    finding = claims[0]
    if (finding["kind"], finding["channel"], finding["count"], finding["first_sequence"],
            finding["last_sequence"]) != ("sequence_dropout", "imu", 15, 40, 54):
        raise RuntimeError("smoke summary did not report the expected IMU dropout")
    cited = {row["id"]: row for row in result["readings"]}
    bounds = [cited[reading_id]["sequence"] for reading_id in finding["citation_ids"]]
    if bounds != [39, 55]:
        raise RuntimeError("smoke summary did not cite both observed boundaries")
    return {
        "run_id": job_id, "state": status["state"], "delivery_state": status["delivery_state"],
        "sample_count": recording["sample_count"], "missing_imu_readings": finding["count"],
        "bounding_sequences": bounds, "summary_source": result["source"],
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--job-id", default=f"smoke-{uuid4().hex}")
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 300:
        parser.error("--timeout must be between 1 and 300 seconds")
    print(json.dumps(verify_queued_replay(args.job_id, args.timeout)), flush=True)


if __name__ == "__main__":
    main()
