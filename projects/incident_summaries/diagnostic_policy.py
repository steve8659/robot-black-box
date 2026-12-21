"""Verify cross-signal assessments against observed facts, independently of case labels."""

from .diagnostic_model import Selection


MOTION_FACTS = ("C", "L", "R", "P")
WHEEL_FACTS = ("L", "R")


def supported_assessments(observations: dict) -> dict[str, tuple[str, ...]]:
    facts = {fact[0]: fact for fact in observations["facts"]}
    states = {code: fact[2] for code, fact in facts.items()}
    unavailable = tuple(code for code in MOTION_FACTS if states.get(code) in {None, "unavailable"})
    if unavailable:
        return {"insufficient_evidence": tuple(code for code in unavailable if code in facts)}

    command = states["C"]
    left, right = (states[code] for code in WHEEL_FACTS)
    pose = states["P"]
    if command == "idle" and pose == "stationary" and (left, right) == ("slow", "slow"):
        return {"expected_stop": ("C", "P")}
    if command != "active":
        return {"ambiguous_response": MOTION_FACTS}
    if (left, right) == ("slow", "slow") and pose == "stationary":
        return {"low_drive_response": MOTION_FACTS}
    if {left, right} == {"moving", "slow"}:
        return {"asymmetric_drive_response": ("C", *WHEEL_FACTS)}
    if (left, right) == ("moving", "moving"):
        if pose == "stationary":
            return {"traction_or_pose_disagreement": MOTION_FACTS}
        if pose == "moving":
            choices = {"normal_motion": MOTION_FACTS}
            if states.get("T") == "internal_gap":
                choices["transport_gap"] = ("C", "P", "T")
            return choices
    return {"ambiguous_response": MOTION_FACTS}


def safe_rule_selection(observations: dict) -> Selection:
    """Prioritize a corroborated motion assessment over a one-reading transport gap."""
    choices = supported_assessments(observations)
    if "transport_gap" in choices:
        transport = next(fact for fact in observations["facts"] if fact[0] == "T")
        missing = int(transport[3].split(",", 1)[0])
        if missing >= 2:
            return Selection("transport_gap", choices["transport_gap"])
    assessment, citations = next(iter(choices.items()))
    return Selection(assessment, citations)


def validate_diagnosis(selection: Selection, observations: dict) -> None:
    known = {fact[0] for fact in observations["facts"]}
    supplied = set(selection.citations)
    if len(supplied) != len(selection.citations) or supplied - known:
        raise ValueError("unknown_or_duplicate_citations")
    required = supported_assessments(observations).get(selection.assessment)
    if required is None:
        raise ValueError("unsupported_assessment")
    if not supplied.issuperset(required):
        raise ValueError("missing_supporting_citations")


ASSESSMENT_TEXT = {
    "low_drive_response": "Commands request motion, but both wheels respond slowly and the position estimate changes little.",
    "traction_or_pose_disagreement": "Both wheels report motion under active drive commands, while the pose estimate changes little. Check traction and the position estimate before assigning a cause.",
    "asymmetric_drive_response": "Both wheels were commanded to move, but their reported responses differ substantially.",
    "transport_gap": "The recording has an internal sequence gap while drive and position evidence indicates motion.",
    "expected_stop": "Drive commands are near zero and the rover remains nearly stationary.",
    "normal_motion": "Active commands, wheel rates, and position change agree that the rover is moving.",
    "insufficient_evidence": "There is too little command, wheel or pose evidence for a cross-signal assessment.",
    "ambiguous_response": "The observed command, wheel and position signals do not resolve the response pattern. Check another independent observation.",
}


def render_diagnosis(selection: Selection, observations: dict) -> dict:
    """Attach source reading IDs in code. The candidate supplies no prose or measurements."""
    validate_diagnosis(selection, observations)
    facts = {fact[0]: fact for fact in observations["facts"]}
    return {
        "assessment": selection.assessment,
        "explanation": ASSESSMENT_TEXT[selection.assessment],
        "window_ms": list(observations["window_ms"]),
        "evidence": [
            {"id": code, "signal": facts[code][1], "state": facts[code][2],
             "value": facts[code][3], "unit": facts[code][4], "source_ids": list(facts[code][5])}
            for code in selection.citations
        ],
    }
