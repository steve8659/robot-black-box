"""Export a Robot Black Box recording as a typed ROS 2 MCAP bag."""

from argparse import ArgumentParser
from math import cos, sin
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from rosbags.rosbag2 import StoragePlugin, Writer
from rosbags.typesys import Stores, get_typestore
from rosbags.typesys.store import Typestore

from robot_black_box.models import Recording, Sample


TOPIC_PREFIX = "/robot_black_box/"
MESSAGE_TYPES = {
    "pose": "geometry_msgs/msg/PoseStamped",
    "imu": "sensor_msgs/msg/Imu",
    "wheel_left": "sensor_msgs/msg/JointState",
    "wheel_right": "sensor_msgs/msg/JointState",
    "motor": "trajectory_msgs/msg/JointTrajectory",
}
WHEEL_JOINTS = {"wheel_left": "left_axle", "wheel_right": "right_axle"}


def export_recording(recording: Recording, path: Path) -> None:
    """Serialize capture time in message headers and use arrival time for replay."""
    if not recording.samples:
        raise ValueError("recording has no samples to export")
    if path.exists():
        raise FileExistsError(f"bag output already exists: {path}")

    seen_channels = {sample.channel for sample in recording.samples}
    unsupported_channels = seen_channels - MESSAGE_TYPES.keys()
    if unsupported_channels:
        raise ValueError(f"channels have no ROS 2 mapping: {', '.join(sorted(unsupported_channels))}")

    typestore = get_typestore(Stores.ROS2_JAZZY)
    samples = sorted(
        recording.samples,
        key=lambda sample: (sample.arrival_time_ns, sample.channel, sample.sequence),
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".mcap-", dir=path.parent) as work_dir:
        bag_path = Path(work_dir) / path.name
        with Writer(bag_path, version=9, storage_plugin=StoragePlugin.MCAP) as bag:
            connections = {
                channel: bag.add_connection(
                    TOPIC_PREFIX + channel,
                    MESSAGE_TYPES[channel],
                    typestore=typestore,
                )
                for channel in sorted(seen_channels)
            }
            for sample in samples:
                try:
                    message = to_message(sample, typestore)
                except KeyError as error:
                    raise ValueError(f"{sample.channel} sequence {sample.sequence} missing {error}") from error
                connection = connections[sample.channel]
                serialized = typestore.serialize_cdr(message, connection.msgtype)
                bag.write(connection, sample.arrival_time_ns, serialized)
        bag_path.rename(path)


def to_message(sample: Sample, typestore: Typestore):
    types = typestore.types
    sec, nanosec = divmod(sample.sample_time_ns, 1_000_000_000)
    stamp = types["builtin_interfaces/msg/Time"](sec=sec, nanosec=nanosec)
    frame_id = {"pose": "odom", "imu": "imu_link"}.get(sample.channel, "base_link")
    header = types["std_msgs/msg/Header"](stamp=stamp, frame_id=frame_id)
    values = sample.values
    message = types[MESSAGE_TYPES[sample.channel]]

    if sample.channel == "pose":
        half_yaw = values["yaw_rad"] / 2
        return message(
            header=header,
            pose=types["geometry_msgs/msg/Pose"](
                position=types["geometry_msgs/msg/Point"](values["x_m"], values["y_m"], 0.0),
                orientation=types["geometry_msgs/msg/Quaternion"](
                    0.0, 0.0, sin(half_yaw), cos(half_yaw)
                ),
            ),
        )

    if sample.channel == "imu":
        # The recording has no orientation estimate or covariance matrices.
        orientation_covariance = np.zeros(9, dtype=np.float64)
        orientation_covariance[0] = -1.0
        vector = types["geometry_msgs/msg/Vector3"]
        return message(
            header=header,
            orientation=types["geometry_msgs/msg/Quaternion"](0.0, 0.0, 0.0, 1.0),
            orientation_covariance=orientation_covariance,
            angular_velocity=vector(
                values["angular_velocity_x_rad_s"],
                values["angular_velocity_y_rad_s"],
                values["angular_velocity_z_rad_s"],
            ),
            angular_velocity_covariance=np.zeros(9, dtype=np.float64),
            linear_acceleration=vector(
                values["linear_acceleration_x_m_s2"],
                values["linear_acceleration_y_m_s2"],
                values["linear_acceleration_z_m_s2"],
            ),
            linear_acceleration_covariance=np.zeros(9, dtype=np.float64),
        )

    empty = np.empty(0, dtype=np.float64)
    if sample.channel in WHEEL_JOINTS:
        return message(
            header=header,
            name=[WHEEL_JOINTS[sample.channel]],
            position=empty,
            velocity=np.array([values["speed_rad_s"]], dtype=np.float64),
            effort=empty,
        )

    point = types["trajectory_msgs/msg/JointTrajectoryPoint"](
        positions=empty,
        velocities=np.array([values["left_command"], values["right_command"]], dtype=np.float64),
        accelerations=empty,
        effort=empty,
        time_from_start=types["builtin_interfaces/msg/Duration"](0, 0),
    )
    return message(header=header, joint_names=list(WHEEL_JOINTS.values()), points=[point])


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("output_bag", type=Path)
    args = parser.parse_args()
    try:
        recording = Recording.model_validate_json(args.recording.read_bytes())
        export_recording(recording, args.output_bag)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(args.output_bag)


if __name__ == "__main__":
    main()
