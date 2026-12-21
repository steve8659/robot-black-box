FROM python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS source
WORKDIR /app
COPY pyproject.toml ./
COPY robot_black_box/ robot_black_box/

FROM source AS simulator
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir '.[simulation]'
RUN python -m robot_black_box.simulator --output-dir /generated

FROM simulator AS worker
COPY projects/simulation_queue/ projects/simulation_queue/
COPY projects/incident_summaries/ projects/incident_summaries/
COPY projects/telemetry_validation/benchmark.py projects/telemetry_validation/benchmark.py
USER 10001:10001
CMD ["python", "-m", "projects.simulation_queue.postgres_queue", "worker"]

FROM source AS app
RUN pip install --no-cache-dir .
COPY web/ web/
COPY --from=simulator /generated/run-001.json /generated/run-002.json /demo-recordings/
ENV DEMO_RECORDINGS_DIR=/demo-recordings
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "robot_black_box.api:app", "--host", "0.0.0.0", "--port", "8000"]
