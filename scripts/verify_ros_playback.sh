#!/usr/bin/env bash
set -euo pipefail

bag=${1:?Usage: scripts/verify_ros_playback.sh BAG_DIRECTORY}
export ROS_AUTOMATIC_DISCOVERY_RANGE=${ROS_AUTOMATIC_DISCOVERY_RANGE:-LOCALHOST}
ros2 bag info "$bag"

python3 - "$bag" <<'PY'
import subprocess
import sys
from pathlib import Path
from time import monotonic

import rclpy
from geometry_msgs.msg import PoseStamped
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Imu, JointState
from trajectory_msgs.msg import JointTrajectory
import yaml

bag = Path(sys.argv[1])
metadata = yaml.safe_load((bag / "metadata.yaml").read_text(encoding="utf-8"))
topic_entries = metadata["rosbag2_bagfile_information"]["topics_with_message_count"]
expected_counts = {entry["topic_metadata"]["name"]: entry["message_count"] for entry in topic_entries}
topic_types = {
    "/robot_black_box/imu": Imu,
    "/robot_black_box/pose": PoseStamped,
    "/robot_black_box/wheel_left": JointState,
    "/robot_black_box/wheel_right": JointState,
    "/robot_black_box/motor": JointTrajectory,
}
if expected_counts.keys() != topic_types.keys() or any(count <= 0 for count in expected_counts.values()):
    raise SystemExit(f"Unexpected topics or message counts in bag: {expected_counts}")

rclpy.init()
node = rclpy.create_node("verify_robot_black_box_playback")
seen = {topic: [] for topic in topic_types}
qos = QoSProfile(depth=100, reliability=ReliabilityPolicy.BEST_EFFORT)


def callback_for(topic):
    def receive(message):
        stamp = message.header.stamp
        seen[topic].append(stamp.sec * 1_000_000_000 + stamp.nanosec)

    return receive


player = None
try:
    for topic, message_type in topic_types.items():
        node.create_subscription(message_type, topic, callback_for(topic), qos)

    player = subprocess.Popen(
        ["ros2", "bag", "play", str(bag), "--delay", "2", "--disable-keyboard-controls"],
        stdin=subprocess.DEVNULL,
    )
    deadline = monotonic() + 30
    while monotonic() < deadline and player.poll() is None:
        rclpy.spin_once(node, timeout_sec=0.1)
    if player.poll() is None:
        raise SystemExit("ROS 2 bag playback timed out")
    if player.returncode:
        raise SystemExit(f"ROS 2 bag playback exited with status {player.returncode}")

    # Let DDS deliver any final callbacks that were still queued at player shutdown.
    drain_deadline = monotonic() + 1
    while monotonic() < drain_deadline and any(
        len(seen[topic]) < expected_counts[topic] for topic in expected_counts
    ):
        rclpy.spin_once(node, timeout_sec=0.1)
    for topic, stamps in seen.items():
        if len(stamps) != expected_counts[topic]:
            raise SystemExit(f"{topic}: received {len(stamps)}, expected {expected_counts[topic]}")
        if any(second <= first for first, second in zip(stamps, stamps[1:])):
            raise SystemExit(f"{topic}: sample timestamps were not strictly increasing")
        print(f"{topic}: {len(stamps)} typed messages replayed")
finally:
    if player is not None and player.poll() is None:
        player.terminate()
        try:
            player.wait(timeout=3)
        except subprocess.TimeoutExpired:
            player.kill()
            player.wait()
    node.destroy_node()
    rclpy.shutdown()
PY
