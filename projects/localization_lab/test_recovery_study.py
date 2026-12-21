import numpy as np
import pytest

from projects.localization_lab.bias_filter import GAIN_JUMP_NIS_GATE, GainRecovery, estimate_bias_study
from projects.localization_lab.localize import Observation
from projects.localization_lab.recovery_study import run_recovery_study
from robot_black_box.simulator import SAMPLE_PERIOD_NS


def observations(with_gain_jump: bool) -> tuple[Observation, ...]:
    return tuple(Observation(
        index * SAMPLE_PERIOD_NS,
        (0.12 if with_gain_jump and index >= 25 else 0.1, 0.0),
        (index * 0.1, 0.0) if index and index % 5 == 0 and (index < 25 or index >= 60) else None,
    ) for index in range(76))


def test_recovery_waits_for_returning_fix_and_records_raw_innovation():
    inputs = observations(with_gain_jump=True)
    fixed = estimate_bias_study(inputs, "bias_state")
    adaptive = estimate_bias_study(inputs, "bias_state", recovery=GainRecovery())

    np.testing.assert_array_equal(fixed.state[:60], adaptive.state[:60])
    np.testing.assert_array_equal(fixed.covariance[:60], adaptive.covariance[:60])
    assert adaptive.nis[60] == fixed.nis[60] > GAIN_JUMP_NIS_GATE
    np.testing.assert_array_equal(np.flatnonzero(adaptive.recovery_trigger), [60])
    assert abs(adaptive.state[65, 0] - 6.5) < abs(fixed.state[65, 0] - 6.5)
    assert np.all(np.linalg.eigvalsh(adaptive.covariance) > 0)


def test_recovery_stays_idle_when_returning_fix_matches_stable_odometry():
    inputs = observations(with_gain_jump=False)
    fixed = estimate_bias_study(inputs, "bias_state")
    adaptive = estimate_bias_study(inputs, "bias_state", recovery=GainRecovery())

    assert not adaptive.recovery_trigger.any()
    np.testing.assert_array_equal(fixed.state, adaptive.state)
    np.testing.assert_array_equal(fixed.covariance, adaptive.covariance)


def test_recovery_pulse_adds_scale_process_noise_to_the_next_prediction():
    inputs = observations(with_gain_jump=True)
    pulsed = estimate_bias_study(inputs, "bias_state", recovery=GainRecovery(5.99, 0.20))
    reset_only = estimate_bias_study(inputs, "bias_state", recovery=GainRecovery(5.99, 0.0))

    np.testing.assert_array_equal(pulsed.covariance[:61], reset_only.covariance[:61])
    extra_scale_variance = pulsed.covariance[61, 2, 2] - reset_only.covariance[61, 2, 2]
    assert extra_scale_variance == pytest.approx(0.20**2 * 0.1)


def test_recovery_consistency_reports_count_all_seeds_at_the_same_fix():
    pytest.importorskip("scipy")
    report = run_recovery_study([9100, 9101], [3_500_000_000])
    for route in report["routes"].values():
        for cells in route.values():
            fixed, adaptive = [cells[0]["metrics"][policy]["consistency"] for policy in ("fixed", "adaptive")]
            assert fixed["outage_end"] == adaptive["outage_end"]
            assert fixed["first_return_fix"]["fix_nis"] == adaptive["first_return_fix"]["fix_nis"]
            assert fixed["outage_end"]["fix_nis"] is None
            for stats in (fixed, adaptive):
                assert stats["next_fix"]["position_nees"]["independent_runs"] == 2
                assert stats["next_fix"]["position_nees"]["degrees_of_freedom_per_run"] == 2
                assert stats["next_fix"]["full_state_nees"]["degrees_of_freedom_per_run"] == 3
                assert stats["next_fix"]["fix_nis"]["degrees_of_freedom_per_run"] == 2


def test_recovery_requires_the_bias_state():
    with pytest.raises(ValueError, match="estimated scale state"):
        estimate_bias_study(observations(with_gain_jump=False), "position_only", recovery=GainRecovery())
