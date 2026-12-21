import json

from robot_black_box import simulator


def test_headless_runs_have_matched_physics_and_a_bounded_imu_dropout(tmp_path):
    healthy_path, injected_path = simulator.generate(tmp_path)
    healthy = json.loads(healthy_path.read_text())
    injected = json.loads(injected_path.read_text())
    truth_path = tmp_path / "evaluator" / "fault_manifest.json"
    manifest = json.loads(truth_path.read_text())
    fault = manifest["faults"][0]

    assert healthy_path.name == "run-001.json"
    assert injected_path.name == "run-002.json"
    assert fault["matched_healthy_run_id"] == healthy["run_id"]
    assert fault["run_id"] == injected["run_id"]
    for field in ("schema_version", "scenario", "seed", "duration_ns"):
        assert healthy[field] == injected[field]
    assert set(injected) == {"schema_version", "run_id", "scenario", "seed", "duration_ns", "samples"}
    assert fault["family"] == "sensor_dropout"
    assert fault["channel"] == "imu"

    expected_sequences = set(fault["expected_missing_sequences"])
    assert expected_sequences == set(
        range(fault["start_ns"] // simulator.SAMPLE_PERIOD_NS, fault["end_ns"] // simulator.SAMPLE_PERIOD_NS)
    )
    assert expected_sequences
    assert injected["samples"] == [
        sample
        for sample in healthy["samples"]
        if sample["channel"] != "imu" or sample["sequence"] not in expected_sequences
    ]
    assert len(healthy["samples"]) - len(injected["samples"]) == len(expected_sequences)
    for sample in healthy["samples"]:
        assert sample["sample_time_ns"] == sample["sequence"] * simulator.SAMPLE_PERIOD_NS
        assert 0 <= sample["sample_time_ns"] < sample["arrival_time_ns"] < healthy["duration_ns"]

    poses = [sample["values"] for sample in healthy["samples"] if sample["channel"] == "pose"]
    assert poses[-1]["x_m"] > poses[0]["x_m"] + 1
    assert poses[-1]["y_m"] > poses[0]["y_m"] + 0.5
    assert poses[-1]["yaw_rad"] > poses[0]["yaw_rad"] + 0.5


def test_same_seed_reproduces_recording_bytes(tmp_path):
    first = simulator.generate(tmp_path / "first", seed=7)
    second = simulator.generate(tmp_path / "second", seed=7)
    assert [path.read_bytes() for path in first] == [path.read_bytes() for path in second]
