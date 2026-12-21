from collections import Counter

import pytest
from rosbags.rosbag2 import Reader
from rosbags.typesys import Stores, get_typestore

from robot_black_box.models import Recording
from robot_black_box.ros_export import export_recording
from robot_black_box.simulator import simulate


def test_typed_mcap_preserves_capture_and_arrival_times(tmp_path):
    recording = Recording.model_validate(simulate("run-002", drop_imu=True))
    bag = tmp_path / recording.run_id
    export_recording(recording, bag)

    expected = {
        "/robot_black_box/imu": ("sensor_msgs/msg/Imu", 105),
        "/robot_black_box/motor": ("trajectory_msgs/msg/JointTrajectory", 120),
        "/robot_black_box/pose": ("geometry_msgs/msg/PoseStamped", 120),
        "/robot_black_box/wheel_left": ("sensor_msgs/msg/JointState", 120),
        "/robot_black_box/wheel_right": ("sensor_msgs/msg/JointState", 120),
    }
    source_samples = {
        (f"/robot_black_box/{sample.channel}", sample.sample_time_ns): sample
        for sample in recording.samples
    }
    assert (bag / "metadata.yaml").is_file()
    assert (bag / f"{recording.run_id}.mcap").is_file()

    typestore = get_typestore(Stores.ROS2_JAZZY)
    seen = Counter()
    imu_capture_times = []
    with Reader(bag) as reader:
        assert {
            connection.topic: (connection.msgtype, connection.msgcount)
            for connection in reader.connections
        } == expected
        for connection, timestamp, data in reader.messages():
            message = typestore.deserialize_cdr(data, connection.msgtype)
            sample_time = message.header.stamp.sec * 1_000_000_000 + message.header.stamp.nanosec
            sample = source_samples[(connection.topic, sample_time)]
            assert timestamp == sample.arrival_time_ns
            seen[connection.topic] += 1
            if sample.channel == "imu":
                imu_capture_times.append(sample_time)
                assert message.angular_velocity.z == sample.values["angular_velocity_z_rad_s"]
                assert message.linear_acceleration.z == sample.values["linear_acceleration_z_m_s2"]
                assert message.orientation_covariance[0] == -1.0
            elif sample.channel == "pose":
                assert message.pose.position.x == sample.values["x_m"]
                assert message.pose.position.y == sample.values["y_m"]
            elif sample.channel == "motor":
                assert message.points[0].velocities.tolist() == [
                    sample.values["left_command"],
                    sample.values["right_command"],
                ]
            else:
                assert message.velocity.tolist() == [sample.values["speed_rad_s"]]

    assert seen == {topic: count for topic, (_, count) in expected.items()}
    assert imu_capture_times[39:41] == [3_900_000_000, 5_500_000_000]
    with pytest.raises(FileExistsError, match="bag output already exists"):
        export_recording(recording, bag)


def test_export_rejects_incomplete_sample_without_leaving_a_partial_bag(tmp_path):
    recording = Recording.model_validate(simulate("run-001"))
    recording.samples[0].values.pop("yaw_rad")
    bag = tmp_path / recording.run_id

    with pytest.raises(ValueError, match="pose sequence 0 missing 'yaw_rad'"):
        export_recording(recording, bag)
    assert list(tmp_path.iterdir()) == []
