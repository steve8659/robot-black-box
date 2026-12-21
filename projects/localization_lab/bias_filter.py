"""Planar localization with a causal odometry scale estimate."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from .localize import FIX_NOISE_M, FIX_PERIOD_NS, INITIAL_AXIS_STD_M, ODOMETRY_NOISE_M, Observation


type FloatArray = NDArray[np.float64]
type Method = Literal["position_only", "history_calibrated", "bias_state"]

METHODS: tuple[Method, ...] = ("position_only", "history_calibrated", "bias_state")
SCALE_CORRECTION_STD = 0.13
GAIN_JUMP_NIS_GATE = 9.21034037197618  # 99th percentile for a two-dimensional fix.
GAIN_JUMP_SCALE_STD = 0.20
RECOVERY_SCALE_WALK_STD_PER_ROOT_SECOND = 0.05
RECOVERY_DURATION_NS = FIX_PERIOD_NS


@dataclass(frozen=True)
class GainRecovery:
    nis_gate: float = GAIN_JUMP_NIS_GATE
    scale_walk_std_per_root_second: float = RECOVERY_SCALE_WALK_STD_PER_ROOT_SECOND


@dataclass(frozen=True)
class EstimateTrace:
    state: FloatArray
    covariance: FloatArray
    scale_correction: FloatArray
    nis: FloatArray
    recovery_trigger: NDArray[np.bool_]


def estimate_bias_study(
    observations: Sequence[Observation], method: Method, *, recovery: GainRecovery | None = None,
) -> EstimateTrace:
    """Run one of three filters on the same chronological odometry and position fixes.

    The augmented filter estimates a constant correction c, with true
    displacement approximately equal to measured displacement times (1 + c).
    The history baseline fits the scale from earlier fixes and treats it as fixed
    during each prediction. The position-only baseline assumes unit scale.
    Optional recovery uses the raw NIS of the first fix after a missed cadence.
    """
    if not observations:
        raise ValueError("A localization run requires at least the initial observation.")
    augmented = method == "bias_state"
    if recovery is not None and not augmented:
        raise ValueError("Gain-jump recovery requires an estimated scale state.")
    dimension = 3 if augmented else 2
    identity = np.eye(dimension)
    fix_matrix = identity[:2]
    fix_noise = np.eye(2) * FIX_NOISE_M**2
    state = np.zeros(dimension)
    covariance = identity * INITIAL_AXIS_STD_M**2
    if augmented:
        covariance[2, 2] = SCALE_CORRECTION_STD**2

    history_correction = 0.0
    cumulative_odometry = np.zeros(2)
    regression_numerator = 0.0
    regression_denominator = 0.0
    estimates = [state.copy()]
    covariances = [covariance.copy()]
    corrections = [0.0]
    innovations = [float("nan")]
    recovery_triggers = [False]
    last_fix_ns: int | None = None
    previous_ns = observations[0].time_ns
    recovery_until_ns = previous_ns
    odometry_since_fix = np.zeros(2)

    for observation in observations[1:]:
        delta = np.asarray(observation.displacement)
        correction = float(state[2]) if augmented else history_correction
        scale = 1.0 + correction
        transition = identity.copy()
        if augmented:
            transition[:2, 2] = delta
        state[:2] += scale * delta
        covariance = transition @ covariance @ transition.T
        covariance[:2, :2] += np.eye(2) * (scale * ODOMETRY_NOISE_M)**2
        if recovery is not None and previous_ns < recovery_until_ns:
            pulse_s = (min(observation.time_ns, recovery_until_ns) - previous_ns) / 1_000_000_000
            covariance[2, 2] += recovery.scale_walk_std_per_root_second**2 * pulse_s

        nis = float("nan")
        triggered = False
        cumulative_odometry += delta
        odometry_since_fix += delta
        if observation.position_fix is not None:
            fix = np.asarray(observation.position_fix)
            residual = fix - fix_matrix @ state
            innovation_covariance = fix_matrix @ covariance @ fix_matrix.T + fix_noise
            nis = float(residual @ np.linalg.solve(innovation_covariance, residual))
            if (recovery is not None and last_fix_ns is not None
                    and observation.time_ns - last_fix_ns > 3 * FIX_PERIOD_NS // 2
                    and nis > recovery.nis_gate):
                # A scale change could have displaced the entire unobserved path.
                # Keep the pre-inflation NIS above as the actual trigger statistic.
                direction = np.append(odometry_since_fix, 1.0)
                covariance += GAIN_JUMP_SCALE_STD**2 * np.outer(direction, direction)
                innovation_covariance = fix_matrix @ covariance @ fix_matrix.T + fix_noise
                recovery_until_ns = observation.time_ns + RECOVERY_DURATION_NS
                triggered = True
            gain = np.linalg.solve(innovation_covariance, fix_matrix @ covariance).T
            state += gain @ residual
            # The Joseph form keeps the covariance symmetric and positive in finite precision.
            update = identity - gain @ fix_matrix
            covariance = update @ covariance @ update.T + gain @ fix_noise @ gain.T
            if method == "history_calibrated":
                regression_numerator += float(cumulative_odometry @ (fix - cumulative_odometry))
                regression_denominator += float(cumulative_odometry @ cumulative_odometry)
                if regression_denominator > ODOMETRY_NOISE_M**2:
                    history_correction = regression_numerator / regression_denominator
            last_fix_ns = observation.time_ns
            odometry_since_fix.fill(0.0)

        estimates.append(state.copy())
        covariances.append(covariance.copy())
        corrections.append(float(state[2]) if augmented else history_correction)
        innovations.append(nis)
        recovery_triggers.append(triggered)
        previous_ns = observation.time_ns

    return EstimateTrace(
        np.asarray(estimates), np.asarray(covariances), np.asarray(corrections), np.asarray(innovations),
        np.asarray(recovery_triggers),
    )


def normalized_error(error: FloatArray, covariance: FloatArray) -> float:
    """Compute a squared Mahalanobis error without inverting the covariance."""
    return float(error @ np.linalg.solve(covariance, error))
