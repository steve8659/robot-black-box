from collections import defaultdict

import pytest

from projects.telemetry_validation.benchmark import DROPOUT, DUPLICATE, LATE, Fault
from projects.telemetry_validation.grace_window import (
    CONFLICT,
    MS,
    ReplayPacket,
    run_sweep,
    stress_replay,
    timed_alerts,
)
from robot_black_box.simulator import simulate


@pytest.mark.parametrize(("first_arrival_ms", "should_alert"), [(258, False), (259, True)])
def test_packet_at_grace_deadline_cancels_but_later_receipt_keeps_loss_alert(first_arrival_ms, should_alert):
    payload = (("x", 1.0),)
    packets = (
        ReplayPacket("imu", 0, 0, 8 * MS, payload),
        ReplayPacket("imu", 2, 200 * MS, 208 * MS, payload),
        ReplayPacket("imu", 1, 100 * MS, first_arrival_ms * MS, payload),
    )
    alerts = timed_alerts(packets, 350 * MS, 50).alerts
    loss = Fault(DROPOUT, "imu", 1)

    assert alerts.get(loss) == (258 * MS if should_alert else None)
    assert alerts[Fault(LATE, "imu", 1)] == first_arrival_ms * MS


def test_close_emits_a_due_alert_and_flushes_remaining_internal_gaps():
    payload = (("x", 1.0),)
    packets = (
        ReplayPacket("pose", 0, 0, 8 * MS, payload),
        ReplayPacket("pose", 2, 200 * MS, 208 * MS, payload),
        ReplayPacket("pose", 4, 400 * MS, 408 * MS, payload),
    )
    detection = timed_alerts(packets, 508 * MS, 300)

    assert detection.alerts == {Fault(DROPOUT, "pose", 1): 508 * MS, Fault(DROPOUT, "pose", 3): 508 * MS}
    assert detection.flushed_at_close == {Fault(DROPOUT, "pose", 3)}


def test_close_processes_boundary_receipts_before_flushing_and_never_invents_a_trailing_gap():
    payload = (("x", 1.0),)
    packets = (
        ReplayPacket("pose", 0, 0, 8 * MS, payload),
        ReplayPacket("pose", 3, 300 * MS, 308 * MS, payload),
        ReplayPacket("pose", 1, 100 * MS, 510 * MS, payload),
        ReplayPacket("pose", 5, 500 * MS, 510 * MS, payload),
    )
    detection = timed_alerts(packets, 510 * MS, 400)
    expected = {Fault(DROPOUT, "pose", 2), Fault(DROPOUT, "pose", 4)}

    assert {fault for fault in detection.alerts if fault.kind == DROPOUT} == expected
    assert all(detection.alerts[fault] == 510 * MS for fault in expected)
    assert detection.flushed_at_close == expected


def test_mixed_replay_contains_reordering_skew_burst_loss_and_conflicting_payloads():
    recording = simulate("mixed-transport-test", 54)
    replay = stress_replay(recording, "mixed", 54)
    assert replay == stress_replay(recording, "mixed", 54)
    copies = defaultdict(list)
    highest: dict[str, int] = {}
    reordered = []
    for packet in replay.packets:
        key = packet.channel, packet.sequence
        previous = highest.get(packet.channel, packet.sequence)
        if packet.sequence < previous and not copies[key]:
            reordered.append(key)
        highest[packet.channel] = max(previous, packet.sequence)
        copies[key].append(packet)

    assert reordered
    assert replay.after_close == 1
    drops = sorted((fault.channel, fault.sequence) for fault in replay.expected if fault.kind == DROPOUT)
    assert any(c == next_c and s + 1 == next_s for (c, s), (next_c, next_s) in zip(drops, drops[1:]))
    assert all(not copies[key] for key in drops)
    clock_errors = [packet.source_time_ns - replay.capture_ns[key] for key, packets in copies.items() for packet in packets]
    assert min(clock_errors) < 0 < max(clock_errors)
    for fault in replay.expected:
        if fault.kind in (DUPLICATE, CONFLICT):
            original, extra = copies[fault.channel, fault.sequence]
            assert (original.payload == extra.payload) == (fault.kind == DUPLICATE)


def test_matched_sweep_compares_complete_loss_counts_and_explains_false_alerts():
    report = run_sweep(first_seed=54, seed_count=1)
    detectors = report["detectors"]
    loss = {method: values["by_fault"][DROPOUT] for method, values in detectors.items()}
    total_losses = report["expected_fault_counts"][DROPOUT]

    assert report["replays"] == 7
    assert 0 < loss["replay_close"]["false_positives"] < loss["grace_1000_ms"]["false_positives"]
    assert loss["grace_1000_ms"]["false_positives"] < loss["immediate_gap"]["false_positives"]
    assert loss["grace_1000_ms"]["true_positives"] == loss["immediate_gap"]["true_positives"] == total_losses
    assert detectors["grace_1000_ms"]["capture_to_alert_ms"]["p95"] > detectors["immediate_gap"]["capture_to_alert_ms"]["p95"]
    assert all(counts["true_positives"] == total_losses and counts["false_negatives"] == 0 for counts in loss.values())
    assert detectors["grace_5000_ms"]["close_flush"]["true_losses"] > 0
    assert detectors["grace_1000_ms"]["false_loss_alerts"] == {
        "received_after_alert_by_close": loss["grace_1000_ms"]["false_positives"] - 2,
        "arrival_scheduled_after_close": 2,
    }
    assert detectors["immediate_gap"]["by_fault"][CONFLICT]["true_positives"] == report["expected_fault_counts"][CONFLICT]
    assert report["scenarios"]["clock_skew"]["detectors"]["immediate_gap"]["by_fault"][LATE]["false_positives"] > 0
