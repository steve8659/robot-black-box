"""Publish database-backed queue metrics on the private Compose network."""

import os
import signal
from threading import Event

from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from projects.simulation_queue.postgres_queue import PostgresSimulationQueue


class QueueMetrics:
    def __init__(self, queue: PostgresSimulationQueue) -> None:
        self.queue = queue

    def collect(self):
        stats = self.queue.stats()

        for metric_name, summary_key, description in (
            ("robot_black_box_queue_jobs", "jobs_by_state", "Simulation jobs by state"),
            ("robot_black_box_queue_deliveries", "results_by_delivery_state", "Telemetry outbox items by state"),
        ):
            metric = GaugeMetricFamily(metric_name, description, labels=["state"])
            for state, count in stats[summary_key].items():
                metric.add_metric([state], count)
            yield metric

        yield CounterMetricFamily(
            "robot_black_box_queue_simulation_retries_total", "Additional simulation attempts",
            value=stats["simulation_retries"],
        )
        yield CounterMetricFamily(
            "robot_black_box_queue_delivery_retries_total", "Additional telemetry delivery attempts",
            value=stats["delivery_retries"],
        )
        mean_ms = stats["mean_simulation_ms"]
        if mean_ms is not None:
            yield GaugeMetricFamily(
                "robot_black_box_queue_mean_simulation_seconds", "Mean runtime of completed simulations",
                value=mean_ms / 1000,
            )


def main() -> None:
    database_url = os.environ["DATABASE_URL"]
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    with PostgresSimulationQueue(database_url) as queue:
        registry = CollectorRegistry()
        registry.register(QueueMetrics(queue))
        server, thread = start_http_server(9108, addr="0.0.0.0", registry=registry)
        try:
            stop.wait()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    main()
