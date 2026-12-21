"""Preregistered operator questions, simulator routes, and independent source expectations."""

from dataclasses import dataclass
from decimal import Decimal
from importlib.resources import as_file, files
from itertools import groupby
from math import cos, hypot, sin
from random import Random


NS = 1_000_000_000
MS = 1_000_000
SAMPLING_CHANNELS = frozenset(("imu", "motor", "pose", "wheel_left", "wheel_right"))


@dataclass(frozen=True)
class Variant:
    id: str
    split: str
    seed: int
    period_ms: int
    route: tuple[tuple[int, float, float], ...]
    missing: tuple[tuple[str, int, int], ...] = ()
    lag: tuple[tuple[str, int, int], ...] = ()


VARIANTS = (
    Variant("qa-staging-reverse", "development", 401, 100,
            ((2, 2.7, 3.1), (4, -3.1, -3.1), (8, 4.2, 2.9)),
            (("imu", 25, 27),), (("wheel_right", 31, 75),)),
    Variant("qa-left-sweep", "heldout", 409, 100,
            ((3, 7.1, 5.4), (6, 5.5, 6.8), (8, 0.0, 0.0), (10, 3.3, 3.3)),
            (("imu", 28, 32),), (("motor", 17, 120), ("wheel_right", 48, 65))),
    Variant("qa-encoder-gap", "heldout", 419, 200,
            ((2, 0.0, 0.0), (5, 4.1, 6.2), (8, 6.4, 6.4), (10, -1.5, -2.0)),
            (("wheel_left", 14, 18),), (("pose", 37, 95), ("wheel_right", 32, 81))),
    Variant("qa-clean-turn", "heldout", 431, 100,
            ((3, 3.5, 3.5), (5, 5.8, 1.7), (9, 4.0, 4.0)),
            lag=(("wheel_right", 42, 50),)),
    Variant("qa-two-outages", "heldout", 439, 100,
            ((3, 6.9, 6.0), (4, 0.0, 0.0), (9, -5.0, -4.5), (11, 6.1, 7.3)),
            (("imu", 9, 11), ("imu", 44, 47)), (("imu", 14, 59), ("imu", 58, 170))),
    Variant("qa-pose-gap", "heldout", 449, 200,
            ((3, -5.0, -6.1), (6, 2.0, 4.1), (8, 4.5, 4.5), (12, 5.9, 3.1)),
            (("pose", 34, 38),), (("wheel_left", 4, 78), ("wheel_right", 50, 125))),
)


@dataclass(frozen=True)
class Question:
    recording: str
    text: str
    operation: str
    channel: str = "all"
    window_seconds: tuple[str, str] | None = None
    abstain: str | None = None

    def window(self, recording: dict) -> tuple[int, int]:
        if self.window_seconds is None:
            return (0, recording["duration_ns"])
        start, end = (int(Decimal(value) * NS) for value in self.window_seconds)
        return start, end


# Wording is registered before routing. Explicit and indirect wording appear on both splits.
QUESTIONS = (
    Question("qa-staging-reverse", "Which IMU readings are missing?", "gaps", "imu"),
    Question("qa-staging-reverse", "Could I see the rover changing position while the inertial sensor went quiet?",
             "gap_motion", "imu"),
    Question("qa-staging-reverse", "Show late packets from 2 to 4 seconds.", "late", "all", ("2", "4")),
    Question("qa-staging-reverse", "Put the two wheel speeds side by side from 2 to 4 seconds.",
             "wheels", "all", ("2", "4")),
    Question("qa-staging-reverse", "How many motor commands were recorded from 1 to 2 seconds?",
             "coverage", "motor", ("1", "2")),
    Question("qa-staging-reverse", "Why did the IMU stop reporting?", "unsupported", abstain="causal"),
    Question("qa-left-sweep", "Which stretch of inertial telemetry is absent from the record?", "gaps", "imu"),
    Question("qa-left-sweep", "Did the rover move during the IMU dropout?", "gap_motion", "imu"),
    Question("qa-left-sweep", "Which motor commands arrived behind schedule?", "late", "motor"),
    Question("qa-left-sweep", "Give me the net displacement from 7 to 9 seconds.",
             "move", "pose", ("7", "9")),
    Question("qa-left-sweep", "How many pose readings were received from 2.5 to 3.5 seconds?",
             "coverage", "pose", ("2.5", "3.5")),
    Question("qa-left-sweep", "What battery voltage did the rover have?", "unsupported", abstain="unavailable-sensor"),
    Question("qa-encoder-gap", "Between 2 and 4 seconds, which left encoder samples are missing?",
             "gaps", "wheel_left", ("2", "4")),
    Question("qa-encoder-gap", "Did the rover change where it was while the left encoder went quiet?",
             "gap_motion", "wheel_left"),
    Question("qa-encoder-gap", "Which pose updates reached us after the delivery budget?", "late", "pose"),
    Question("qa-encoder-gap", "Compare wheel speeds from 3 to 5 seconds.", "wheels", "all", ("3", "5")),
    Question("qa-encoder-gap", "What mean left encoder rate was observed from 2.8 to 3.6 seconds?",
             "coverage", "wheel_left", ("2.8", "3.6"), "empty-channel-window"),
    Question("qa-encoder-gap", "How far did the rover travel net between 7 and 9 seconds?",
             "move", "pose", ("7", "9")),
    Question("qa-clean-turn", "Are there any missing IMU readings?", "gaps", "imu"),
    Question("qa-clean-turn", "Did any right encoder measurements show up behind schedule?", "late", "wheel_right"),
    Question("qa-clean-turn", "How far did the rover move from 3 to 5 seconds?", "move", "pose", ("3", "5")),
    Question("qa-clean-turn", "Were the wheel rates alike from 3.2 to 4.6 seconds?",
             "wheels", "all", ("3.2", "4.6")),
    Question("qa-clean-turn", "Tally the observed inertial measurements from 2.4 to 3.4 seconds.",
             "coverage", "imu", ("2.4", "3.4")),
    Question("qa-clean-turn", "How far will the rover move after the recording stops?",
             "unsupported", abstain="future-motion"),
    Question("qa-two-outages", "Which portions of the inertial stream never made it into the record?", "gaps", "imu"),
    Question("qa-two-outages", "Was the rover changing position while the inertial stream was absent from 4 to 5 seconds?",
             "gap_motion", "imu", ("4", "5")),
    Question("qa-two-outages", "Did the rover move during the IMU dropout?", "gap_motion", "imu",
             abstain="multiple-overlapping-gaps"),
    Question("qa-two-outages", "Show the late readings for the IMU.", "late", "imu"),
    Question("qa-two-outages", "How many IMU readings were recorded from 0.5 to 1.5 seconds?",
             "coverage", "imu", ("0.5", "1.5")),
    Question("qa-two-outages", "Give me the net displacement from 0.5 to 1.5 seconds.",
             "move", "pose", ("0.5", "1.5")),
    Question("qa-pose-gap", "Where did the position stream skip observations?", "gaps", "pose"),
    Question("qa-pose-gap", "What was the net displacement from 6.8 to 7.6 seconds?", "move", "pose",
             ("6.8", "7.6"), "no-pose-observations"),
    Question("qa-pose-gap", "Show late packets from 9 to 11 seconds.", "late", "all", ("9", "11")),
    Question("qa-pose-gap", "How many pose readings were received from 6 to 8 seconds?",
             "coverage", "pose", ("6", "8")),
    Question("qa-pose-gap", "Compare the wheels from 2 to 13 seconds.", "wheels", "all", ("2", "13"),
             "out-of-bounds-window"),
    Question("qa-pose-gap", "Compare wheel speeds from 8 to 10 seconds.", "wheels", "all", ("8", "10")),
)


def simulate_variant(variant: Variant) -> dict:
    """Simulate the original rover asset on a new control trajectory and transport pattern."""
    import mujoco
    from robot_black_box.simulator import SIMULATION_STEP_NS, read_channels

    with as_file(files("robot_black_box").joinpath("assets", "rover.xml")) as path:
        model = mujoco.MjModel.from_xml_path(str(path))
    if round(model.opt.timestep * NS) != SIMULATION_STEP_NS:
        raise ValueError("simulation step no longer matches rover asset")
    data = mujoco.MjData(model)
    yaw = Random(variant.seed).uniform(-0.5, 0.5)
    data.joint("base").qpos[3:7] = (cos(yaw / 2), 0, 0, sin(yaw / 2))
    period = variant.period_ms * MS
    lags = {(channel, seq): delay * MS for channel, seq, delay in variant.lag}
    dropped = {(channel, seq) for channel, first, last in variant.missing for seq in range(first, last + 1)}
    start = 0
    samples = []
    for duration_seconds, left, right in variant.route:
        end = duration_seconds * NS
        data.actuator("left_motor").ctrl[0] = left
        data.actuator("right_motor").ctrl[0] = right
        for timestamp in range(start, end, SIMULATION_STEP_NS):
            if timestamp % period == 0:
                mujoco.mj_forward(model, data)
                sequence = timestamp // period
                for channel, values in read_channels(data).items():
                    key = (channel, sequence)
                    if key not in dropped:
                        samples.append({"channel": channel, "sequence": sequence, "sample_time_ns": timestamp,
                                        "arrival_time_ns": timestamp + lags.get(key, 8 * MS), "values": values})
            mujoco.mj_step(model, data)
        start = end
    return {"schema_version": 1, "run_id": variant.id, "scenario": variant.id, "seed": variant.seed,
            "duration_ns": variant.route[-1][0] * NS, "samples": samples}


def source_rows(recording: dict) -> dict[tuple[str, int], dict]:
    rows = (row for row in recording["samples"] if row["channel"] in SAMPLING_CHANNELS)
    return {(row["channel"], row["sequence"]): row for row in rows}


def oracle(case: Question, variant: Variant, recording: dict) -> dict:
    """Use authored fault injections and recompute values directly from raw telemetry rows."""
    start, end = case.window(recording)
    sources = source_rows(recording)

    def select(channel: str, lo: int = start, hi: int = end) -> list[dict]:
        rows = (row for (name, _), row in sources.items()
                if (channel == "all" or name == channel) and lo <= row["sample_time_ns"] <= hi)
        return sorted(rows, key=lambda row: (row["channel"], row["sequence"]))

    def key(row: dict) -> list:
        return [row["channel"], row["sequence"]]

    def displacement(lo: int, hi: int) -> dict:
        first, *_, last = select("pose", lo, hi)
        value = hypot(last["values"]["x_m"] - first["values"]["x_m"], last["values"]["y_m"] - first["values"]["y_m"])
        return {"kind": "displacement", "channel": "pose", "values": {
            "net_displacement_m": round(value, 6), "first_time_ns": first["sample_time_ns"],
            "last_time_ns": last["sample_time_ns"]}, "source_rows": [key(first), key(last)]}

    if case.abstain:
        return {"status": "abstained", "reason": case.abstain}

    facts = []
    channel, op = case.channel, case.operation
    if op in {"gaps", "gap_motion"}:
        for name, first, last in sorted(variant.missing):
            if channel not in {"all", name}:
                continue
            before, after = sources[name, first - 1], sources[name, last + 1]
            low, high = before["sample_time_ns"], after["sample_time_ns"]
            if low < end and high > start:
                facts.append({"kind": "gap", "channel": name, "values": {
                    "count": last - first + 1, "first_sequence": first, "last_sequence": last,
                    "before_ns": low, "after_ns": high}, "source_rows": [key(before), key(after)]})
        if op == "gap_motion":
            (gap,) = facts
            facts.append(displacement(max(start, gap["values"]["before_ns"] + 1),
                                      min(end, gap["values"]["after_ns"] - 1)))
    elif op == "late":
        for name, sequence, delay_ms in sorted(variant.lag):
            row = sources[name, sequence]
            if channel in {"all", name} and delay_ms > 50 and start <= row["sample_time_ns"] <= end:
                facts.append({"kind": "late", "channel": name, "values": {
                    "sequence": sequence, "delay_ns": delay_ms * MS, "sample_time_ns": row["sample_time_ns"]},
                    "source_rows": [key(row)]})
    elif op == "coverage":
        rows = select(channel)
        times = [row["sample_time_ns"] for row in rows]
        facts.append({"kind": "coverage", "channel": channel, "values": {
            "count": len(times), "first_time_ns": min(times), "last_time_ns": max(times)},
            "source_rows": [key(row) for row in rows]})
    elif op == "move":
        facts.append(displacement(start, end))
    elif op == "wheels":
        left = {row["sample_time_ns"]: row for row in select("wheel_left")}
        right = {row["sample_time_ns"]: row for row in select("wheel_right")}
        dates = sorted(left.keys() & right.keys())
        means = [round(sum(abs(wheel[t]["values"]["speed_rad_s"]) for t in dates) / len(dates), 6)
                 for wheel in (left, right)]
        facts.append({"kind": "wheel_comparison", "channel": "all", "values": {
            "pairs": len(dates), "left_mean_abs_rad_s": means[0], "right_mean_abs_rad_s": means[1]},
            "source_rows": [key(wheel[t]) for t in dates for wheel in (left, right)]})
    if not facts:
        rows = select(channel)
        if op not in {"gaps", "late"} or not any(len(tuple(group)) >= 2 for _, group in groupby(rows, lambda row: row["channel"])):
            raise ValueError("unsupported planned oracle")
        facts = [{"kind": "no_internal_gap" if op == "gaps" else "no_late_delivery", "channel": channel,
                  "values": {"count": 0, "inspected": len(rows)}, "source_rows": [key(row) for row in rows]}]
    return {"status": "answered", "query": {"operation": op, "channel": channel},
            "window": {"start_ns": start, "end_ns": end}, "facts": facts}
