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
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    results = results_from_report(report)
    baseline = results[0]
    labeled_losses = baseline.detected_losses + baseline.missed_losses
    ink = "#172845"
    muted = "#435879"
    line = "#d7e2ed"
    teal = "#007d78"
    close = "#68468b"
    flush = "#8e4b0a"
    paper = "#ffffff"

    figure = Figure(figsize=(8.4, 7.1), dpi=165, facecolor=paper)
    FigureCanvasAgg(figure)
    figure.text(0.085, 0.936, "Telemetry loss detection tradeoff", fontsize=23, color=ink, weight="bold")
    figure.text(
        0.085,
        0.895,
        f"{report['replays']} matched simulated replays · {labeled_losses} labeled losses",
        fontsize=12,
        color=muted,
    )

    chart = figure.add_axes((0.125, 0.424, 0.825, 0.410))
    online = [row for row in results[:-1] if row.delay_seconds is not None]
    chart.plot(
        [row.delay_seconds for row in online],
        [row.false_alerts for row in online],
        color=teal,
        linewidth=2.0,
        zorder=2,
    )
    offsets = ((12, 9), (14, -2), (12, 5), (12, 11), (12, 11), (-10, 13))
    for index, row in enumerate(results):
        if row.delay_seconds is None:
            continue
        is_close = row.method == "replay_close"
        color = close if is_close else teal
        chart.scatter(
            row.delay_seconds,
            row.false_alerts,
            marker="s" if is_close else "o",
            s=59,
            facecolors=color,
            edgecolors=paper,
            linewidths=1,
            zorder=3,
        )
        chart.annotate(
            METHOD_LABELS[row.method],
            (row.delay_seconds, row.false_alerts),
            xytext=offsets[index],
            textcoords="offset points",
            ha="right" if is_close else "left",
            va="center",
            color=color,
            fontsize=10,
            weight="semibold",
        )

    chart.set_xlabel("p95 time from sample capture to true-loss alert (seconds)", fontsize=11, color=ink, labelpad=9)
    chart.set_ylabel("False loss alerts", fontsize=11, color=ink, labelpad=9)
    chart.set_axisbelow(True)
    chart.margins(x=0.075, y=0.14)
    chart.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
    chart.grid(axis="y", color=line, linewidth=0.8)
    chart.tick_params(axis="both", labelsize=9.5, colors=muted, length=0, pad=7)
    chart.spines[["top", "right"]].set_visible(False)
    chart.spines[["bottom", "left"]].set_color(line)

    table = figure.add_axes((0.085, 0.118, 0.865, 0.220))
    table.set_axis_off()
    body = [
        [
            METHOD_LABELS[row.method],
            "—" if row.delay_seconds is None else f"{row.delay_seconds:.2f} s",
            str(row.false_alerts),
            f"{row.detected_losses}/{labeled_losses}",
            str(row.flushed_losses),
        ]
        for row in results
    ]
    values = table.table(
        cellText=body,
        colLabels=["Detector", "True-loss p95", "False alerts", "Detected", "Flushed"],
        colWidths=[0.31, 0.195, 0.18, 0.18, 0.135],
        cellLoc="right",
        colLoc="right",
        bbox=(0, 0, 1, 1),
    )
    values.auto_set_font_size(False)
    values.set_fontsize(11)
    for (index, column), cell in values.get_celld().items():
        cell.set_linewidth(0)
        cell.PAD = 0.07
        if column == 0:
            cell.get_text().set_ha("left")
        if index == 0:
            cell.set_facecolor("#e9f1f7")
            cell.set_text_props(color=ink, weight="bold")
        elif results[index - 1].flushed_losses:
            cell.set_facecolor("#fbf4ea")
            cell.set_text_props(color=flush, weight="semibold")
        else:
            cell.set_facecolor(paper if index % 2 == 0 else "#f5f8fb")
            cell.set_text_props(color=close if index == len(results) else ink)

    figure.text(
        0.085,
        0.074,
        "Flushed counts true losses announced at close before their grace timers expired.",
        fontsize=10,
        color=muted,
    )
    figure.text(0.085, 0.048, "Delay includes detected losses only.", fontsize=10, color=muted)
    figure.savefig(output, format="png", facecolor=paper, metadata={"Software": "Robot Black Box"})


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON output from the grace-window benchmark")
    parser.add_argument("output", type=Path, help="output PNG path")
    args = parser.parse_args()
    render(json.loads(args.report.read_text(encoding="utf-8")), args.output)


if __name__ == "__main__":
    main()
