import numpy as np
from rosbags.rosbag1 import Writer
from rosbags.typesys import Stores, get_typestore

from projects.telemetry_validation.benchmark import DROPOUT, DUPLICATE, LATE
from projects.telemetry_validation.grace_window import CONFLICT
from projects.telemetry_validation.rosbag_replay import analyze_bag


def test_replay_uses_ros_sequence_numbers_and_both_original_clocks(tmp_path):
    path = tmp_path / "field.bag"
    store = get_typestore(Stores.ROS1_NOETIC)
    types = store.types
    msgtype = "sensor_msgs/msg/Imu"
    covariance = np.zeros(9)
    with Writer(path) as writer:
        connection = writer.add_connection("/imu", msgtype, typestore=store)
        for seq, source_ms, receive_ms, yaw in (
            (1, 0, 5, 0.1), (3, 20, 25, 0.1), (2, 10, 40, 0.1), (3, 20, 51, 0.1),
            (5, 75, 150, 0.1), (5, 75, 160, 0.2),
        ):
            stamp = types["builtin_interfaces/msg/Time"](1, source_ms * 1_000_000)
            header = types["std_msgs/msg/Header"](seq, stamp, "imu")
            orientation = types["geometry_msgs/msg/Quaternion"](0.0, 0.0, 0.0, 1.0)
            angular_velocity = types["geometry_msgs/msg/Vector3"](0.0, 0.0, yaw)
            acceleration = types["geometry_msgs/msg/Vector3"](0.0, 0.0, 9.8)
            message = types[msgtype](header, orientation, covariance, angular_velocity, covariance, acceleration, covariance)
            writer.write(connection, 1_000_000_000 + receive_ms * 1_000_000, store.serialize_ros1(message, msgtype))

    result = analyze_bag(path, ["/imu"])
    assert result["topics"]["/imu"]["received"] == 6
    zero = result["detectors"]["immediate_gap"]["by_topic"]["/imu"]
    fifty = result["detectors"]["grace_50_ms"]["by_topic"]["/imu"]
    assert (zero[DROPOUT], zero["sequence_alerts_with_receipt_by_close"]) == (2, 1)
    assert (fifty[DROPOUT], fifty["sequence_alerts_flushed_at_close"]) == (1, 1)
    assert (fifty[LATE], fifty[DUPLICATE], fifty[CONFLICT]) == (1, 1, 1)
