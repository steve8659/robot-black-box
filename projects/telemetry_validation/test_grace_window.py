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


def test_close_counts_an_exact_deadline_and_leaves_a_later_timer_open():
    payload = (("x", 1.0),)
    packets = (
        ReplayPacket("pose", 0, 0, 8 * MS, payload),
        ReplayPacket("pose", 2, 200 * MS, 208 * MS, payload),
        ReplayPacket("pose", 4, 400 * MS, 408 * MS, payload),
    )
    detection = timed_alerts(packets, 508 * MS, 300)

    assert detection.alerts == {Fault(DROPOUT, "pose", 1): 508 * MS}
    assert detection.pending_at_close == {Fault(DROPOUT, "pose", 3)}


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


def test_matched_sweep_reports_latency_false_alarms_and_losses_with_open_timers():
    report = run_sweep(first_seed=54, seed_count=1)
    detectors = report["detectors"]
    loss = {method: values["by_fault"][DROPOUT] for method, values in detectors.items()}
    total_losses = report["expected_fault_counts"][DROPOUT]

    assert report["replays"] == 7
    assert 0 < loss["replay_close"]["false_positives"] < loss["grace_1000_ms"]["false_positives"]
    assert loss["grace_1000_ms"]["false_positives"] < loss["immediate_gap"]["false_positives"]
    assert loss["grace_1000_ms"]["true_positives"] == loss["immediate_gap"]["true_positives"] == total_losses
    assert detectors["grace_1000_ms"]["capture_to_alert_ms"]["p95"] > detectors["immediate_gap"]["capture_to_alert_ms"]["p95"]
    assert detectors["grace_5000_ms"]["loss_timers_open_at_close"] == loss["grace_5000_ms"]["false_negatives"] > 0
    assert detectors["immediate_gap"]["by_fault"][CONFLICT]["true_positives"] == report["expected_fault_counts"][CONFLICT]
    assert report["scenarios"]["clock_skew"]["detectors"]["immediate_gap"]["by_fault"][LATE]["false_positives"] > 0
