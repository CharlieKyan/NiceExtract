"""Synthetic repair cases with independent expected spans and unchanged source rows."""
from copy import deepcopy

import pytest

from niceextract.coverage_conditions import revise
from niceextract.errors import InvalidResponseError
from niceextract.observation_sources import source_index


def _reading(text, key, owner, value, conditions="", field="output"):
    left = text.index(value)
    return dict(id=key, origin=key, field=field, value=value, subject=owner, conditions=conditions,
                basis="direct", issues=[], table="", unit="", start=left, end=left + len(value),
                occasion="", refs=["s1"], bindings={"value": ["s1"]})


def _run(text, rows, answers):
    evidence = source_index(text)
    frozen = dict(evidence=evidence, task={"description": "Record settings and output separately",
                                           "fields": {"output": "reading", "setting": "setting"}})
    before = deepcopy((rows, frozen))

    def ask(stage, data, schema, prompt):
        return schema(answers=answers(stage, data))

    result = revise(frozen, rows, [], text, evidence, ask)
    assert before == (rows, frozen)
    assert [r["id"] for r in rows] == [r["id"] for r in result[0]]
    return result


def test_respective_endpoints_and_no_invented_setting():
    text = "With rising load, the output of X rose from 12 to 34."
    rows = [_reading(text, f"a{i}", "X", n, "varying load") for i, n in enumerate(("12", "34"))]

    def answers(stage, data):
        if stage == "conditions-find-1":
            assert all("conditions" not in q for q in data["questions"])
            assert data["questions"][0]["other_values"] == ["34"]
            return [dict(id="conditions-a0", action="relative", detail="lower load", variable="load", evidence=["s1"],
                         reason="start"), dict(id="conditions-a1", action="setting", detail="400 W",
                                               evidence=["s1"], reason="unsupported")]
        assert stage == "conditions-verify-1"
        assert [q["after"] for q in data["questions"]] == ["varying load；lower load"]
        return [dict(id="conditions-a0", decision="supported", distinct_control=True, evidence=["s1"],
                     reason="first endpoint")]

    updated, checks = _run(text, rows, answers)
    assert updated[0]["conditions"] == "varying load；lower load"
    assert updated[0]["bindings"]["conditions"] == ["s1"]
    assert updated[1] == rows[1]
    assert [v["status"] for v in checks] == ["supported", "unlocated_condition"]
    assert checks[0]["before"] == "varying load" and checks[0]["after"] == updated[0]["conditions"]


def test_formula_and_disagreement_are_scoped_to_one_value():
    text = "At $−3 K$ the setting was fixed. At dusk X rose and Y fell."
    rows = [_reading(text, "setting", "test", "fixed", "$−3 K$", "setting"),
            _reading(text, "x", "X", "rose", "dusk"), _reading(text, "y", "Y", "fell", "dusk")]

    def answers(stage, data):
        if stage == "conditions-find-1":
            assert data["questions"][0]["formulas"] == {"m1": "$−3 K$"}
            return [dict(id=q["id"], action="setting", detail="at", formula="m1", evidence=["s1"],
                         reason="same test") for q in data["questions"]]
        return [dict(id="conditions-y", decision="insufficient", evidence=[], reason="unresolved"),
                dict(id="conditions-x", decision="supported", evidence=["s1"], reason="direct")]

    updated, checks = _run(text, rows, answers)
    assert updated[1]["conditions"] == "dusk；at $−3 K$"
    assert updated[2] == rows[2]
    assert checks[1]["status"] == "insufficient"


@pytest.mark.parametrize("distinct", [False, None])
def test_value_cannot_be_its_own_control(distinct):
    text = "X had output 5 and 9."
    rows = [_reading(text, x, "X", x, "output during test") for x in ("5", "9")]

    def answers(stage, data):
        if stage == "conditions-find-1":
            return [dict(id="conditions-5", action="relative", variable="output", detail="lower output",
                         evidence=["s1"], reason="self")]
        return [dict(id="conditions-5", decision="supported", distinct_control=distinct, evidence=["s1"],
                     reason="no proof of a separate setting")]

    updated, checks = _run(text, rows, answers)
    assert updated == rows
    assert checks[0]["status"] == "unconfirmed_setting"


def test_whole_setting_is_selected_without_retyping_and_reports_are_not_controls():
    text = "At load $−3 W$ the supply was fixed. At dusk X rose and Y fell."
    rows = [_reading(text, "setting", "supply", "fixed", "load $−3 W$", "setting"),
            _reading(text, "x", "X", "rose", "dusk"), _reading(text, "y", "Y", "fell", "dusk")]

    def answers(stage, data):
        if stage == "conditions-find-1":
            assert all(q["formulas"] == {"m1": "load $−3 W$"} and not q["other_values"]
                       for q in data["questions"])
            return [dict(id="conditions-x", action="setting", formula="m1", evidence=["s1"], reason="same event"),
                    dict(id="conditions-y", action="relative", detail="lower output",
                         evidence=["s1"], reason="different subject")]
        assert len(data["questions"]) == 1
        return [dict(id="conditions-x", decision="supported", evidence=["s1"], reason="observed")]

    updated, checks = _run(text, rows, answers)
    assert updated[1]["conditions"] == "dusk；load $−3 W$"
    assert updated[2] == rows[2]
    assert checks[1]["status"] == "unpaired_reference"


@pytest.mark.parametrize("sep", [";", "；"])
def test_one_correction_cannot_erase_another_confirmed_condition(sep):
    text = "Wet run of A: 5 in spring, 9 in fall."
    old = sep.join(["wet", "spring", "after maintenance"])
    rows = [_reading(text, v, "A", v, old) for v in ("5", "9")]

    def answers(stage, data):
        if stage == "conditions-find-1":
            return [dict(id="conditions-9", action="setting", detail="fall", evidence=["s1"],
                         reason="Season changed")]
        return [dict(id="conditions-9", decision="correct", replace="wet" + sep + "spring",
                     evidence=["s1"], reason="Overbroad replacement")]

    updated, checks = _run(text, rows, answers)
    assert updated == rows
    assert checks[1]["status"] == "invalid_correction"


@pytest.mark.parametrize("proof,expected", [(["s1"], "supported"), (["s2"], "invalid_verification_evidence")])
def test_replace_only_one_proven_clause_or_keep_all(proof, expected):
    text = "Wet run of A: 5 in spring, 9 in fall.\nOther run: 5 in winter."
    rows = [_reading(text, v, "A", v, "wet;spring") for v in ("5", "9")]

    def answers(stage, data):
        if stage == "conditions-find-1":
            return [dict(id="conditions-9", action="setting", detail="fall",
                         reason="wrong season", evidence=["s1"])]
        return [dict(id="conditions-9", decision="correct", replace="spring", evidence=proof, reason="same observation")]

    updated, checks = _run(text, rows, answers)
    assert checks[0]["status"] == "missing_answer" and updated[0] == rows[0]
    assert checks[1]["status"] == expected
    assert updated[1]["conditions"] == ("wet;fall" if proof == ["s1"] else "wet;spring")


def test_invalid_ids_fail_and_model_omission_does_not_count_as_rejection():
    text = "X rose from 5 to 9."
    rows = [_reading(text, v, "X", v) for v in ("5", "9")]
    with pytest.raises(InvalidResponseError):
        _run(text, rows, lambda *_: [dict(id="unknown", action="none", reason="not requested")])
    updated, checks = _run(text, rows, lambda *_: [])
    assert updated == rows
    assert {c["status"] for c in checks} == {"missing_answer"}


def test_adjacent_bilingual_caption_and_local_exception():
    text = ("表1 站点日照\n\nTable 1 light per site\n\n| Site | Time | Site | Time |\n|---|---|---|---|\n"
            "| A | 8 | B | 9 |\nNote: B taken at dusk.\n\nTable 2 Speed\n\n| Site | Speed |\n|---|---|\n| A | 4 |")
    rows = []
    for owner, value, ref, header in (("A", "8", "s8", "s4"), ("B", "9", "s10", "s6"),
                                      ("A", "4", "s16", "s14")):
        row = _reading(text, ref, owner, value)
        row.update(table="table-0001" if value != "4" else "table-0002", refs=[ref, header],
                   bindings={"value": [ref], "headers": [header], "entity": [], "unit": []})
        rows.append(row)
    rows[2]["occasion"] = "Table 2 Speed"
    rows[2]["bindings"]["captions"] = ["s12"]
    rows[2]["refs"].append("s12")

    def answers(stage, data):
        assert stage == "conditions-verify-1"
        assert [q["cells"] for q in data["questions"]] == [["s8"], ["s10"]]
        assert "s11" in data["evidence"]
        # A mistaken reference to the first panel cannot support the second.
        return [dict(id=q["id"], decision="supported", evidence=["s1", "s2", "s4"],
                     reason="panel A only") for q in data["questions"]]

    updated, checks = _run(text, rows, answers)
    assert updated[0]["occasion"] == "表1 站点日照 / Table 1 light per site"
    assert updated[0]["bindings"]["captions"] == ["s1", "s2"]
    assert updated[1:] == rows[1:]
    assert checks[1]["status"] == "invalid_verification_evidence"


def test_caption_only_response_requests_only_the_missing_cell_once():
    text = "Table 1 site times\n\n| Site | Time |\n|---|---|\n| A | 8 |"
    row = _reading(text, "a", "A", "8")
    row.update(table="table-0001", refs=["s5", "s3", "s4"],
               bindings={"value": ["s5"], "headers": ["s3"], "entity": ["s4"], "unit": []})
    calls = []

    def answers(stage, data):
        calls.append(stage)
        q, = data["questions"]
        return [dict(id=q["id"], decision="supported", evidence=["s1"] if len(calls) == 1 else ["s3"],
                     reason="title and heading align")]

    updated, checks = _run(text, [row], answers)
    assert calls == ["conditions-verify-1", "conditions-cells-1"]
    assert checks[0]["first_verification"]["evidence"] == ["s1"]
    assert checks[0]["verification"]["evidence"] == ["s1", "s3"]
    assert updated[0]["occasion"] == "Table 1 site times"


def test_observation_embedded_in_description_is_not_a_setting():
    text = "X exhibited a peak of $51$ while Y showed $54$."
    rows = [_reading(text, "other", "X", "exhibited", "peak of $51$", "setting"),
            _reading(text, "x", "X", "51", "peak"), _reading(text, "y", "Y", "54", "peak")]

    def answers(stage, data):
        assert stage == "conditions-find-1"
        return [dict(id="conditions-y", action="setting", formula="m1", evidence=["s1"], reason="wrong owner")]

    updated, checks = _run(text, rows, answers)
    assert updated == rows
    assert checks[-1]["status"] == "overlapping_basis"
