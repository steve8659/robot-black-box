import os
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient

from robot_black_box.observability import install_http_metrics


def test_http_metrics_group_recordings_by_route_template():
    app = FastAPI()
    install_http_metrics(app)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict:
        return {"run_id": run_id}

    with TestClient(app) as client:
        assert client.get("/api/runs/run-123").status_code == 200
        assert client.get("/api/runs/run-456").status_code == 200
        response = client.get("/internal/metrics")

    assert response.status_code == 200
    assert 'robot_black_box_http_requests_total{method="GET",route="/api/runs/{run_id}",status="200"} 2.0' in response.text
    assert 'robot_black_box_http_request_duration_seconds_count{method="GET",route="/api/runs/{run_id}"} 2.0' in response.text
    assert "run-123" not in response.text and "run-456" not in response.text


def test_http_metrics_combine_separate_worker_processes(tmp_path):
    # The Prometheus library selects the multiprocess backend at import time.
    worker = """
from fastapi import FastAPI
from fastapi.testclient import TestClient
from robot_black_box.observability import install_http_metrics

app = FastAPI()
install_http_metrics(app)

@app.get('/api/health')
def health():
    return {'status': 'ok'}

with TestClient(app) as client:
    assert client.get('/api/health').status_code == 200
    print(client.get('/internal/metrics').text)
"""
    environment = dict(os.environ, PROMETHEUS_MULTIPROC_DIR=str(tmp_path))
    for expected in (1, 2):
        result = subprocess.run([sys.executable, "-c", worker], env=environment,
                                capture_output=True, text=True, check=True)
        assert f'robot_black_box_http_requests_total{{method="GET",route="/api/health",status="200"}} {expected}.0' in result.stdout
        assert f'robot_black_box_http_request_duration_seconds_count{{method="GET",route="/api/health"}} {expected}.0' in result.stdout
