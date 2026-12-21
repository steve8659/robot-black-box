import numpy as np
import pytest

from projects.localization_lab.bias_filter import estimate_bias_study, normalized_error
from projects.localization_lab.bias_study import (
    OUTAGE_START_NS,
    ROUTES,
    SECOND_NS,
    capture_route,
    consistency,
    load_rover_model,
    run_study,
    synthesize_bias_observations,
)
from projects.localization_lab.localize import Observation
from robot_black_box.simulator import SAMPLE_PERIOD_NS


def test_bias_state_learns_scale_from_fixes_before_predicting_through_blackout():
    observations = tuple(Observation(
        index * SAMPLE_PERIOD_NS,
        (0.0, 0.0) if index == 0 else (0.12, 0.0),
        (index * 0.1, 0.0) if index and index <= 24 and index % 4 == 0 else None,
    ) for index in range(41))

    augmented = estimate_bias_study(observations, "bias_state")
    baseline = estimate_bias_study(observations, "position_only")

    np.testing.assert_allclose(augmented.scale_correction[24], (1 / 1.2) - 1, atol=0.015)
    assert augmented.scale_correction[40] == augmented.scale_correction[24]
    assert abs(augmented.state[40, 0] - 4.0) < 0.03
    assert abs(baseline.state[40, 0] - 4.0) > 0.3
    assert augmented.covariance[40, 0, 0] > augmented.covariance[24, 0, 0]
    assert np.all(np.linalg.eigvalsh(augmented.covariance) > 0)
    assert np.isfinite(augmented.nis[24])
    assert np.isnan(augmented.nis[25:]).all()


def test_duration_sweep_masks_fixes_without_resampling_odometry_or_return_fixes():
    truth = np.column_stack((np.arange(120) / 10.0, np.zeros(120)))
    short, scale = synthesize_bias_observations(truth, 2000, SECOND_NS, 1.0)
    long, long_scale = synthesize_bias_observations(truth, 2000, 2 * SECOND_NS, 1.0)
    abrupt, abrupt_scale = synthesize_bias_observations(truth, 2000, SECOND_NS, 1.2)
    mask_start = OUTAGE_START_NS // SAMPLE_PERIOD_NS
    short_end = (OUTAGE_START_NS + SECOND_NS) // SAMPLE_PERIOD_NS
    long_end = (OUTAGE_START_NS + 2 * SECOND_NS) // SAMPLE_PERIOD_NS

    assert short[:mask_start] == long[:mask_start] == abrupt[:mask_start]
    assert short[long_end:] == long[long_end:]
    assert short[short_end].position_fix is not None and long[short_end].position_fix is None
    assert [entry.displacement for entry in short] == [entry.displacement for entry in long]
    np.testing.assert_array_equal(scale, long_scale)
    assert (1.0 + scale[mask_start]) / (1.0 + abrupt_scale[mask_start]) == pytest.approx(1.2)


def test_route_profiles_generate_distinct_mujoco_trajectories():
    model = load_rover_model()
    paths = [capture_route(model, route, 2000) for route in ROUTES.values()]

    assert all(path.shape == (120, 2) for path in paths)
    assert all(np.linalg.norm(paths[i][-1] - paths[j][-1]) > 0.2
               for i in range(len(paths)) for j in range(i))


def test_normalized_position_error_scales_with_covariance():
    assert normalized_error(np.array([2.0, 3.0]), np.diag([4.0, 9.0])) == pytest.approx(2)


def test_consistency_report_counts_independent_runs_and_uses_measurement_dimension():
    pytest.importorskip("scipy")
    sample = consistency([2.0, 2.0], 2)
    assert sample["lower_95"] == pytest.approx(0.24221, abs=1e-5)
    assert sample["upper_95"] == pytest.approx(5.57164, abs=1e-5)
    assert sample["status"] == "within"

    report = run_study([2000, 2001], [SECOND_NS])
    for route in report["routes"].values():
        for condition in route.values():
            metrics = condition[0]["metrics"]
            augmented = metrics["bias_state"]["consistency"]
            assert augmented["outage_end"]["fix_nis"] is None
            assert augmented["outage_end"]["position_nees"]["degrees_of_freedom_per_run"] == 2
            assert augmented["outage_end"]["full_state_nees"]["degrees_of_freedom_per_run"] == 3
            assert augmented["first_return_fix"]["fix_nis"]["degrees_of_freedom_per_run"] == 2
            assert augmented["first_return_fix"]["fix_nis"]["independent_runs"] == 2
