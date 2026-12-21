from dataclasses import replace
from math import isclose

from projects.localization_lab.localize import (
    INITIAL_AXIS_STD_M,
    OUTAGE_END_NS,
    OUTAGE_START_NS,
    PROCESS_AXIS_STD_M,
    Observation,
    estimate,
    run_experiment,
    summarize,
    synthesize_observations,
)


def test_sensor_stream_is_reproducible_and_restarts_fixes_on_the_boundary():
    times = (0, OUTAGE_START_NS - 500_000_000, OUTAGE_START_NS, OUTAGE_END_NS)
    truth = tuple((index / 5, 0.0) for index in range(len(times)))
    observations = synthesize_observations(times, truth, 42)

    assert observations == synthesize_observations(times, truth, 42)
    assert observations != synthesize_observations(times, truth, 43)
    assert tuple(sample.position_fix is not None for sample in observations) == (False, True, False, True)


def test_filter_propagates_during_outage_and_updates_when_a_fix_returns():
    initial = Observation(0, (0.0, 0.0), None)
    outage = Observation(100_000_000, (1.0, -0.5), None)
    recovery = Observation(200_000_000, (0.5, 0.5), (0.8, -0.2))
    baseline, fused, variances = estimate((initial, outage, recovery))
    no_fix_baseline, no_fix_fused, no_fix_variances = estimate(
        (initial, outage, replace(recovery, position_fix=None))
    )

    assert baseline == no_fix_baseline
    assert baseline[1] == fused[1] == (1.0, -0.5)
    assert isclose(variances[1], INITIAL_AXIS_STD_M**2 + PROCESS_AXIS_STD_M**2)
    assert no_fix_fused[2] == (1.5, 0.0)
    assert 0.8 < fused[2][0] < 1.5
    assert -0.2 < fused[2][1] < 0.0
    assert 0.0 < variances[2] < no_fix_variances[2]


def test_mujoco_replay_reports_all_windows_and_recovers_after_outage():
    seeds = (42, 43)
    trials = [run_experiment(seed) for seed in seeds]
    report = summarize(seeds, trials)

    assert report["metrics"]["whole_run"]["samples"] == 240
    assert report["metrics"]["during_outage"]["samples"] == 70
    after = report["metrics"]["after_outage"]
    assert after["fused_rmse_m"] < after["odometry_rmse_m"]
    spread = report["filter_axis_std_m"]
    assert spread["before_outage"] < spread["end_of_outage"]
    assert spread["after_first_fix"] < spread["end_of_outage"]
