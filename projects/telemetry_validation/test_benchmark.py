from collections import Counter

from projects.telemetry_validation.benchmark import (
    DELIVERY_BUDGET_NS,
    DROPOUT,
    DUPLICATE,
    LATE,
    Counts,
    Fault,
    Packet,
    immediate_gap_alerts,
    reconciled_alerts,
    replay_with_faults,
    run_benchmark,
)


def test_late_arrival_invalidates_a_streaming_gap_but_not_real_loss():
    ms = 1_000_000
    packets = (
        Packet("imu", 0, 0, 8 * ms),
        Packet("imu", 2, 200 * ms, 208 * ms),
        Packet("imu", 1, 100 * ms, 250 * ms),
        Packet("imu", 2, 200 * ms, 260 * ms),
        Packet("imu", 4, 400 * ms, 408 * ms),
    )

    assert immediate_gap_alerts(packets) == {Fault(DROPOUT, "imu", 1), Fault(DROPOUT, "imu", 3)}
    assert reconciled_alerts(packets, DELIVERY_BUDGET_NS) == {
        Fault(DROPOUT, "imu", 3),
        Fault(LATE, "imu", 1),
        Fault(DUPLICATE, "imu", 2),
    }


def test_reconciler_uses_each_channels_bounds_and_first_delivery():
    packets = (
        Packet("pose", 8, 0, DELIVERY_BUDGET_NS),
        Packet("imu", 2, 0, DELIVERY_BUDGET_NS),
        Packet("pose", 8, 0, DELIVERY_BUDGET_NS + 1),
    )

    assert immediate_gap_alerts(packets) == set()
    assert reconciled_alerts(packets, DELIVERY_BUDGET_NS) == {Fault(DUPLICATE, "pose", 8)}


def test_compound_injector_returns_repeatable_and_separate_labels():
    recording = {
        "samples": [
            {
                "channel": channel,
                "sequence": sequence,
                "sample_time_ns": sequence * 100_000_000,
                "arrival_time_ns": sequence * 100_000_000 + 8_000_000,
            }
            for channel in ("imu", "pose")
            for sequence in range(30)
        ],
    }

    packets, truth = replay_with_faults(recording, "compound", seed=13)
    assert replay_with_faults(recording, "compound", seed=13) == (packets, truth)
    assert {label.kind for label in truth} == {DROPOUT, LATE, DUPLICATE}
    multiplicity = Counter((packet.channel, packet.sequence) for packet in packets)
    for label in truth:
        key = (label.channel, label.sequence)
        if label.kind == DROPOUT:
            assert multiplicity[key] == 0
        elif label.kind == DUPLICATE:
            assert multiplicity[key] == 2
        else:
            [packet] = [p for p in packets if (p.channel, p.sequence) == key]
            assert packet.arrival_time_ns - packet.sample_time_ns > DELIVERY_BUDGET_NS


def test_unpredicted_fault_class_has_undefined_precision():
    counts = Counts()
    counts.update(set(), {Fault(LATE, "imu", 0)})
    assert counts.as_dict() == {
        "true_positives": 0,
        "false_positives": 0,
        "false_negatives": 1,
        "precision": None,
        "recall": 0,
    }


def test_reconciler_reduces_false_alerts_on_the_real_simulation():
    report = run_benchmark(first_seed=42, seed_count=2)
    baseline = report["detectors"]["immediate_gap"]
    reconciled = report["detectors"]["reconciled"]
    assert report["replays"] == 10
    assert baseline["by_fault"][DROPOUT]["false_positives"] > 0
    assert reconciled["by_fault"][DROPOUT]["false_positives"] == 0
    assert reconciled["by_fault"][LATE]["true_positives"] == 16
    assert reconciled["by_fault"][DUPLICATE]["true_positives"] == 12
    assert reconciled["healthy_false_alarms"] == 0
