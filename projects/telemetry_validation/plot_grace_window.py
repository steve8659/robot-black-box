"""Render the grace-window benchmark report as a standalone PNG."""

from argparse import ArgumentParser
from collections.abc import Mapping
from dataclasses import dataclass
import json
from pathlib import Path


METHOD_LABELS = {
    "immediate_gap": "Immediate",
    "grace_50_ms": "50 ms grace",
    "grace_200_ms": "200 ms grace",
    "grace_1000_ms": "1 s grace",
    "grace_5000_ms": "5 s grace",
    "replay_close": "Receiver close",
}


@dataclass(frozen=True)
class Result:
    method: str
    delay_seconds: float | None
    false_alerts: int
    detected_losses: int
    missed_losses: int
    flushed_losses: int


def results_from_report(report: Mapping) -> list[Result]:
    """Read true-loss timing and scoring for the configured detector methods."""
    results = []
    for method in METHOD_LABELS:
        scores = report["detectors"][method]
        dropout = scores["by_fault"]["sequence_dropout"]
        p95 = scores["capture_to_alert_ms"]["p95"]
        results.append(
            Result(
                method,
                None if p95 is None else p95 / 1_000,
                dropout["false_positives"],
                dropout["true_positives"],
                dropout["false_negatives"],
                scores.get("close_flush", {}).get("true_losses", 0),
            )
        )
    return results


def render(report: Mapping, output: Path) -> None:
    import altair as alt

    results = results_from_report(report)
    baseline = results[0]
    labeled_losses = baseline.detected_losses + baseline.missed_losses
    labels = list(METHOD_LABELS.values())
    values = [
        {
            "method": METHOD_LABELS[row.method], "delay": row.delay_seconds,
            "p95": "—" if row.delay_seconds is None else f"{row.delay_seconds:.2f} s",
            "false_alerts": row.false_alerts, "flushed": row.flushed_losses,
            "detected": f"{row.detected_losses}/{labeled_losses}",
            "online": row.method != "replay_close",
        }
        for row in results
    ]
    data = alt.Data(values=values)
    basis = alt.Chart(data).encode(
        x=alt.X("delay:Q", title="p95 capture-to-alert time (seconds)"),
        y=alt.Y("false_alerts:Q", title="Premature loss alerts"),
    )
    online = basis.transform_filter(alt.datum.online).mark_line(color="#087c6d", opacity=0.65)
    points = basis.mark_point(filled=True, size=100).encode(
        color=alt.Color("method:N", title="Detector", sort=labels),
        shape=alt.Shape("online:N", legend=None),
    )
    tradeoff = (online + points).properties(width=610, height=300)

    columns = []
    for label, field, width in (
        ("Detector", "method", 150), ("True-loss p95", "p95", 115), ("False alerts", "false_alerts", 100),
        ("Detected", "detected", 100), ("Flushed", "flushed", 100),
    ):
        columns.append(alt.Chart(data).mark_text(fontSize=13).encode(
            y=alt.Y("method:N", sort=labels, axis=None), text=alt.Text(field=field, type="nominal"),
        ).properties(title=label, width=width, height=145))

    chart = alt.vconcat(tradeoff, alt.hconcat(*columns)).properties(title=alt.Title(
        "Synthetic telemetry grace-window regression",
        subtitle=[f"{report['replays']} matched replays",
                  "Flushed losses are reported at stream close. Delay covers detected losses."],
        anchor="start",
    )).configure_view(stroke=None)
    chart.save(str(output), format="png")


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON output from the grace-window benchmark")
    parser.add_argument("output", type=Path, help="output PNG path")
    args = parser.parse_args()
    render(json.loads(args.report.read_text(encoding="utf-8")), args.output)


if __name__ == "__main__":
    main()
