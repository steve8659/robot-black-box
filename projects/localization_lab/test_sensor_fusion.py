from math import degrees, isclose, radians

from projects.localization_lab.bias_study import ROUTES, load_rover_model
from projects.localization_lab.localize import OUTAGE_END_NS, OUTAGE_START_NS
from projects.localization_lab.sensor_fusion import (
    Observation,
    SensorReading,
    capture_route,
    estimate_fused,
    estimate_wheels,
    noisy_observations,
    wheel_increment,
)


def test_wheel_only_estimator_propagates_heading_from_differential_encoders():
    stream = (
        Observation(SensorReading(0, 0.0, 5.0, 0.0), None),
        Observation(SensorReading(1_000_000_000, 0.0, 5.0, 0.0), None),
    )
    x, y, yaw = estimate_wheels(stream)[-1]
    assert x > 0.0 and y > 0.0
    assert isclose(yaw, 1.5)


def test_stationary_calibration_removes_constant_gyro_bias_during_fix_outage():
    rate_bias = radians(1.0)
    stream = tuple(
        Observation(SensorReading(i * 100_000_000, 5.0, 5.0, rate_bias), None)
        for i in range(36)
    )
    assert isclose(degrees(estimate_fused(stream)[-1][2]), 3.5, abs_tol=1e-6)
    x, y, yaw = estimate_fused(stream, stationary_bias=rate_bias)[-1]
    assert isclose(x, 1.575) and y == 0.0 and yaw == 0.0


def test_mujoco_observations_read_encoders_and_gyro_while_fixes_are_withheld():
    capture = capture_route(load_rover_model(), ROUTES["left_turn"], 47)
    assert any(reading.left_rad_s != reading.right_rad_s for reading in capture.readings)
    assert any(abs(reading.gyro_rad_s) > 0.05 for reading in capture.readings)
    observations, measured_bias = noisy_observations(capture, 47, 1.0)
    assert all(
        item.position_fix is None for item in observations
        if OUTAGE_START_NS <= item.reading.time_ns < OUTAGE_END_NS
    )
    assert next(item for item in observations if item.reading.time_ns == OUTAGE_END_NS).position_fix is not None
    assert isclose(degrees(measured_bias), 1.0, abs_tol=0.15)
    assert len(estimate_fused(observations, stationary_bias=measured_bias)) == len(capture.ground_truth)


def test_lower_wheel_contact_friction_changes_turn_physics():
    model = load_rover_model()
    route = ROUTES["right_slalom"]
    nominal = capture_route(model, route, 47)
    slippery = capture_route(model, route, 47, turn_friction=0.08)
    before_turn = 30
    assert nominal.ground_truth[:before_turn] == slippery.ground_truth[:before_turn]
    assert nominal.ground_truth[before_turn:] != slippery.ground_truth[before_turn:]

    def disagreement(capture):
        prev, reading = capture.readings[48:50]
        dt, _, encoder_turn = wheel_increment(prev, reading)
        gyro_turn = (reading.gyro_rad_s + prev.gyro_rad_s) * dt / 2
        return abs(encoder_turn - gyro_turn)

    assert disagreement(slippery) > disagreement(nominal)
    assert capture_route(model, route, 47) == nominal
