"""Independent synthetic examples for reuse of located observations."""

from copy import deepcopy

import pytest

from niceextract.observation_recovery import _adjudicate, _compatible, recover
from niceextract.observation_sources import source_index


def _case(*, list_only=False):
    value = "7" if list_only else r"$7\mathrm{ms}$"
    roster = "- North -West -East" if list_only else "West is a node in trial Q."
    source = "Each active node waited 7 ms." if list_only else f"Each active node waited {value}."
    text = "\n".join([source, roster, "All listed nodes participated in trial Q.", "East was active."])
    refs = source_index(text)
    start = text.index(value)
    refs["e1"] = dict(start=start, end=start + len(value), quote=value)
    frozen = dict(task={"description": "Report wait times per active node.", "fields": {"delay": "Wait time"}},
                  evidence=refs)
    base = dict(id="f1", basis="direct", field="delay", subject="East", value=value, unit="ms",
                start=start, end=start + len(value), conditions="trial Q", table="", issues=[],
                refs=["e1", "s4"], bindings={"value": ["e1"], "unit": ["e1"], "entity": ["s4"]})
    proposal = dict(field="k1", value="7", unit="ms", conditions="trial Q", source="s1",
                    owners=[{"name": "West", "ref": "s2"}], evidence=["s3"])
    item = dict(id="claim", action="add", member="West", proposal=proposal,
                status="missing_member" if list_only else "missing_unit")
    return frozen, ([] if list_only else [base]), item, text


def _reply(questions, decision="yes", evidence=("s1", "s2", "s3")):
    def ask(key, data, schema, prompt):
        question, = data["questions"]
        questions.append(question)
        answer = dict(id=question["id"], decision=decision, evidence=list(evidence),
                      reason="Synthetic verification of node participation.")
        return schema.model_validate({"answers": [answer]})
    return ask


def _no_vote(*args):
    pytest.fail("An ineligible claim reached independent review")


def test_reuse_preserves_raw_formula_and_changes_only_the_supported_owner():
    frozen, rows, item, text = _case()
    before = deepcopy((frozen, rows, item))
    questions = []
    result, attempts = recover(frozen, rows, rows, [item], text, {}, _reply(questions), "reuse")
    assert (frozen, rows, item) == before
    original, addition = result
    assert original == rows[0]
    assert addition["subject"] == "West" and addition["bindings"]["entity"] == ["s2"]
    assert addition["field"] == "delay" and addition["unit"] == "ms"
    assert addition["value"] == text[addition["start"]:addition["end"]] == r"$7\mathrm{ms}$"
    assert addition["bindings"]["value"] == addition["bindings"]["unit"] == ["e1"]
    assert "s4" in addition["refs"]
    assert attempts[0]["status"] == "supported" and attempts[0]["anchor"] == "f1"
    question, = questions
    assert question["proposed_value"] == "7" and question["proposed_unit"] == "ms"
    assert set(question["required"]) == {"s1", "s2", "s3"}


@pytest.mark.parametrize("evidence", [
    ["s1", "s3"], ["s2", "s3"], ["s1", "s2"], ["s1", "s2", "s3", "invented"],
])
def test_yes_without_all_required_valid_citations_does_not_deliver(evidence):
    frozen, rows, item, text = _case()
    ask = _reply([], evidence=evidence)
    result, attempts = recover(frozen, rows, rows, [item], text, {}, ask, "reuse")
    assert result == rows and attempts[0]["status"] == "unresolved"


@pytest.mark.parametrize("vote,status", [("yes", "supported"), ("no", "rejected"), ("uncertain", "unresolved")])
def test_list_member_needs_a_separate_participation_verdict(vote, status):
    frozen, rows, item, text = _case(list_only=True)
    questions = []
    result, attempts = recover(frozen, rows, rows, [item], text, {}, _reply(questions, vote), "reuse")
    assert len(questions) == 1 and attempts[0]["status"] == status and attempts[0]["anchor"] is None
    if vote == "yes":
        assert [(r["subject"], r["value"], r["unit"]) for r in result] == [("West", "7", "ms")]
    else:
        assert not result


@pytest.mark.parametrize("case", [
    "moved", "out_of_passage", "uncertain", "unbound_unit", "different_owner",
    "two_owners", "multiple_matches", "already_reported", "semantic_rejection", "list_fragment",
])
def test_a_nearby_number_or_prior_rejection_cannot_supply_a_new_observation(case):
    frozen, rows, item, text = _case(list_only=case == "list_fragment")
    claim = item["proposal"]
    if case == "moved":
        rows[0]["start"] += 1
    elif case == "out_of_passage":
        claim["source"] = "s3"
    elif case == "uncertain":
        rows[0]["issues"] = ["source_review"]
    elif case == "unbound_unit":
        rows[0]["bindings"]["unit"] = []
    elif case == "different_owner":
        claim["owners"][0]["ref"] = "s4"
    elif case == "two_owners":
        claim["owners"].append(dict(name="West", ref="s3"))
    elif case == "multiple_matches":
        rows.append(dict(rows[0], id="f2"))
    elif case == "already_reported":
        rows[0]["subject"] = "West"
    elif case == "semantic_rejection":
        item["status"] = "rejected"
    elif case == "list_fragment":
        item["member"] = claim["owners"][0]["name"] = "Wes"
    result, attempts = recover(frozen, rows, rows, [item], text, {}, _no_vote, "reuse")
    assert result == rows and not attempts


@pytest.mark.parametrize("original,proposed,unit,proposed_unit", [
    ("−7", "7", "ms", "ms"), ("7–9", "7", "ms", "ms"), ("7", "7", "ms", "s"),
    ("7", "70", "ms", "ms"), ("1 2", "12", "", ""), ("A B", "AB", "", ""),
])
def test_presentation_matching_cannot_change_content(original, proposed, unit, proposed_unit):
    assert not _compatible(dict(value=original, unit=unit), dict(value=proposed, unit=proposed_unit))


@pytest.mark.parametrize("case,expected", [
    ("withheld", "conflicting_basis"), ("prior", "overlapping_basis"),
    ("unit", "unit_disagreement"), ("unknown_ref", "unavailable_evidence"),
    ("moved", "unavailable_evidence"), ("conflicting_proposals", "unit_disagreement"),
    ("wider_rejected", "conflicting_basis"),
])
def test_conflicts_and_unavailable_sources_are_held_before_a_vote(case, expected):
    frozen, rows, _, text = _case()
    row = dict(rows[0], id="new", basis="expansion")
    withheld, kept = [], []
    proposals = [(row, {})]
    if case == "withheld":
        withheld = rows
    elif case == "wider_rejected":
        withheld = [dict(row, end=row["end"] + 3)]
    elif case == "prior":
        kept = rows
    elif case == "unit":
        kept = rows
        row["unit"] = "s"
    elif case == "unknown_ref":
        row["required"] = ["unknown"]
    elif case == "moved":
        row["end"] -= 1
    elif case == "conflicting_proposals":
        proposals.append((dict(row, id="other", unit="s"), {}))
    result, attempts = _adjudicate(frozen["task"], frozen["evidence"], {}, text, kept,
                                   withheld, proposals, _no_vote, "reuse")
    assert result == kept
    assert [item["status"] for item in attempts] == [expected] * len(proposals)
