"""Measure bias-state recovery after a position fix exposes an odometry gain jump."""

from argparse import ArgumentParser
from collections.abc import Sequence
from dataclasses import asdict
import json
from math import isfinite
from pathlib import Path

import mujoco
import numpy as np

from robot_black_box.simulator import DURATION_NS, SAMPLE_PERIOD_NS

from .bias_filter import (
    GAIN_JUMP_NIS_GATE,
    GAIN_JUMP_SCALE_STD,
    RECOVERY_DURATION_NS,
    RECOVERY_SCALE_WALK_STD_PER_ROOT_SECOND,
    GainRecovery,
    estimate_bias_study,
)
from .bias_study import (
    CONDITIONS,
    OUTAGES_NS,
    OUTAGE_START_NS,
    ROUTES,
    SECOND_NS,
    Run,
    capture_route,
    load_rover_model,
    phase_consistency,
    rms,
    synthesize_bias_observations,
)
from .localize import FIX_PERIOD_NS

START_SEED = 9200
DEFAULT_TRIALS = 48
DEVELOPMENT_SEEDS = tuple(range(9000, 9024))
MAX_STABLE_TRIGGER_RATE = 0.08
TWO_DIMENSIONAL = ("position_nees", "fix_nis")


def run_recovery_study(
    seeds: Sequence[int], outage_lengths_ns: Sequence[int] = OUTAGES_NS, recovery: GainRecovery = GainRecovery(),
) -> dict:
    """Evaluate both filters on paired inputs and predefined measurement epochs."""
    from scipy import __version__ as scipy_version

    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Use at least one distinct seed per independent run.")
    if not outage_lengths_ns or any(
        duration < FIX_PERIOD_NS or duration % FIX_PERIOD_NS
        or OUTAGE_START_NS + duration + FIX_PERIOD_NS >= DURATION_NS
        for duration in outage_lengths_ns
    ):
        raise ValueError("Each outage must align with the fix cadence and leave two return fixes.")

    model = load_rover_model()
    routes = {}
    for name, route in ROUTES.items():
        truth_by_seed = [capture_route(model, route, seed) for seed in seeds]
        routes[name] = {}
        for condition, gain_jump in CONDITIONS.items():
            cells = []
            for duration in outage_lengths_ns:
                first_fix = (OUTAGE_START_NS + duration) // SAMPLE_PERIOD_NS
                second_fix = first_fix + FIX_PERIOD_NS // SAMPLE_PERIOD_NS
                phases = {"outage_end": (first_fix - 1, False), "first_return_fix": (first_fix, True),
                          "next_fix": (second_fix, True)}
                pairs: dict[str, list[Run]] = {"fixed": [], "adaptive": []}
                for seed, truth in zip(seeds, truth_by_seed, strict=True):
                    observations, scale = synthesize_bias_observations(truth, seed, duration, gain_jump)
                    for policy, config in (("fixed", None), ("adaptive", recovery)):
                        trace = estimate_bias_study(observations, "bias_state", recovery=config)
                        pairs[policy].append(Run(truth, scale, {"bias_state": trace}))
                metrics = {}
                for policy, runs in pairs.items():
                    metrics[policy] = {
                        "next_fix_position_rmse_m": rms(np.asarray([run.traces["bias_state"].state[second_fix, :2]
                                                                    - run.truth[second_fix] for run in runs])),
                        "triggered_at_first_fix": sum(int(run.traces["bias_state"].recovery_trigger[first_fix])
                                                     for run in runs),
                        "consistency": {phase: phase_consistency(runs, "bias_state", index, has_fix)
                                        for phase, (index, has_fix) in phases.items()},
                    }
                cells.append({"outage_s": duration / SECOND_NS, "metrics": metrics})
            routes[name][condition] = cells

    return {
        "seeds": list(seeds), "mujoco_version": mujoco.__version__, "numpy_version": np.__version__,
        "scipy_version": scipy_version, "outage_starts_at_s": OUTAGE_START_NS / SECOND_NS,
        "next_fix_after_first_return_s": FIX_PERIOD_NS / SECOND_NS, "gain_multiplier": CONDITIONS,
        "policy": {"candidate_gap_s": 1.5 * FIX_PERIOD_NS / SECOND_NS, "raw_nis_gate": recovery.nis_gate,
                   "scale_uncertainty_std_at_trigger": GAIN_JUMP_SCALE_STD,
                   "extra_scale_walk_std_per_root_second": recovery.scale_walk_std_per_root_second,
                   "pulse_s": RECOVERY_DURATION_NS / SECOND_NS},
        "routes": routes,
    }


def calibrate_recovery() -> dict:
    """Select a policy on development seeds before evaluating it on new runs."""
    from scipy.stats import chi2

    candidates = []
    for quantile in (0.90, 0.95):
        for pulse in (0.05, 0.12, 0.20):
            policy = GainRecovery(float(chi2.ppf(quantile, 2)), pulse)
            report = run_recovery_study(DEVELOPMENT_SEEDS, recovery=policy)
            stable = [cell["metrics"]["adaptive"] for route in report["routes"].values()
                      for cell in route["persistent"]]
            shift = [cell for route in report["routes"].values() for cell in route["blackout_shift"]]
            all_shift = [cell["metrics"]["adaptive"] for cell in shift]
            example = [cell["metrics"]["adaptive"] for cell in shift if cell["outage_s"] == 3.5]
            stable_trials = len(stable) * len(DEVELOPMENT_SEEDS)
            stable_triggers = sum(m["triggered_at_first_fix"] for m in stable)
            candidate = {"policy": asdict(policy), "gate_quantile": quantile,
                         "stable_triggers": stable_triggers, "stable_trials": stable_trials,
                         "stable_trigger_rate": stable_triggers / stable_trials,
                         "within_3_5_s_2d": _count_within(example, TWO_DIMENSIONAL),
                         "within_all_2d": _count_within(all_shift, TWO_DIMENSIONAL),
                         "within_all_full_state": _count_within(all_shift, ("full_state_nees",)),
                         "rmse_3_5_s_m": float(np.sqrt(np.mean([m["next_fix_position_rmse_m"]**2 for m in example])))}
            candidates.append(candidate)

    eligible = [candidate for candidate in candidates if candidate["stable_trigger_rate"] <= MAX_STABLE_TRIGGER_RATE]
    if not eligible:
        raise RuntimeError("No development candidate met the stable-trigger budget.")
    selected = max(eligible, key=lambda c: (c["within_3_5_s_2d"], c["within_all_2d"],
                                            c["within_all_full_state"], -c["rmse_3_5_s_m"],
                                            -c["stable_trigger_rate"]))
    return {"development_seeds": list(DEVELOPMENT_SEEDS), "stable_trigger_budget": MAX_STABLE_TRIGGER_RATE,
            "selection_order": ["within_3_5_s_2d", "within_all_2d", "within_all_full_state",
                                "minimize_rmse_3_5_s_m", "minimize_stable_trigger_rate"],
            "candidates": candidates, "selected": selected}


def _count_within(rows: list[dict], keys: tuple[str, ...]) -> int:
    return sum(row["consistency"]["next_fix"][key]["status"] == "within" for row in rows for key in keys)


def plot_recovery(report: dict, output: Path) -> None:
    """Plot next-fix error by outage length and consistency at 3.5 seconds."""
    import altair as alt

    routes = {"left_turn": "Left turn", "right_slalom": "Slalom", "stop_and_reverse": "Stop/reverse"}
    cells = list(zip(*(report["routes"][route]["blackout_shift"] for route in routes), strict=True))
    durations = [group[0]["outage_s"] for group in cells]
    methods = ("fixed", "adaptive")
    colors = alt.Scale(domain=["Fixed", "Adaptive"], range=["#9a4a26", "#087c6d"])
    points = []
    for method in methods:
        for duration, group in zip(durations, cells, strict=True):
            squares = [cell["metrics"][method]["next_fix_position_rmse_m"]**2 for cell in group]
            points.append({"duration": duration, "error": float(np.sqrt(np.mean(squares))),
                           "method": method.capitalize()})

    trend = alt.Chart(alt.Data(values=points)).mark_line(point=True).encode(
        x=alt.X("duration:Q", title="Outage duration (s)", axis=alt.Axis(values=durations)),
        y=alt.Y("error:Q", title="Position RMSE (m)"),
        color=alt.Color("method:N", scale=colors, title=None),
    ).properties(title="Error at the second returning fix", width=340, height=255)

    index = min(range(len(durations)), key=lambda i: abs(durations[i] - 3.5))
    example = cells[index]
    anchor = example[0]["metrics"]["fixed"]["consistency"]["next_fix"]["position_nees"]
    reference = alt.Chart(alt.Data(values=[{
        "lower": anchor["lower_95"], "upper": anchor["upper_95"], "expected": 2,
    }]))
    band = reference.mark_rect(color="#d2e5d9", opacity=0.65).encode(y="lower:Q", y2="upper:Q")
    rule = reference.mark_rule(color="#557c66").encode(y="expected:Q")
    scores = []
    for route, cell in zip(routes.values(), example, strict=True):
        for method in methods:
            consistency = cell["metrics"][method]["consistency"]["next_fix"]
            for key, label in (("position_nees", "NEES"), ("fix_nis", "NIS")):
                scores.append({"route": route, "method": method.capitalize(),
                               "statistic": label, "mean": consistency[key]["mean"]})

    observed = alt.Chart(alt.Data(values=scores)).mark_point(filled=True, size=74).encode(
        x=alt.X("route:N", title=None, sort=list(routes.values()), axis=alt.Axis(labelAngle=0)),
        xOffset="method:N",
        y=alt.Y("mean:Q", title="Mean consistency statistic"),
        color=alt.Color("method:N", scale=colors, legend=None),
        shape=alt.Shape("statistic:N", title=None),
    )
    comparison = (band + rule + observed).properties(
        title=f"{durations[index]:g} s outage and 95% reference band", width=330, height=255,
    )
    chart = alt.hconcat(trend, comparison).properties(
        title=alt.Title("Bias-state recovery after an odometry gain jump", anchor="start"),
    ).configure_view(stroke=None)
    chart.save(str(output))


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--start-seed", type=int, default=START_SEED)
    parser.add_argument("--trials", type=int, default=DEFAULT_TRIALS)
    parser.add_argument("--nis-gate", type=float, default=GAIN_JUMP_NIS_GATE)
    parser.add_argument("--walk-std", type=float, default=RECOVERY_SCALE_WALK_STD_PER_ROOT_SECOND)
    parser.add_argument("--calibrate", action="store_true", help="select a candidate on fixed development seeds")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plot", type=Path)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be at least 1")
    if not isfinite(args.nis_gate) or args.nis_gate <= 0 or not isfinite(args.walk_std) or args.walk_std < 0:
        parser.error("--nis-gate must be positive and --walk-std nonnegative, both finite")
    if args.calibrate and args.plot:
        parser.error("--plot is available only for an evaluation run")
    if args.calibrate:
        report = calibrate_recovery()
    else:
        seeds = range(args.start_seed, args.start_seed + args.trials)
        report = run_recovery_study(seeds, recovery=GainRecovery(args.nis_gate, args.walk_std))
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if args.plot:
        plot_recovery(report, args.plot)


if __name__ == "__main__":
    main()
