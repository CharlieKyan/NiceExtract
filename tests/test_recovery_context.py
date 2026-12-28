"""Synthetic checks for the boundary between a saved assertion and a review question."""

from copy import deepcopy

import pytest

from niceextract.recovery_context import context_candidates


def _span(text, quote, **attributes):
    start = text.index(quote)
    return dict(start=start, end=start + len(quote), quote=quote, **attributes)


def _sentence(gap="\n\n"):
    left = "In the field study, the median delay was"
    right = "8 ms for sensor Z."
    text = left + gap + right
    refs = {"a": _span(text, left), "b": _span(text, right)}
    fact = dict(id="f1", origin="first-pass", field="delay", subject="sensor Z", value="8",
                start=text.index("8"), end=text.index("8") + 1, unit="ms", conditions="",
                table="", scope="", issues=["source_review"], refs=["b", "a"],
                bindings=dict(entity=["b"], value=["b"], unit=["b"], context=["a"]),
                prose_recovery=dict(method="split_sentence_review", prefix="a",
                                    review_codes=["value_only_in_context"]))
    return dict(evidence=refs, facts=[fact], task={"fields": {"delay": "Reported delay"}}), text


def test_split_sentence_requires_both_original_passages():
    frozen, text = _sentence()
    snapshot = deepcopy(frozen)
    proposals, pending = context_candidates(frozen, [], text)
    assert frozen == snapshot
    assert not pending
    row, = proposals
    assert row["id"] == "context-f1" and row["basis"] == "expansion"
    assert row["required"] == ["a", "b"]
    assert text[row["start"]:row["end"]] == "8"
    assert row["bindings"]["context"] == ["a"]
    assert row["bindings"]["unit"] == ["b"]


def test_never_bridge_an_unquoted_gap_or_a_changed_source():
    frozen, text = _sentence(" although an unrelated result was ")
    assert context_candidates(frozen, [], text)[1][0]["reason"] == "unverified_sentence_boundary"
    frozen, text = _sentence()
    assert context_candidates(frozen, [], text.replace("8", "2"))[1][0]["reason"] == "source_mismatch"
    frozen["facts"][0]["issues"].append("unlocated_value")
    assert not context_candidates(frozen, [], text)[0]


def _table():
    title = "Rates under forcing"
    note = "Forcing at 2 Hz for all sites except β."
    text = title + "\n| Site | Rate |\n| α | 9 |\n| β | 4 |\n" + note
    refs = {
        "e1": _span(text, "α", table="grid", kind="cell", ref="site-a", row=1, column=0),
        "e2": _span(text, "β", table="grid", kind="cell", ref="site-b", row=2, column=0),
        "e3": _span(text, note, table="grid", kind="neighbor_after", ref="after-grid"),
        "e4": _span(text, title, table="grid", kind="caption", ref="before-grid"),
    }
    first = dict(table="grid", scope="individual", subject="α", value="α", origin="chunk1/0", issues=[],
                 bindings=dict(entity=["e1"], value=["e1"]))
    second = dict(table="grid", scope="individual", subject="β", value="β", origin="chunk2/0", issues=[],
                  bindings=dict(entity=["e2"], value=["e2"], conditions=["e3"], captions=["e4"]))
    anchor = dict(ref="site-a", quote="α")
    selected = dict(ref="after-grid", quote="Forcing at 2 Hz", relation="context")
    fields = dict(entity=dict(value="α", sources=[anchor]),
                  value=dict(value="2", sources=[selected]),
                  unit=dict(value="Hz", sources=[dict(selected, quote="2 Hz")]),
                  conditions=dict(value=None, sources=[]))
    raw = dict(record_type="frequency", anchors=[anchor], scope="individual", fields=fields)
    obs = dict(chunk="chunk1", index=4, status="rejected", raw=raw,
               reason=[dict(type="anchor_outside_window", refs=["after-grid"])])
    return dict(task={"fields": {"frequency": "Frequency"}}, facts=[first, second],
                observations=[obs], evidence=refs), text


def test_reopen_only_cited_context_and_keep_exceptions_visible():
    frozen, text = _table()
    snapshot = deepcopy(frozen)
    proposals, pending = context_candidates(frozen, [], text)
    assert frozen == snapshot
    row, = proposals
    assert not pending
    assert row["subject"] == "α" and row["unit"] == "Hz" and row["table"] == "grid"
    assert row["required"] == ["e1", "e3"]
    assert row["refs"] == ["e1", "e3", "e4"]
    assert row["bindings"]["value"] == row["bindings"]["unit"] == ["e3"]
    assert "except β" in frozen["evidence"]["e3"]["quote"]
    assert text[row["start"]:row["end"]] == "2"
    assert "e2" not in row["refs"]


@pytest.mark.parametrize("unit", ["kPa", "m"])
def test_reject_an_unsupported_or_truncated_unit_before_review(unit):
    frozen, text = _sentence()
    frozen["facts"][0]["unit"] = unit
    proposals, pending = context_candidates(frozen, [], text)
    assert not proposals and pending[0]["reason"] == "unsupported_unit"

    frozen, text = _table()
    frozen["observations"][0]["raw"]["fields"]["unit"]["value"] = unit
    proposals, pending = context_candidates(frozen, [], text)
    assert not proposals and pending[0]["reason"] == "unsupported_unit"


def test_typeset_unit_needs_its_exponent_even_when_a_shorter_quote_omits_it():
    frozen, text = _table()
    formula = r"${2}{\mathrm{\;d}}^{-1}$"
    text = text.replace("2 Hz", formula)
    note = frozen["evidence"]["e3"]
    note.update(end=len(text), quote=text[note["start"]:])
    fields = frozen["observations"][0]["raw"]["fields"]
    fields["value"]["sources"][0]["quote"] = formula
    fields["unit"]["sources"][0]["quote"] = formula
    fields["unit"]["value"] = "d-1"
    proposals, pending = context_candidates(frozen, [], text)
    assert not pending and proposals[0]["unit"] == "d-1"
    assert text[proposals[0]["start"]:proposals[0]["end"]] == "2"
    fields["unit"]["value"] = "d"
    assert not context_candidates(frozen, [], text)[0]
    fields["unit"]["sources"][0]["quote"] = "d"
    assert context_candidates(frozen, [], text)[1][0]["reason"] == "unsupported_unit"


@pytest.mark.parametrize("case", ["foreign_anchor", "foreign_value", "foreign_unit",
                                  "uncited", "other_table", "multiple_errors",
                                  "group", "partial_number", "unknown_field"])
def test_context_does_not_unlock_other_rows_or_unresolved_claims(case):
    frozen, text = _table()
    obs = frozen["observations"][0]
    raw = obs["raw"]
    if case == "foreign_anchor":
        raw["anchors"][0].update(ref="site-b", quote="β")
        raw["fields"]["entity"].update(value="β", sources=[dict(ref="site-b", quote="β")])
    elif case == "foreign_value":
        obs["reason"][0]["refs"] = ["site-b"]
        raw["fields"]["value"]["sources"][0]["ref"] = "site-b"
    elif case == "foreign_unit":
        raw["fields"]["unit"]["sources"][0]["ref"] = "site-b"
    elif case == "uncited":
        frozen["facts"][1]["bindings"]["conditions"] = []
    elif case == "other_table":
        frozen["evidence"]["e3"]["table"] = "different-grid"
    elif case == "multiple_errors":
        obs["reason"].append(dict(type="source_quote_missing"))
    elif case == "group":
        raw["scope"] = "group"
    elif case == "partial_number":
        text = text.replace("2 Hz", "12 Hz")
        frozen["evidence"]["e3"]["quote"] = "Forcing at 12 Hz for all sites except β."
        frozen["evidence"]["e3"]["end"] += 1
        raw["fields"]["value"]["sources"][0]["quote"] = "2 Hz"
    elif case == "unknown_field":
        raw["record_type"] = "different"
    proposals, pending = context_candidates(frozen, [], text)
    assert not proposals
    issue, = pending
    assert issue["id"] == "context-chunk1-4" and issue["status"] == "unresolved" and issue["reason"]


def test_same_owner_and_note_already_covered_but_a_different_event_stays_open():
    frozen, text = _table()
    prior = dict(field="frequency", subject="α", value="2", unit="Hz", conditions="other wording",
                 start=0, end=1, table="", refs=["e1", "e3"],
                 bindings=dict(entity=["e1"], context=["e3"]))
    proposals, pending = context_candidates(frozen, [prior], text)
    assert not proposals and pending[0]["status"] == "covered"
    prior["bindings"]["context"] = []
    assert len(context_candidates(frozen, [prior], text)[0]) == 1
