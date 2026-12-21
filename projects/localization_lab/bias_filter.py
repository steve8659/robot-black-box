"""Planar localization with a causal odometry scale estimate."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from .localize import FIX_NOISE_M, INITIAL_AXIS_STD_M, ODOMETRY_NOISE_M, Observation


type FloatArray = NDArray[np.float64]
type Method = Literal["position_only", "history_calibrated", "bias_state"]

METHODS: tuple[Method, ...] = ("position_only", "history_calibrated", "bias_state")
SCALE_CORRECTION_STD = 0.13


@dataclass(frozen=True)
class EstimateTrace:
    state: FloatArray
    covariance: FloatArray
    scale_correction: FloatArray
    nis: FloatArray


def estimate_bias_study(observations: Sequence[Observation], method: Method) -> EstimateTrace:
    """Run one of three filters on the same chronological odometry and position fixes.

    The augmented filter estimates a constant correction c, with true
    displacement approximately equal to measured displacement times (1 + c).
    The history baseline fits the scale from earlier fixes and treats it as fixed
    during each prediction. The position-only baseline assumes unit scale.
    """
    if not observations:
        raise ValueError("A localization run requires at least the initial observation.")
    augmented = method == "bias_state"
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

        nis = float("nan")
        cumulative_odometry += delta
        if observation.position_fix is not None:
            fix = np.asarray(observation.position_fix)
            residual = fix - fix_matrix @ state
            innovation_covariance = fix_matrix @ covariance @ fix_matrix.T + fix_noise
            nis = float(residual @ np.linalg.solve(innovation_covariance, residual))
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

        estimates.append(state.copy())
        covariances.append(covariance.copy())
        corrections.append(float(state[2]) if augmented else history_correction)
        innovations.append(nis)

    return EstimateTrace(
        np.asarray(estimates), np.asarray(covariances), np.asarray(corrections), np.asarray(innovations),
    )


def normalized_error(error: FloatArray, covariance: FloatArray) -> float:
    """Compute a squared Mahalanobis error without inverting the covariance."""
    return float(error @ np.linalg.solve(covariance, error))
