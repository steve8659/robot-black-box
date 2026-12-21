"""Generate a matched pair of headless MuJoCo telemetry recordings."""

from argparse import ArgumentParser
from importlib.resources import as_file, files
import json
from math import atan2, cos, sin
from pathlib import Path
from random import Random

import mujoco


SCENARIO = "indoor-left-turn-v1"
SEED = 42
MAX_SEED = 2**53 - 1
SIMULATION_STEP_NS = 10_000_000
SAMPLE_PERIOD_NS = 100_000_000
TRANSPORT_DELAY_NS = 8_000_000
DURATION_NS = 12_000_000_000
DROPOUT_START_NS = 4_000_000_000
DROPOUT_END_NS = 5_500_000_000

# Each segment ends at the specified elapsed time. Motor targets are in rad/s.
ROUTE = (
    (4_000_000_000, 5.5, 5.5),
    (8_000_000_000, 4.8, 6.2),
    (11_000_000_000, 5.5, 5.5),
    (DURATION_NS, 0.0, 0.0),
)


def simulate(run_id: str, seed: int = SEED, *, drop_imu: bool = False) -> dict:
    """Run the same route and suppress IMU packets during the fault window."""
    if seed < 0:
        raise ValueError("seed must be nonnegative")
    if not 0 <= seed <= MAX_SEED:
        raise ValueError(f"seed must be between 0 and {MAX_SEED}")
    asset = files("robot_black_box").joinpath("assets", "rover.xml")
    with as_file(asset) as path:
        model = mujoco.MjModel.from_xml_path(str(path))
    if round(model.opt.timestep * 1_000_000_000) != SIMULATION_STEP_NS:
        raise ValueError("The MJCF timestep must match SIMULATION_STEP_NS.")

    data = mujoco.MjData(model)
    base = data.joint("base")
    initial_yaw = Random(seed).uniform(-0.01, 0.01)
    base.qpos[3:7] = (cos(initial_yaw / 2), 0.0, 0.0, sin(initial_yaw / 2))

    samples = []
    starts_at_ns = 0
    for ends_at_ns, left_target, right_target in ROUTE:
        data.actuator("left_motor").ctrl[0] = left_target
        data.actuator("right_motor").ctrl[0] = right_target
        for sample_time_ns in range(starts_at_ns, ends_at_ns, SIMULATION_STEP_NS):
            if sample_time_ns % SAMPLE_PERIOD_NS == 0:
                # mj_step integrates to the new pose. Recompute derived sensor values
                # at that pose before assigning them the current timestamp.
                mujoco.mj_forward(model, data)
                for channel, values in read_channels(data).items():
                    if (
                        channel == "imu"
                        and drop_imu
                        and DROPOUT_START_NS <= sample_time_ns < DROPOUT_END_NS
                    ):
                        continue
                    samples.append(
                        {
                            "channel": channel,
                            "sequence": sample_time_ns // SAMPLE_PERIOD_NS,
                            "sample_time_ns": sample_time_ns,
                            "arrival_time_ns": sample_time_ns + TRANSPORT_DELAY_NS,
                            "values": values,
                        }
                    )
            mujoco.mj_step(model, data)
        starts_at_ns = ends_at_ns

    return {
        "schema_version": 1,
        "run_id": run_id,
        "scenario": SCENARIO,
        "seed": seed,
        "duration_ns": DURATION_NS,
        "samples": samples,
    }


def read_channels(data: mujoco.MjData) -> dict[str, dict[str, float]]:
    x, y, _, qw, qx, qy, qz = data.joint("base").qpos
    yaw = atan2(2 * (qw * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz))
    gyro_x, gyro_y, gyro_z = data.sensor("angular_velocity").data
    accel_x, accel_y, accel_z = data.sensor("linear_acceleration").data
    values = {
        "pose": {"x_m": x, "y_m": y, "yaw_rad": yaw},
        "wheel_left": {"speed_rad_s": data.sensor("left_encoder").data[0]},
        "wheel_right": {"speed_rad_s": data.sensor("right_encoder").data[0]},
        "imu": {
            "angular_velocity_x_rad_s": gyro_x,
            "angular_velocity_y_rad_s": gyro_y,
            "angular_velocity_z_rad_s": gyro_z,
            "linear_acceleration_x_m_s2": accel_x,
            "linear_acceleration_y_m_s2": accel_y,
            "linear_acceleration_z_m_s2": accel_z,
        },
        "motor": {
            "left_command": data.actuator("left_motor").ctrl[0],
            "right_command": data.actuator("right_motor").ctrl[0],
        },
    }
    return {
        channel: {name: round(float(value), 6) for name, value in readings.items()}
        for channel, readings in values.items()
    }


def generate(output_dir: Path, seed: int = SEED) -> tuple[Path, Path]:
    healthy_id, dropout_id = "run-001", "run-002"
    healthy = simulate(healthy_id, seed)
    dropout = simulate(dropout_id, seed, drop_imu=True)
    truth_path = output_dir / "evaluator" / "fault_manifest.json"
    truth_path.parent.mkdir(parents=True, exist_ok=True)
    for recording in (healthy, dropout):
        write_json(output_dir / f"{recording['run_id']}.json", recording)
    write_json(
        truth_path,
        {
            "schema_version": 1,
            "scenario": SCENARIO,
            "seed": seed,
            "simulator": {"name": "MuJoCo", "version": mujoco.__version__},
            "sample_period_ns": SAMPLE_PERIOD_NS,
            "healthy_runs": [healthy_id],
            "faults": [
                {
                    "run_id": dropout_id,
                    "matched_healthy_run_id": healthy_id,
                    "family": "sensor_dropout",
                    "channel": "imu",
                    "start_ns": DROPOUT_START_NS,
                    "end_ns": DROPOUT_END_NS,
                    "expected_missing_sequences": list(
                        range(DROPOUT_START_NS // SAMPLE_PERIOD_NS, DROPOUT_END_NS // SAMPLE_PERIOD_NS)
                    ),
                }
            ],
        },
    )
    return output_dir / f"{healthy_id}.json", output_dir / f"{dropout_id}.json"


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8")


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("recordings"))
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    if not 0 <= args.seed <= MAX_SEED:
        parser.error(f"--seed must be between 0 and {MAX_SEED}")
    for path in generate(args.output_dir, args.seed):
        print(path)


if __name__ == "__main__":
    main()
