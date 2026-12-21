from collections import Counter
import json

from projects.incident_summaries.diagnostic_cases import ASSESSMENTS, FIELDS, derive_facts, iter_cases


def test_diagnostic_split_has_balanced_heldout_and_blind_model_inputs():
    development = list(iter_cases("dev"))
    heldout = list(iter_cases("heldout"))
    assert len(development) == 12
    assert Counter(case.expected.assessment for case in heldout) == dict.fromkeys(ASSESSMENTS, 4)
    assert len({case.case_id for case in development + heldout}) == 44
    for case in development + heldout:
        for prompt in (case.prompt_evidence(), case.raw_prompt()):
            message = json.dumps(prompt)
            assert case.case_id not in message
            assert case.expected.assessment not in message
            assert case.expected.injected_mechanism not in message
        evidence_ids = {fact.id for fact in case.evidence}
        assert all(support and set(support) <= evidence_ids for support in case.expected.support_any)
        sources = {sample.id for sample in case.signals}
        assert len(sources) == len(case.signals)
        assert all(set(fact.source_ids) <= sources for fact in case.evidence)
        assert all(sample.channel in FIELDS for sample in case.signals)


def test_noisy_cases_distinguish_critical_gaps_motion_and_missing_evidence():
    cases = {case.case_id: case for case in iter_cases("heldout")}

    def states(case_id):
        case = cases[case_id]
        assert case.evidence == derive_facts(tuple(reversed(case.signals)))
        return {fact.id: (fact.state, fact.value) for fact in case.evidence}

    # These two cases have corroborated movement. Only the second has a
    # substantial gap while motion itself is preserved.
    assert states("heldout-09")["T"] == ("internal_gap", "1,1,1")
    assert states("heldout-14")["T"] == ("internal_gap", "3,1,1")
    assert cases["heldout-09"].expected.assessment == "normal_motion"
    assert cases["heldout-14"].expected.assessment == "transport_gap"

    # A pose sample stream can be incomplete, or it can positively contradict
    # the encoder readings. Those lead to different conclusions.
    assert states("heldout-15")["P"][0] == "unavailable"
    assert states("heldout-16")["P"][0] == "moving"
    assert states("heldout-16")["L"][0] == states("heldout-16")["R"][0] == "slow"
    assert cases["heldout-15"].expected.assessment == "insufficient_evidence"
    assert cases["heldout-16"].expected.assessment == "ambiguous_response"
