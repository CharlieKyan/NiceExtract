"""Synthetic observations. The two readers and the final decision may disagree."""

import pytest

from niceextract.coverage_review import Gap, LedgerEntry, _evaluate
from niceextract.errors import InvalidResponseError
from niceextract.observation_grounding import Choices, Readings
from niceextract.observation_reconciliation import Resolutions, _merge_cells
from niceextract.observation_sources import source_index


def run(text, proposed, subjects, *, value="8 ms", extent="direct", kind="unresolved",
        level="individual", final="individual", original=None, verdict="fits", choices=None,
        selection=None, final_proof=None, withhold=False, duplicate=False):
    refs = source_index(text)
    task = {"fields": {"time": "reported delay"}, "description": "Report durations and their scope"}
    claim = Gap(parent="parent", field="k1", members=[dict(parts=[dict(text=proposed, ref="s1")],
                                                         proof=["s1"])],
                relation="individual", conditions="observed during the trial",
                value=dict(ref="s1", text=value), support=["s1"])
    calls = []

    def ask(key, data, schema, prompt):
        calls.append(key)
        answers = []
        for q in data["questions"]:
            if schema is Readings:
                link = dict(subjects=subjects, role="observed subject", extent=extent, evidence=["s1"],
                            witness="s1", quote=text if original is None else original, reason="Source.")
                answer = dict(meaning="duration", limits="trial", links=[link])
            elif schema is Choices:
                answer = dict(fields=["k1"] if choices is None else choices, reason="Definition.")
            elif schema is Resolutions:
                for p in q["pieces"].values():
                    assert text[p["start"]:p["end"]] == p["text"]
                pieces = list(q["pieces"]) if selection is None else selection
                answer = dict(kind=kind, pieces=pieces, reason="Separate events checked.")
            else:
                revised = key.startswith("reconcile-")
                proof = final_proof if revised and final_proof is not None else ["s1"]
                answer = dict(level=final if revised else level, decision=verdict if revised else "fits",
                              applicability="exact", evidence=proof, participation=proof,
                              reason="Statement applies at this level.")
            answers.append(dict(id=q["id"], **answer))
        if schema is Resolutions and duplicate:
            answers *= 2
        return schema(answers=answers)

    parents = {"parent": LedgerEntry(field_name="time", sources=["s1"])}
    denied = [dict(field="time", subject="East", start=0, end=len(text))] if withhold else []
    rows, log = _evaluate(task, [(claim, refs, set(parents))], parents, [], denied, refs, text, ask,
                          grounded=True, reconcile=True)
    return rows, log, calls


def test_one_explicit_joint_label_can_produce_two_separately_verified_observations():
    text = "East and West both measured 8 ms."
    rows, log, calls = run(text, "East and West", ["East", "West"], kind="each", extent="shared")
    assert [(r["subject"], r["scope"]) for r in rows] == [("East", "individual"), ("West", "individual")]
    assert log[0]["status"] == "unconfirmed_subject"
    assert log[0]["candidate"]["subject"] == "East and West"
    for item in log[1:]:
        assert item["original"] == log[0]["id"]
        name, = [s for s in item["spans"] if s["role"] == "name"]
        assert text[name["start"]:name["end"]] == item["candidate"]["subject"]
    assert calls[-2:] == ["reconcile-ground-resolve-1", "reconcile-ground-confirm-1"]
    assert [r["subject"] for r in run(text, "East and West", ["East", "West"], kind="each",
                                     extent="shared", withhold=True)[0]] == ["West"]


@pytest.mark.parametrize("extent", ["paired", "exception", "unknown", "collective"])
def test_no_shared_value_for_respective_results_exceptions_or_a_pooled_estimate(extent):
    rows, _, calls = run("East and West measured 8 ms and 9 ms.", "East and West", ["East", "West"],
                         extent=extent, kind="each")
    assert not rows and not any(k.startswith("reconcile-") for k in calls)


@pytest.mark.parametrize("names", [["East", "E"], ["East", "East"], ["East", "North"]])
def test_split_requires_complete_distinct_printed_names(names):
    assert not run("East and West measured 8 ms.", "East and West", names, extent="shared", kind="each")[0]


def test_revision_to_class_level_requires_a_second_matching_decision():
    args = ("Coastal sites reported 8 ms.", "Coastal sites", ["Coastal sites"])
    rows, items, _ = run(*args, level="group", kind="group", final="group")
    assert rows[0]["scope"] == "group"
    assert items[0]["status"] == "unproven_scope"
    assert items[0]["candidate"]["scope"] == "individual"
    assert not run(*args, level="group", kind="group")[0]
    assert not run(*args, level="group", kind="group", final="group", verdict="outside_task")[0]
    assert not run(*args, level="aggregate", kind="group", final="group")[0]


def test_joint_categories_can_be_separated_without_making_them_individuals():
    args = ("Urban and Rural sites each reported 8 ms.", "Urban and Rural", ["Urban", "Rural"])
    rows, _, _ = run(*args, extent="shared", kind="each_group", final="group")
    assert [(r["subject"], r["scope"]) for r in rows] == [("Urban", "group"), ("Rural", "group")]
    assert not run(*args, extent="shared", kind="each_group", final="individual")[0]
    rows, items, calls = run(*args, extent="shared", kind="each", final="group")
    assert [(r["subject"], r["scope"]) for r in rows] == [("Urban", "group"), ("Rural", "group")]
    assert [item["status"] for item in items[1:3]] == ["unproven_scope", "unproven_scope"]
    assert calls[-1] == "reconcile-ground-classes-1"


def test_repeated_list_cannot_fall_back_to_one_member_or_borrow_an_alias():
    text = "East and West participated. East and West both measured 8 ms."
    assert not run(text, "East and West", ["East", "West"], extent="shared", kind="omitted")[0]
    assert not run("B withdrew. A measured 8 ms.", "A", ["B"], kind="alias")[0]
    assert not run("B withdrew.[2] A measured 8 ms.", "A", ["B"], kind="alias")[0]
    assert not run("Sensor A recorded 8 ms.", "Sensor", ["Sensor A"], kind="omitted")[0]
    assert not run("Station used Relay B.", "Relay B", ["Station"], value="Relay B", kind="omitted")[0]


def test_alias_and_omission_need_full_evidence_and_revised_assessment():
    args = ("Orion (O) reported 8 ms.", "Orion", ["Orion (O)"])
    assert run(*args, kind="alias")[0][0]["subject"] == "Orion"
    assert not run(*args, kind="alias", selection=["p888"])[0]
    assert not run(*args, kind="alias", final_proof=["s8"])[0]
    assert not run(*args, kind="alias", verdict="duplicate")[0]
    assert not run(*args, kind="alias", choices=[])[0]
    with pytest.raises(InvalidResponseError, match="duplicate"):
        run(*args, kind="alias", duplicate=True)
    assert run("Node A used Relay B for 8 ms.", "Node A", ["Relay B"], kind="omitted")[0]
    assert not run("Node A withdrew. Relay B took 8 ms.", "Node A", ["Relay B"], kind="omitted")[0]


def test_bridge_must_cover_the_actual_formula_and_the_name_with_original_positions():
    text = r"Station A took trial R. R took $8\ \mathrm{ms}$."
    args = (text, "Station A", ["Station A"])
    kw = dict(kind="proof", original="Station A took trial R.", value=r"$8\ \mathrm{ms}$")
    rows, items, _ = run(*args, **kw)
    assert rows[0]["value"] == r"$8\ \mathrm{ms}$"
    assert items[0]["status"] == "incomplete_link"
    assert [p["text"] for p in items[1]["selected"]] == ["Station A took trial R.", r"R took $8\ \mathrm{ms}$."]
    assert not run(*args, selection=["p1"], **kw)[0]
    assert not run(*args, selection=["p2"], **kw)[0]
    assert not run(*args, selection=["p1", "p1", "p2"], **kw)[0]


def test_equal_values_need_the_same_explicitly_cited_cells_to_be_corroboration():
    refs = source_index("East took 8 ms.\n\n| Site | Duration |\n|---|---|\n| East | 8 ms |")
    common = dict(field="duration", scope="group", subject="East", value="8 ms", unit="", occasion="")
    prose = dict(**common, id="a", table="", bindings={"participation": ["s1", "s4", "s5"]})
    cell = dict(**common, id="b", table="table-0001", bindings=dict(value=["s5"], entity=["s4"], unit=[]))
    items = [dict(id="a", status="supported"), dict(id="b", status="supported")]
    assert _merge_cells([cell, prose], items, refs) == [prose]
    assert items[1] == dict(id="b", status="corroboration", corroborates="a")
    for other in [{**prose, "subject": "West"}, {**prose, "occasion": "day two"},
                  {**prose, "bindings": {"participation": ["s1", "s4"]}}]:
        assert _merge_cells([other, cell], [], refs) == [other, cell]
