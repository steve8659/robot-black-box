"""Compare matched rover localization filters across routes and sensor outages."""

from argparse import ArgumentParser
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import as_file, files
import json
from math import cos, sin
from pathlib import Path
from random import Random

import mujoco
import numpy as np

from robot_black_box.simulator import DURATION_NS, ROUTE, SAMPLE_PERIOD_NS, SIMULATION_STEP_NS

from .bias_filter import (
    METHODS, SCALE_CORRECTION_STD, EstimateTrace, FloatArray, Method, estimate_bias_study, normalized_error,
)
from .localize import FIX_NOISE_M, FIX_PERIOD_NS, ODOMETRY_NOISE_M, Observation


type Route = tuple[tuple[int, float, float], ...]

SECOND_NS = 1_000_000_000
OUTAGE_START_NS = 5 * SECOND_NS
OUTAGES_NS = (500_000_000, SECOND_NS, 2 * SECOND_NS, 3_500_000_000, 5 * SECOND_NS, 6 * SECOND_NS)
ROUTES: dict[str, Route] = {
    "left_turn": ROUTE,
    "right_slalom": (
        (3 * SECOND_NS, 5.0, 5.0), (6 * SECOND_NS, 6.4, 4.3),
        (9 * SECOND_NS, 4.4, 6.2), (DURATION_NS, 5.8, 5.0),
    ),
    "stop_and_reverse": (
        (2 * SECOND_NS, 5.0, 5.0), (4 * SECOND_NS, 0.0, 0.0),
        (7 * SECOND_NS, -5.3, -5.3), (10 * SECOND_NS, -5.6, -3.4),
        (DURATION_NS, -4.5, -4.5),
    ),
}
CONDITIONS = {"persistent": 1.0, "blackout_shift": 1.20}
START_SEED = 2000
DEFAULT_TRIALS = 48


@dataclass(frozen=True)
class Run:
    truth: FloatArray
    true_scale_correction: FloatArray
    traces: dict[Method, EstimateTrace]


def load_rover_model() -> mujoco.MjModel:
    """Load the shared rover asset without a renderer."""
    with as_file(files("robot_black_box").joinpath("assets", "rover.xml")) as asset:
        model = mujoco.MjModel.from_xml_path(str(asset))
    if round(model.opt.timestep * SECOND_NS) != SIMULATION_STEP_NS:
        raise ValueError("The rover timestep differs from the scheduled control step.")
    return model


def capture_route(model: mujoco.MjModel, route: Route, seed: int) -> FloatArray:
    """Return exact MuJoCo position samples at 10 Hz for a seeded initial yaw."""
    data = mujoco.MjData(model)
    base = data.joint("base").qpos
    yaw = Random(seed).uniform(-0.01, 0.01)
    base[3:7] = (cos(yaw / 2), 0.0, 0.0, sin(yaw / 2))
    left = data.actuator("left_motor")
    right = data.actuator("right_motor")
    poses = []
    start_ns = 0
    for end_ns, left_target, right_target in route:
        left.ctrl[0] = left_target
        right.ctrl[0] = right_target
        for time_ns in range(start_ns, end_ns, SIMULATION_STEP_NS):
            if time_ns % SAMPLE_PERIOD_NS == 0:
                poses.append(base[:2].copy())
            mujoco.mj_step(model, data)
        start_ns = end_ns
    return np.asarray(poses)


def synthesize_bias_observations(
    truth: FloatArray, seed: int, outage_ns: int, gain_jump: float,
) -> tuple[tuple[Observation, ...], FloatArray]:
    """Create one shared sensor stream with a latent per-run scale and withheld fixes."""
    rng = Random(seed ^ 0xC20353)
    normal_correction = rng.gauss(0.0, SCALE_CORRECTION_STD)
    while 1.0 + normal_correction < 0.25:
        normal_correction = rng.gauss(0.0, SCALE_CORRECTION_STD)
    observations = [Observation(0, (0.0, 0.0), None)]
    corrections = [normal_correction]
    for index in range(1, len(truth)):
        time_ns = index * SAMPLE_PERIOD_NS
        in_outage = OUTAGE_START_NS <= time_ns < OUTAGE_START_NS + outage_ns
        # Apply the stress-condition change at blackout and keep it after recovery.
        factor = (1.0 + normal_correction) / (gain_jump if time_ns >= OUTAGE_START_NS else 1.0)
        delta_x, delta_y = (truth[index] - truth[index - 1]) / factor
        displacement = (
            float(delta_x) + rng.gauss(0.0, ODOMETRY_NOISE_M),
            float(delta_y) + rng.gauss(0.0, ODOMETRY_NOISE_M),
        )
        fix = None
        if time_ns % FIX_PERIOD_NS == 0:
            x = float(truth[index, 0]) + rng.gauss(0.0, FIX_NOISE_M)
            y = float(truth[index, 1]) + rng.gauss(0.0, FIX_NOISE_M)
            # Draw the noise even when the fix is withheld. Duration sweeps then use paired inputs.
            if not in_outage:
                fix = (x, y)
        observations.append(Observation(time_ns, displacement, fix))
        corrections.append(factor - 1.0)
    return tuple(observations), np.asarray(corrections)


def evaluate_run(truth: FloatArray, seed: int, outage_ns: int, gain_jump: float) -> Run:
    """Run each estimator with an identical sensor stream before scoring."""
    observations, corrections = synthesize_bias_observations(truth, seed, outage_ns, gain_jump)
    return Run(truth, corrections, {method: estimate_bias_study(observations, method) for method in METHODS})


def consistency(samples: Sequence[float], dimension: int) -> dict[str, float | int | str]:
    """Compare a fixed-epoch Monte Carlo mean with its 95% chi-square interval."""
    from scipy.stats import chi2

    count = len(samples)
    mean = float(np.mean(samples))
    lower, upper = (float(val / count) for val in chi2.ppf((0.025, 0.975), count * dimension))
    status = "below" if mean < lower else "above" if mean > upper else "within"
    return {"mean": mean, "lower_95": lower, "upper_95": upper, "status": status,
            "independent_runs": count, "degrees_of_freedom_per_run": dimension}


def phase_consistency(runs: Sequence[Run], method: Method, index: int, has_fix: bool) -> dict:
    """Score position and full-state NEES, with pre-update NIS only at a fix."""
    position_nees = []
    full_nees = []
    nis = []
    for run in runs:
        trace = run.traces[method]
        position_error = trace.state[index, :2] - run.truth[index]
        position_nees.append(normalized_error(position_error, trace.covariance[index, :2, :2]))
        if method == "bias_state":
            correction_error = trace.scale_correction[index] - run.true_scale_correction[index]
            error = np.append(position_error, correction_error)
            full_nees.append(normalized_error(error, trace.covariance[index]))
        if has_fix:
            nis.append(float(trace.nis[index]))
    return {
        "position_nees": consistency(position_nees, 2),
        "full_state_nees": consistency(full_nees, 3) if full_nees else None,
        "fix_nis": consistency(nis, 2) if has_fix else None,
    }


def rms(vectors: FloatArray) -> float:
    """Return RMS Euclidean error in meters for a batch of planar vectors."""
    return float(np.sqrt(np.mean(np.sum(vectors**2, axis=-1))))


def summarize_cell(runs: Sequence[Run], outage_ns: int) -> dict:
    """Score a single route, stress condition, and outage length across seeds."""
    start = OUTAGE_START_NS // SAMPLE_PERIOD_NS
    recovery = (OUTAGE_START_NS + outage_ns) // SAMPLE_PERIOD_NS
    last = recovery - 1
    pre_fix = (OUTAGE_START_NS - FIX_PERIOD_NS) // SAMPLE_PERIOD_NS
    phases = {"last_pre_outage_fix": (pre_fix, True), "outage_end": (last, False), "first_return_fix": (recovery, True)}
    methods = {}
    for method in METHODS:
        errors = np.asarray([run.traces[method].state[:, :2] - run.truth for run in runs])
        methods[method] = {
            "outage_window_rmse_m": rms(errors[:, start:recovery]),
            "outage_end_position_rmse_m": rms(errors[:, last]),
            "outage_drift_rms_m": rms(errors[:, last] - errors[:, start - 1]),
            "first_return_fix_rmse_m": rms(errors[:, recovery]),
            "pre_outage_correction_rmse": float(np.sqrt(np.mean([
                (run.traces[method].scale_correction[pre_fix] - run.true_scale_correction[pre_fix])**2 for run in runs
            ]))),
            "consistency": {name: phase_consistency(runs, method, index, has_fix)
                            for name, (index, has_fix) in phases.items()},
        }
    return {
        "outage_s": outage_ns / SECOND_NS,
        "phase_times_s": {name: index * SAMPLE_PERIOD_NS / SECOND_NS for name, (index, _) in phases.items()},
        "metrics": methods,
    }


def run_study(seeds: Sequence[int], outage_lengths_ns: Sequence[int] = OUTAGES_NS) -> dict:
    """Run independent route replicates and pair each replicate across conditions."""
    from scipy import __version__ as scipy_version

    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Use at least one distinct seed per Monte Carlo replicate.")
    if not outage_lengths_ns or any(
        duration < FIX_PERIOD_NS or duration % FIX_PERIOD_NS or OUTAGE_START_NS + duration >= DURATION_NS
        for duration in outage_lengths_ns
    ):
        raise ValueError("Choose positive outage durations aligned with the fix schedule and ending before the run ends.")
    model = load_rover_model()
    route_results = {}
    for name, route in ROUTES.items():
        trajectories = [capture_route(model, route, seed) for seed in seeds]
        route_results[name] = {
            condition: [summarize_cell([
                evaluate_run(truth, seed, duration, gain_jump) for seed, truth in zip(seeds, trajectories, strict=True)
            ], duration) for duration in outage_lengths_ns]
            for condition, gain_jump in CONDITIONS.items()
        }

    return {
        "mujoco_version": mujoco.__version__,
        "numpy_version": np.__version__,
        "scipy_version": scipy_version,
        "seeds": list(seeds),
        "outage_start_s": OUTAGE_START_NS / SECOND_NS,
        "fix_period_s": FIX_PERIOD_NS / SECOND_NS,
        "odometry_noise_per_axis_m": ODOMETRY_NOISE_M,
        "fix_noise_per_axis_m": FIX_NOISE_M,
        "scale_correction_prior_std": SCALE_CORRECTION_STD,
        "odometry_gain_multiplier_at_blackout": CONDITIONS,
        "routes": route_results,
    }


def plot_study(report: dict, output: Path) -> None:
    """Draw the descriptive outage-duration curve for each bias condition."""
    from matplotlib import pyplot as plt

    labels = {"position_only": "Position-only KF", "history_calibrated": "History-calibrated KF", "bias_state": "Bias-state KF"}
    styles = {"position_only": ("#9a4a26", "s"), "history_calibrated": ("#526cb0", "^"), "bias_state": ("#087c6d", "o")}
    titles = {"persistent": "Bias present before blackout", "blackout_shift": "20% odometry gain jump at blackout"}
    figure, panels = plt.subplots(1, 2, figsize=(10.6, 4.8), sharey=True)
    largest_error = 0.0
    for panel, (condition, title) in zip(panels, titles.items(), strict=True):
        route_cells = [route[condition] for route in report["routes"].values()]
        for method, label in labels.items():
            color, marker = styles[method]
            sizes, errors = [], []
            for cells in zip(*route_cells, strict=True):
                sizes.append(cells[0]["outage_s"])
                route_errors = [cell["metrics"][method]["outage_drift_rms_m"] for cell in cells]
                errors.append(float(np.sqrt(np.mean(np.square(route_errors)))))
            largest_error = max(largest_error, max(errors))
            panel.plot(sizes, errors, color=color, marker=marker, label=label, linewidth=2)
        panel.set_title(title, fontsize=11, loc="left", fontweight="bold", pad=10)
        panel.set_xlabel("Outage duration (s)")
        panel.set_xticks(sizes)
        panel.grid(axis="y", alpha=0.2)
        panel.spines[["top", "right"]].set_visible(False)
    panels[0].set_ylabel("Outage drift RMS (m)")
    panels[0].set_ylim(0.0, largest_error * 1.07)
    figure.suptitle("Rover localization through a position-fix blackout", x=0.085, y=0.98,
                    ha="left", fontsize=17, fontweight="bold", color="#25323a")
    figure.legend(*panels[0].get_legend_handles_labels(), loc="upper left", bbox_to_anchor=(0.075, 0.915),
                  ncol=3, frameon=False)
    figure.text(0.087, 0.022, f"MuJoCo · {len(report['routes'])} routes · {len(report['seeds'])} matched seeds per route · lower is better",
                fontsize=9, color="#495660")
    figure.subplots_adjust(top=0.75, bottom=0.17, left=0.09, right=0.98, wspace=0.17)
    figure.savefig(output, dpi=140, facecolor="white")
    plt.close(figure)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=DEFAULT_TRIALS, help="independent seeds per scenario")
    parser.add_argument("--output", type=Path, help="write the machine-readable report to this path")
    parser.add_argument("--plot", type=Path, help="write the measured outage-duration chart to this path")
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be at least 1")
    report = run_study(range(START_SEED, START_SEED + args.trials))
    serialized = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(serialized, encoding="utf-8")
    else:
        print(serialized, end="")
    if args.plot:
        plot_study(report, args.plot)


if __name__ == "__main__":
    main()
