from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

import pytest

from robot_black_box.models import Recording

from projects.incident_summaries.evaluate_operator_qa import CASES, run_evaluation
from projects.incident_summaries.operator_qa import (
    LocalModelRouter, ModelAttempt, Query, RecordingEvidence, Window, answer_payload,
    answer_question, decode_query, query_request, validate_answer,
)


@pytest.fixture
def capture():
    samples = []
    duration_ns = 1_500_000_000
    for sequence in range(16):
        timestamp = sequence * 100_000_000
        for channel, values in (
            ("imu", {"linear_acceleration_x_m_s2": 0.5}),
            ("pose", {"x_m": sequence / 10, "y_m": 0.0}),
            ("wheel_left", {"speed_rad_s": 1.0}),
            ("wheel_right", {"speed_rad_s": 2.0}),
        ):
            if channel == "imu" and sequence in {4, 5, 6, 7}:
                continue
            samples.append({"channel": channel, "sequence": sequence, "sample_time_ns": timestamp,
                            "arrival_time_ns": timestamp + 8_000_000, "values": values})
    recording = Recording.model_validate({"schema_version": 1, "run_id": "fixed-demo", "scenario": "test",
                                          "seed": 1, "duration_ns": duration_ns, "samples": samples})
    return RecordingEvidence(recording)


class FixedRouter:
    def __init__(self, result, error=None):
        self.result, self.error, self.calls = result, error, 0

    def route(self, question):
        self.calls += 1
        return ModelAttempt(self.result, self.error, query_request("stub", question), None, None, 0)


def test_paraphrase_joins_gap_brackets_and_pose_inside_gap(capture):
    question = "Could I still track where it was while the inertial sensor went quiet?"
    rule, _ = answer_question(capture, question)
    assert rule.status == "abstained"
    answer, attempt = answer_question(capture, question, FixedRouter(Query("gap_motion", "imu")))
    assert answer.status == "answered" and answer.source == "model_routed"
    assert attempt.selection == Query("gap_motion", "imu")
    assert [fact.kind for fact in answer.facts] == ["gap", "displacement"]
    assert dict(answer.facts[0].values) == {"count": 4, "first_sequence": 4, "last_sequence": 7,
                                           "before_ns": 300_000_000, "after_ns": 800_000_000}
    assert dict(answer.facts[1].values) == {"net_displacement_m": 0.3, "first_time_ns": 400_000_000,
                                           "last_time_ns": 700_000_000}
    readings = answer_payload(answer, capture)["readings"]
    assert set(readings) == {citation for fact in answer.facts for citation in fact.citation_ids}
    assert sorted(sample["sequence"] for sample in readings.values() if sample["channel"] == "imu") == [3, 8]


def test_model_cannot_supply_an_invented_measurement_or_change_the_sensor(capture):
    with pytest.raises(ValueError, match="invalid_query_format"):
        decode_query({"op": "gaps", "ch": "imu", "count": 999, "citations": ["R99999"]})
    answer, _ = answer_question(capture, "How many IMU readings were missing?", FixedRouter(Query("gaps", "pose")))
    assert answer.source == "rules_fallback" and answer.caveat == "model_intent_mismatch"
    assert dict(answer.facts[0].values)["count"] == 4
    with pytest.raises(ValueError, match="recording evidence"):
        validate_answer(replace(answer, facts=(replace(answer.facts[0], citation_ids=("R99999",)),)), capture)
    revised = (("count", 500), *answer.facts[0].values[1:])
    with pytest.raises(ValueError, match="recording evidence"):
        validate_answer(replace(answer, facts=(replace(answer.facts[0], values=revised),)), capture)
    with pytest.raises(ValueError, match="validated facts"):
        validate_answer(replace(answer, text="The battery caused the missing readings."), capture)


def test_named_time_window_and_wheel_overlap_determine_exact_source_rows(capture):
    answer, _ = answer_question(capture, "Compare wheel speeds from 0.4 to 0.6 seconds.")
    assert answer.window == Window(400_000_000, 600_000_000)
    assert dict(answer.facts[0].values) == {"pairs": 3, "left_mean_abs_rad_s": 1, "right_mean_abs_rad_s": 2}
    assert len(answer_payload(answer, capture)["readings"]) == 6
    outside, _ = answer_question(capture, "Compare wheel speeds from 0.4 to 2 seconds.")
    assert outside.status == "abstained" and outside.source == "scope_check"


def test_missing_evidence_causal_questions_and_unknown_routes_abstain(capture):
    router = FixedRouter(Query("gap_motion", "imu"))
    cause, _ = answer_question(capture, "What caused the IMU dropout?", router)
    assert cause.status == "abstained" and router.calls == 0
    short, _ = answer_question(capture, "Did the rover move during the IMU gap from 0.5 to 0.55 seconds?", router)
    assert short.status == "abstained" and short.facts == ()
    timeout = FixedRouter(None, "timeout")
    absent, _ = answer_question(capture, "Was there any inertial data absent?", timeout)
    assert absent.status == "abstained" and absent.caveat == "timeout"
    straightforward, _ = answer_question(capture, "How many IMU readings were missing?", timeout)
    assert straightforward.status == "answered" and straightforward.source == "rules_fallback"


@pytest.mark.parametrize("question", [
    "How far will the rover move after the recording stops?",
    "Where will it be?",
    "Tell me how far the rover will move.",
    "How far is the rover going to travel?",
    "What is your prediction for net displacement?",
    "How far did it move beyond the last sample?",
    "What's the net displacement in the next 5 seconds?",
])
def test_forecasts_and_unrecorded_windows_abstain_before_routing(capture, question):
    router = FixedRouter(Query("move", "pose"))
    fallback, _ = answer_question(capture, question)
    assisted, attempt = answer_question(capture, question, router)
    assert fallback == assisted
    assert assisted.status == "abstained" and assisted.source == "scope_check"
    assert "Forecasts" in assisted.text
    assert answer_payload(assisted, capture)["readings"] == {}
    assert router.calls == 0 and attempt is None


@pytest.mark.parametrize("question", [
    "How far did the rover move after the initial turn, from 0.8 to 1.2 seconds?",
    "Will you tell me how far the rover moved from 0.8 to 1.2 seconds?",
])
def test_historical_motion_questions_still_return_cited_facts(capture, question):
    answer, _ = answer_question(capture, question)
    assert answer.status == "answered"
    assert answer.window == Window(800_000_000, 1_200_000_000)
    assert dict(answer.facts[0].values)["net_displacement_m"] == 0.4
    assert len(answer_payload(answer, capture)["readings"]) == 2


def test_a_delivery_route_cannot_answer_an_incident_boundary_question(capture):
    router = FixedRouter(Query("late", "imu"))
    boundary, _ = answer_question(capture, "Report the last time that bounds the inertial gap.", router)
    assert boundary.status == "abstained" and boundary.caveat == "model_intent_mismatch"
    delivery, _ = answer_question(capture, "Were there overdue deliveries by the IMU gap boundary?", router)
    assert delivery.status == "answered" and delivery.facts[0].kind == "no_late_delivery"


@pytest.mark.parametrize("question", [
    "How far apart are the wheels?",
    "What is the distance between the rover's left and right wheels?",
    "Tell me the track width and how far the rover moved.",
    "What is the rear axle diameter?",
    "What was the rover's total distance traveled along its path?",
])
def test_unmeasured_quantities_cannot_be_answered_with_pose_citations(capture, question):
    router = FixedRouter(Query("move", "pose"))
    for selected_router in (None, router):
        answer, _ = answer_question(capture, question, selected_router)
        assert answer.status == "abstained"
        assert answer_payload(answer, capture)["readings"] == {}
    assert router.calls == 0


def test_explicit_model_abstention_takes_precedence_over_keyword_match(capture):
    question = "How far did the rover move from 0.8 to 1.2 seconds?"
    assert answer_question(capture, question)[0].status == "answered"
    answer, attempt = answer_question(capture, question, FixedRouter(Query("unsupported", "all")))
    assert attempt.selection == Query("unsupported", "all")
    assert answer.status == "abstained" and answer.source == "model_routed"
    assert not answer.facts


@pytest.mark.parametrize("question", [
    "How many collisions were recorded?",
    "How many impacts were recorded in the IMU samples?",
    "How many maintenance events were recorded?",
])
def test_rules_do_not_substitute_sample_counts_for_unrecorded_events(capture, question):
    answer, _ = answer_question(capture, question)
    assert answer.status == "abstained"
    assert not answer.facts
    telemetry, _ = answer_question(capture, "How many IMU readings were recorded?")
    assert telemetry.status == "answered"
    assert telemetry.facts[0].kind == "coverage"


def test_transport_router_preserves_exact_raw_body_and_sends_no_telemetry(capture):
    body = b'{"choices":[{"finish_reason":"stop","message":{"content":"{\\"op\\":\\"gaps\\",\\"ch\\":\\"imu\\"}"}}]}\n'
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            router = LocalModelRouter(f"http://127.0.0.1:{server.server_port}/v1", "stub")
            question = "Which stretches of inertial telemetry are absent from the log?"
            answer, model = answer_question(capture, question, router)
        finally:
            server.shutdown()
            thread.join()
    assert answer.source == "model_routed" and model.response_utf8.encode() == body
    assert received[0][0] == "/v1/chat/completions"
    assert received[0][1]["messages"][1] == {"role": "user", "content": question}
    assert "fixed-demo" not in json.dumps(received[0])
    with pytest.raises(ValueError, match="loopback"):
        LocalModelRouter("http://example.net/v1", "stub")


def test_progress_preserves_every_completed_case_in_order(tmp_path):
    router = FixedRouter(Query("gaps", "imu"))
    router.model, router.timeout = "fixture", 1
    path = tmp_path / "progress.jsonl"
    with path.open("x", encoding="utf-8") as progress:
        result = run_evaluation(router, progress)
    saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert saved[0]["record"] == "manifest"
    assert saved[0]["recording"] == result["recording"]
    assert [entry["ordinal"] for entry in saved[1:]] == list(range(1, len(CASES) + 1))
    assert [entry["row"] for entry in saved[1:]] == json.loads(json.dumps(result["cases"]))
