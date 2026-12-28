"""Public first-read and review boundary checks with a deliberately overconfident reviewer."""
import json

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from test_compare_evidence import Mock, reading


TASK = {
    "columns": ["name", "measurement"],
    "prompt_description": "Record each station's exact measurement, unit and test. Preserve full intervals.",
}


def proposal(quote, *, value="3", unit="m", owner="AX", context=(), conditions=""):
    return dict(source=quote, value=value, unit=unit, owner=owner, context=context, conditions=conditions)


class Reviewer:
    """Repeat the same recommendations on a second read, using that read's own evidence ids."""
    name = "synthetic"

    def __init__(self, claims, citations, dispute):
        self.claims = claims
        self.citations = citations
        self.dispute = dispute

    def generate(self, request):
        data = json.loads(request.messages[1]["content"])
        quotes = data.get("document", data.get("evidence"))
        keys = {quote: ref for ref, quote in quotes.items()}
        if "questions" in data:
            answers = []
            for question in data["questions"]:
                owner = question["observation"]["subject"]
                cited = question["required"]
                if owner in self.citations:
                    cited = [keys[s] for s in self.citations[owner]]
                decision = "misassigned" if question["action"] == "classify" else "yes"
                answers.append(dict(id=question["id"], decision=decision, evidence=cited, reason="Confirmed."))
            return BackendResponse(text=json.dumps({"answers": answers}))

        field = next(k for k, field in data["fields"].items() if field[0] == "measurement")
        claims = []
        for claim in self.claims:
            ref = keys[claim["source"]]
            owner = claim["owner"]
            claims.append(dict(field=field, source=ref, value=claim["value"], unit=claim["unit"],
                               conditions=claim["conditions"], owners=[dict(name=owner, ref=ref)] if owner else [],
                               evidence=[keys[s] for s in claim["context"]]))
        result = {"claims": claims}
        if "facts" in data:
            result["disputes"] = []
            if self.dispute:
                result["disputes"].append(dict(facts=list(data["facts"]), reason="Incorrect property.",
                                               evidence=[keys[self.dispute]]))
        return BackendResponse(text=json.dumps(result))


def measurements(text, records, claims, *, reread=False, citations=None, dispute=None):
    prior = first_read(text, TASK, backend=Mock({"records": records}))
    result = compare_evidence(text, TASK, prior, review_observations=True, reread=reread,
                              backend=Reviewer(claims, citations or {}, dispute))
    assert result["status"] == "research_only"
    return [row for row in result["arms"]["C"] if row["field"] == "measurement"]


@pytest.mark.parametrize("text,fragment,unit", [
    ("AX measured −3 days.", "3 days", "days"),
    ("AX measured 13 days.", "3 days", "days"),
    ("AX measured 3.5 days.", "3", ""),
    ("AX measured 0.3 days.", "3 days", "days"),
])
def test_reusing_a_truncated_first_read_quote_does_not_bypass_original_boundaries(text, fragment, unit):
    record = reading("measurement", "3", fragment, unit=unit or None)
    assert not measurements(text, [record], [proposal(fragment, unit=unit, owner="")])


@pytest.mark.parametrize("quantity", ["3–5", "3 ± 15", "3 × 10⁻²", "− 3", "3.2"])
def test_magnitude_is_not_an_endpoint_or_a_partial_expression(quantity):
    text = f"AX measured {quantity} m."
    assert not measurements(text, [reading("name", "AX", text)], [proposal(text)])


@pytest.mark.parametrize("quantity", ["3", "−3", "3–5", "3.2", "3 ± 15"])
def test_full_reported_measurement_is_preserved(quantity):
    text = f"AX-2 measured {quantity} m."
    row, = measurements(text, [reading("name", "AX-2", text)],
                        [proposal(text, owner="AX-2", value=quantity)])
    assert (row["subject"], row["value"], row["unit"]) == ("AX-2", quantity, "m")
    assert text[row["start"]:row["end"]] == quantity


def test_a_partial_station_identifier_cannot_establish_participation():
    text = "AX-2 measured 3 m."
    assert not measurements(text, [reading("name", "AX-2", text)], [proposal(text)])


@pytest.mark.parametrize("quantity,unit", [
    ("3 days", "m"), ("3 mm", "m"), ("3 m/s", "m"), ("3 m/s", "s"), ("3 m²", "m"),
    ("3 m^2", "m"), ("3 kg m⁻²", "kg"), ("3 kg m⁻²", "m"),
])
def test_a_word_or_a_component_of_a_unit_cannot_supply_the_unit(quantity, unit):
    text = f"AX sample measured {quantity}."
    assert not measurements(text, [reading("name", "AX", text)], [proposal(text, unit=unit)])


@pytest.mark.parametrize("unit", ["mm", "m/s", "m²", "kg m⁻²"])
def test_complete_units_remain_usable(unit):
    text = f"AX measured 3 {unit}."
    row, = measurements(text, [reading("name", "AX", text)], [proposal(text, unit=unit)])
    assert row["unit"] == unit


def test_one_source_position_cannot_count_twice_after_independent_rereading():
    text = "AX measured 3 m."
    row, = measurements(text, [reading("name", "AX", text)], [proposal(text)], reread=True)
    assert row["value"] == "3" and row["subject"] == "AX"


def test_two_equal_readings_at_explicitly_distinct_points_remain_separate():
    first, second = "AX measured 3 m in May.", "AX measured 3 m in June."
    text = first + "\n" + second
    records = [reading("name", "AX", q) for q in (first, second)]
    rows = measurements(text, records, [proposal(first, conditions="May"), proposal(second, conditions="June")])
    assert sorted(row["start"] for row in rows) == [text.index("3"), text.rindex("3")]


def test_evidence_for_an_unrelated_question_in_the_batch_cannot_be_used():
    first, second = "AX measured 3 m.", "BX measured 4 m."
    records = [reading("name", "AX", first), reading("name", "BX", second)]
    rows = measurements(first + " " + second, records, [proposal(first), proposal(second, owner="BX", value="4")],
                        citations={"AX": [first, second], "BX": [second]})
    assert [(row["subject"], row["value"]) for row in rows] == [("BX", "4")]


@pytest.mark.parametrize("complete", [False, True])
def test_a_shared_unit_and_test_must_be_cited_in_the_independent_answer(complete):
    first, second = "AX measured 3.", "For AX and BX the May test reported all lengths in m."
    records = [reading("name", "AX", first), reading("name", "BX", second)]
    claims = [proposal(first, conditions="May", context=[second])]
    rows = measurements(first + " " + second, records, claims,
                        citations={"AX": [first, second] if complete else [first]})
    assert [row["unit"] for row in rows] == (["m"] if complete else [])


def test_rejected_assignment_cannot_reappear_by_changing_only_the_condition_text():
    text = "AX measured 3 m in May."
    record = reading("measurement", "3", text, subject="AX", unit="m")
    assert not measurements(text, [record], [proposal(text, conditions="May")], dispute=text)


def test_a_dispute_cannot_remove_a_row_without_the_requested_participant_evidence():
    subject, result = "Station AX reported a result.", "The measurement was 3 m."
    record = reading("measurement", "3", result, subject="AX", unit="m")
    record["quotes"]["entity"] = subject
    row, = measurements(subject + " " + result, [record], [], citations={"AX": [result]}, dispute=result)
    assert (row["subject"], row["value"]) == ("AX", "3")
