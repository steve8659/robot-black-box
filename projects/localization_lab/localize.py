"""Evaluate planar rover position estimates during an intermittent sensor outage."""

from argparse import ArgumentParser
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
import json
from math import sqrt
from random import Random


type Point = tuple[float, float]

OUTAGE_START_NS = 4_000_000_000
OUTAGE_END_NS = 7_500_000_000
FIX_PERIOD_NS = 500_000_000
ODOMETRY_NOISE_M = 0.006
FIX_NOISE_M = 0.04
NORMAL_SCALE_ERROR = 0.02
SLIP_SCALE_ERROR = 0.20
INITIAL_AXIS_STD_M = 0.01
PROCESS_AXIS_STD_M = 0.014
DEFAULT_SEEDS = (42, 43, 44, 45, 46, 47, 48, 49)


@dataclass(frozen=True)
class Observation:
    time_ns: int
    displacement: Point
    position_fix: Point | None


@dataclass(frozen=True)
class Trial:
    time_ns: tuple[int, ...]
    truth: tuple[Point, ...]
    odometry_only: tuple[Point, ...]
    fused: tuple[Point, ...]
    axis_variance: tuple[float, ...]


def during_outage(time_ns: int) -> bool:
    return OUTAGE_START_NS <= time_ns < OUTAGE_END_NS


def synthesize_observations(
    times: Sequence[int], truth: Sequence[Point], seed: int
) -> tuple[Observation, ...]:
    """Convert simulator truth to noisy odometry and intermittent position observations."""
    rng = Random(seed)
    observations = [Observation(times[0], (0.0, 0.0), None)]
    for time_ns, (previous, position) in zip(times[1:], pairwise(truth), strict=True):
        outage = during_outage(time_ns)
        scale = 1.0 + (SLIP_SCALE_ERROR if outage else NORMAL_SCALE_ERROR)
        x, y = position
        prev_x, prev_y = previous
        displacement = (
            scale * (x - prev_x) + rng.gauss(0.0, ODOMETRY_NOISE_M),
            scale * (y - prev_y) + rng.gauss(0.0, ODOMETRY_NOISE_M),
        )
        fix = None
        if time_ns % FIX_PERIOD_NS == 0 and not outage:
            fix = (x + rng.gauss(0.0, FIX_NOISE_M), y + rng.gauss(0.0, FIX_NOISE_M))
        observations.append(Observation(time_ns, displacement, fix))
    return tuple(observations)


def estimate(
    observations: Sequence[Observation],
) -> tuple[tuple[Point, ...], tuple[Point, ...], tuple[float, ...]]:
    """Run the baseline and two-axis Kalman filter using observations only."""
    dead = (0.0, 0.0)
    filtered = (0.0, 0.0)
    variance = INITIAL_AXIS_STD_M**2
    odometry_only = [dead]
    fused = [filtered]
    variances = [variance]
    for observation in observations[1:]:
        dx, dy = observation.displacement
        dead = (dead[0] + dx, dead[1] + dy)
        x, y = filtered[0] + dx, filtered[1] + dy
        variance += PROCESS_AXIS_STD_M**2
        if observation.position_fix is not None:
            fix_x, fix_y = observation.position_fix
            gain = variance / (variance + FIX_NOISE_M**2)
            x += gain * (fix_x - x)
            y += gain * (fix_y - y)
            variance *= 1.0 - gain
        filtered = (x, y)
        odometry_only.append(dead)
        fused.append(filtered)
        variances.append(variance)
    return tuple(odometry_only), tuple(fused), tuple(variances)


def run_experiment(seed: int) -> Trial:
    from robot_black_box.simulator import simulate

    samples = simulate(f"localization-{seed}", seed)["samples"]
    poses = [sample for sample in samples if sample["channel"] == "pose"]
    times = tuple(pose["sample_time_ns"] for pose in poses)
    truth = tuple((pose["values"]["x_m"], pose["values"]["y_m"]) for pose in poses)
    odometry_only, fused, variance = estimate(synthesize_observations(times, truth, seed))
    return Trial(times, truth, odometry_only, fused, variance)


def window_metrics(trials: Sequence[Trial], start_ns: int, end_ns: int | None = None) -> dict:
    baseline_squared_error = 0.0
    fused_squared_error = 0.0
    count = 0
    for trial in trials:
        for index, time_ns in enumerate(trial.time_ns):
            if time_ns < start_ns or (end_ns is not None and time_ns >= end_ns):
                continue
            truth_x, truth_y = trial.truth[index]
            dead_x, dead_y = trial.odometry_only[index]
            fused_x, fused_y = trial.fused[index]
            baseline_squared_error += (dead_x - truth_x) ** 2 + (dead_y - truth_y) ** 2
            fused_squared_error += (fused_x - truth_x) ** 2 + (fused_y - truth_y) ** 2
            count += 1
    return {
        "samples": count,
        "odometry_rmse_m": sqrt(baseline_squared_error / count),
        "fused_rmse_m": sqrt(fused_squared_error / count),
    }


def summarize(seeds: Sequence[int], trials: Sequence[Trial]) -> dict:
    first = trials[0]
    before = max(index for index, time_ns in enumerate(first.time_ns) if time_ns < OUTAGE_START_NS)
    last = max(index for index, time_ns in enumerate(first.time_ns) if time_ns < OUTAGE_END_NS)
    recovery = last + 1
    return {
        "seeds": list(seeds),
        "outage_start_s": OUTAGE_START_NS / 1e9,
        "outage_end_s": OUTAGE_END_NS / 1e9,
        "metrics": {
            "whole_run": window_metrics(trials, 0),
            "before_outage": window_metrics(trials, 0, OUTAGE_START_NS),
            "during_outage": window_metrics(trials, OUTAGE_START_NS, OUTAGE_END_NS),
            "after_outage": window_metrics(trials, OUTAGE_END_NS),
        },
        "filter_axis_std_m": {
            "before_outage": sqrt(first.axis_variance[before]),
            "end_of_outage": sqrt(first.axis_variance[last]),
            "after_first_fix": sqrt(first.axis_variance[recovery]),
        },
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=DEFAULT_SEEDS)
    parser.add_argument("--json", action="store_true", help="Write a JSON metrics report to standard output.")
    args = parser.parse_args()
    if any(seed < 0 or seed >= 2**53 for seed in args.seeds):
        parser.error("seeds must be nonnegative integers below 2**53")
    report = summarize(args.seeds, [run_experiment(seed) for seed in args.seeds])
    if args.json:
        print(json.dumps(report, indent=2))
        return

    print(f"MuJoCo rover | {len(args.seeds)} runs | position fixes lost from "
          f"{report['outage_start_s']:.1f} to {report['outage_end_s']:.1f} s")
    print(f"{'Window':<18} {'Samples':>7} {'Odometry RMSE m':>16} {'Fused RMSE m':>13}")
    for label, values in report["metrics"].items():
        print(f"{label.replace('_', ' '):<18} {values['samples']:7d} "
              f"{values['odometry_rmse_m']:16.3f} {values['fused_rmse_m']:13.3f}")
    before, last, after = report["filter_axis_std_m"].values()
    print(f"Filter axis std. dev. before, at end, after first fix: {before:.3f} m → {last:.3f} m → {after:.3f} m")


if __name__ == "__main__":
    main()
