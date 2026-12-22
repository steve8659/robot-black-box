"""Measure encoder and gyro localization during a position-fix outage."""

import json
from argparse import ArgumentParser
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
from itertools import pairwise
from math import cos, degrees, pi, radians, sin, sqrt
from pathlib import Path
from random import Random
from statistics import mean

import mujoco
import numpy as np

from robot_black_box.simulator import (
    MAX_SEED,
    SAMPLE_PERIOD_NS,
    SIMULATION_STEP_NS,
    read_channels,
)

from .bias_study import ROUTES, SECOND_NS, Route, load_rover_model
from .localize import FIX_PERIOD_NS, OUTAGE_END_NS, OUTAGE_START_NS

WHEEL_RADIUS_M = 0.09
WHEEL_TRACK_M = 0.30
FIX_ASSUMED_STD_M = 0.075
CALIBRATION_STEPS = 50
TURN_FRICTION = {"nominal": None, "reduced": 0.18, "low": 0.08, "very_low": 0.03}
DEFAULT_SEEDS = tuple(range(4700, 4712))
METHODS = ("wheel_only", "wheel_gyro_position", "wheel_gyro_position_calibrated")

type Pose = tuple[float, float, float]
type Position = tuple[float, float]


@dataclass(frozen=True)
class SensorReading:
    time_ns: int
    left_rad_s: float
    right_rad_s: float
    gyro_rad_s: float


@dataclass(frozen=True)
class Capture:
    readings: tuple[SensorReading, ...]
    ground_truth: tuple[Pose, ...]
    stationary_gyro: tuple[float, ...]


@dataclass(frozen=True)
class Observation:
    reading: SensorReading
    position_fix: Position | None


def wrap(yaw: float) -> float:
    return (yaw + pi) % (2 * pi) - pi


def capture_route(
    model: mujoco.MjModel, route: Route, seed: int, *, turn_friction: float | None = None,
) -> Capture:
    """Reduce outside-wheel contact friction in turning segments when requested."""
    if turn_friction is not None:
        model = copy(model)
        wheel_geoms = [int(model.body(name).geomadr[0]) for name in ("left_wheel", "right_wheel")]
        default_priority = model.geom_priority[wheel_geoms].copy()
        default_friction = model.geom_friction[wheel_geoms, 0].copy()
    data = mujoco.MjData(model)
    initial_yaw = Random(seed).uniform(-0.01, 0.01)
    data.joint("base").qpos[3:7] = (cos(initial_yaw / 2), 0.0, 0.0, sin(initial_yaw / 2))
    stationary_gyro = []
    for _ in range(CALIBRATION_STEPS):
        mujoco.mj_step(model, data)
        stationary_gyro.append(float(data.sensor("angular_velocity").data[2]))

    readings = []
    ground_truth = []
    start_ns = 0
    for end_ns, left, right in route:
        if turn_friction is not None:
            model.geom_priority[wheel_geoms] = default_priority
            model.geom_friction[wheel_geoms, 0] = default_friction
            if abs(left) != abs(right):
                outside = wheel_geoms[0 if abs(left) > abs(right) else 1]
                # A higher contact priority allows the lower wheel coefficient to override the floor.
                model.geom_priority[outside] = int(model.geom("floor").priority[0]) + 1
                model.geom_friction[outside, 0] = turn_friction
        data.actuator("left_motor").ctrl[0] = left
        data.actuator("right_motor").ctrl[0] = right
        for time_ns in range(start_ns, end_ns, SIMULATION_STEP_NS):
            if time_ns % SAMPLE_PERIOD_NS == 0:
                mujoco.mj_forward(model, data)
                channels = read_channels(data)
                readings.append(SensorReading(
                    time_ns, channels["wheel_left"]["speed_rad_s"], channels["wheel_right"]["speed_rad_s"],
                    channels["imu"]["angular_velocity_z_rad_s"],
                ))
                pose = channels["pose"]
                ground_truth.append((pose["x_m"], pose["y_m"], pose["yaw_rad"]))
            mujoco.mj_step(model, data)
        start_ns = end_ns
    return Capture(tuple(readings), tuple(ground_truth), tuple(stationary_gyro))


def noisy_observations(
    capture: Capture, seed: int, gyro_bias_deg_s: float,
) -> tuple[tuple[Observation, ...], float]:
    """Model external position fixes separately from proprioceptive sensors."""
    rng = Random(seed)
    fix_std = rng.uniform(0.025, 0.055)
    gyro_std = radians(rng.uniform(0.12, 0.35))
    bias = radians(gyro_bias_deg_s)
    stationary_bias = mean(sample + bias + rng.gauss(0.0, gyro_std) for sample in capture.stationary_gyro)
    observations = []
    for reading, (x, y, _) in zip(capture.readings, capture.ground_truth, strict=True):
        timestamp = reading.time_ns
        noisy = SensorReading(
            timestamp,
            reading.left_rad_s + rng.gauss(0.0, 0.08),
            reading.right_rad_s + rng.gauss(0.0, 0.08),
            reading.gyro_rad_s + bias + rng.gauss(0.0, gyro_std),
        )
        fix = None
        if timestamp % FIX_PERIOD_NS == 0 and not OUTAGE_START_NS <= timestamp < OUTAGE_END_NS:
            fix = (x + rng.gauss(0.0, fix_std), y + rng.gauss(0.0, fix_std))
        observations.append(Observation(noisy, fix))
    return tuple(observations), stationary_bias


def wheel_increment(previous: SensorReading, current: SensorReading) -> tuple[float, float, float]:
    dt = (current.time_ns - previous.time_ns) / SECOND_NS
    if dt <= 0:
        raise ValueError("Sensor sample times must increase")
    left = WHEEL_RADIUS_M * dt * (previous.left_rad_s + current.left_rad_s) / 2
    right = WHEEL_RADIUS_M * dt * (previous.right_rad_s + current.right_rad_s) / 2
    return dt, (right + left) / 2, (right - left) / WHEEL_TRACK_M


def estimate_wheels(observations: Sequence[Observation]) -> tuple[Pose, ...]:
    x = y = yaw = 0.0
    poses = [(x, y, yaw)]
    for previous, current in pairwise(observations):
        _, distance, turn = wheel_increment(previous.reading, current.reading)
        x += distance * cos(yaw + turn / 2)
        y += distance * sin(yaw + turn / 2)
        yaw = wrap(yaw + turn)
        poses.append((x, y, yaw))
    return tuple(poses)


def estimate_fused(
    observations: Sequence[Observation], *, stationary_bias: float | None = None,
) -> tuple[Pose, ...]:
    """Estimate x, y, yaw, and gyro rate bias using only the observation stream."""
    track_bias = stationary_bias is not None
    bias_std = radians(0.8) if track_bias else 0.0
    bias_walk = radians(0.05) if track_bias else 0.0
    state = np.array([0.0, 0.0, 0.0, stationary_bias if track_bias else 0.0])
    covariance = np.diag([0.02**2, 0.02**2, radians(3)**2, bias_std**2])
    measurement = np.eye(4)[:2]
    measurement_noise = np.eye(2) * FIX_ASSUMED_STD_M**2
    identity = np.eye(4)
    poses = [(0.0, 0.0, 0.0)]

    for previous, current in pairwise(observations):
        dt, distance, _ = wheel_increment(previous.reading, current.reading)
        gyro = (previous.reading.gyro_rad_s + current.reading.gyro_rad_s) / 2
        turn = (gyro - state[3]) * dt
        mid_yaw = state[2] + turn / 2
        dx = distance * cos(mid_yaw)
        dy = distance * sin(mid_yaw)
        state[:3] += (dx, dy, turn)

        transition = identity.copy()
        transition[0, 2], transition[1, 2] = -dy, dx
        transition[0, 3], transition[1, 3], transition[2, 3] = dy * dt / 2, -dx * dt / 2, -dt
        distance_std = 0.006 + 0.09 * abs(distance)
        process_noise = np.diag([distance_std**2, distance_std**2, radians(2.0)**2 * dt, bias_walk**2 * dt])
        covariance = transition @ covariance @ transition.T + process_noise

        if current.position_fix is not None:
            innovation = np.asarray(current.position_fix) - measurement @ state
            projected = covariance @ measurement.T
            gain = np.linalg.solve(measurement @ projected + measurement_noise, projected.T).T
            state += gain @ innovation
            residual = identity - gain @ measurement
            covariance = residual @ covariance @ residual.T + gain @ measurement_noise @ gain.T
        state[2] = wrap(state[2])
        poses.append((float(state[0]), float(state[1]), float(state[2])))
    return tuple(poses)


def metrics(times: Sequence[int], truth: Sequence[Pose], poses: Sequence[Pose]) -> dict:
    bins = {"before_outage": [], "during_outage": [], "after_outage": []}
    for time_ns, (x, y, yaw), (px, py, pyaw) in zip(times, truth, poses, strict=True):
        if time_ns < OUTAGE_START_NS:
            phase = "before_outage"
        elif time_ns < OUTAGE_END_NS:
            phase = "during_outage"
        else:
            phase = "after_outage"
        bins[phase].append(((px - x)**2 + (py - y)**2, degrees(wrap(pyaw - yaw))**2))
    return {
        phase: {"samples": len(errors), "position_rmse_m": round(sqrt(mean(x for x, _ in errors)), 6),
                "heading_rmse_deg": round(sqrt(mean(yaw for _, yaw in errors)), 6)}
        for phase, errors in bins.items()
    }


def run_study(seeds: Sequence[int], *, traction_study: bool = False) -> dict:
    model = load_rover_model()
    runs = []
    conditions = TURN_FRICTION if traction_study else {"nominal": None}
    for route_name, route in ROUTES.items():
        for seed in seeds:
            for condition, friction in conditions.items():
                capture = capture_route(model, route, seed, turn_friction=friction)
                times = [reading.time_ns for reading in capture.readings]
                for bias in (0.0, 1.0):
                    stream, measured_bias = noisy_observations(capture, seed, bias)
                    estimates = (
                        estimate_wheels(stream), estimate_fused(stream),
                        estimate_fused(stream, stationary_bias=measured_bias),
                    )
                    row = {
                        "route": route_name, "seed": seed, "injected_gyro_bias_deg_s": bias,
                        "stationary_bias_estimate_deg_s": round(degrees(measured_bias), 6),
                        "methods": {
                            method: metrics(times, capture.ground_truth, poses)
                            for method, poses in zip(METHODS, estimates, strict=True)
                        },
                    }
                    if traction_study:
                        row["traction"] = condition
                    runs.append(row)
    return {
        "simulator": {"name": "MuJoCo", "version": mujoco.__version__},
        "position_fix_outage_seconds": [OUTAGE_START_NS / SECOND_NS, OUTAGE_END_NS / SECOND_NS],
        "seeds": list(seeds),
        **({"turn_friction_overrides": conditions} if traction_study else {}),
        "runs": runs,
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=DEFAULT_SEEDS)
    parser.add_argument("--traction-study", action="store_true", help="Pair nominal and low-traction runs.")
    parser.add_argument("--output", type=Path, help="Write the per-route and per-seed JSON evidence.")
    args = parser.parse_args()
    if any(not 0 <= seed <= MAX_SEED for seed in args.seeds):
        parser.error(f"Seeds must be between zero and {MAX_SEED}.")
    report = json.dumps(run_study(args.seeds, traction_study=args.traction_study), indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
