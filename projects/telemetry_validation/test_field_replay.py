import pytest

from projects.telemetry_validation.field_replay import analyze


def test_watchdog_replays_observed_gaps_and_treats_deadline_ties_as_on_time(tmp_path):
    recording = tmp_path / "Robot1_Odometry.dat"
    recording.write_text("# timestamp v w\n42.000 0.1 0\n42.015 0.1 0\n42.080 0 0\n42.180 0 0\n")
    measured = analyze(recording)
    assert measured["observations"] == 4
    assert measured["logged_gap_ms"]["p100"] == 100
    nominal, grace, long_grace, *_ = measured["watchdogs"]
    assert nominal["staleness_alerts"] == 2
    assert grace["staleness_alerts"] == 1
    assert grace["seconds_stale_before_next_row"] == pytest.approx(0.035)
    assert long_grace["staleness_alerts"] == 0


def test_nonmonotonic_recording_is_rejected_without_sorting_away_the_error(tmp_path):
    recording = tmp_path / "Robot1_Odometry.dat"
    recording.write_text("42.020 0 0\n42.010 0 0\n")
    with pytest.raises(ValueError, match="acquisition order"):
        analyze(recording)
