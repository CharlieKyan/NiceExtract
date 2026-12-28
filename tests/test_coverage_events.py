"""Settings are not outcome rows. Each point needs its own attendance decision."""
from copy import deepcopy

import pytest

from niceextract.coverage_events import revise
from niceextract.observation_sources import source_index


def sample(text, value="12", subject="A"):
    sources = source_index(text)
    start = text.index(value)
    row = dict(id="a", field="custom", value=value, unit="", subject=subject, conditions="survey",
               scope="individual", issues=[], start=start, end=start + len(value), refs=["s1"],
               bindings=dict(value=["s1"], entity=["s1"], unit=[]), table="", origin="s1",
               basis="direct", occasion="", target="")
    frozen = dict(task=dict(fields={"custom": "survey settings"}, description="per site"),
                  facts=[row], evidence=sources)
    return frozen, [row], [], text, sources


def plan(data, labels):
    names = [k for k, v in data["names_seen"].items() if v[0] in labels]
    assert len(names) == len(labels)
    return dict(occasion="survey", settings=list(data["settings"]), names=names)


def vote(key, *applies, proof="s2", exception=()):
    return dict(id=key, participation=[proof], applies=list(applies), exception=list(exception), unknown=[], excluded=[])


def verdict(key, **changes):
    answer = dict(id=key, decision="yes", participation=["s2"], evidence=["s1", "s2"],
                  reason="The second sentence identifies both sites surveyed in the same run.")
    return {**answer, **changes}


def test_individual_setting_can_cover_another_site_without_modifying_the_original():
    args = sample("A survey used 12 units.\nA and B completed this survey.")
    args[2].append(dict(id="hint", member="B", status="unresolved"))
    original = deepcopy(args)

    def ask(key, data, schema, prompt):
        if key == "events-plan-1":
            return schema(events=[plan(data, ["A", "B"])], other=[])
        if key == "events-members-apply-1-1":
            return schema(answers=[vote("m1", "p1")])
        if key == "events-members-apply-1-2":
            assert list(data["questions"]) == ["m2"]
            return schema(answers=[vote("m2", "p1")])
        assert key == "events-check-1-1"
        question, = data["questions"]
        return schema(answers=[verdict(question)])

    rows, checks = revise(*args, ask)
    assert args == original
    assert [r["subject"] for r in rows] == ["A", "B"]
    assert [d.get("covered_by") for d in checks if d["status"] == "covered"] == ["a"]
    assert rows[-1]["bindings"]["participation"] == ["s2"]


def test_located_sequence_needs_participation_at_each_point_and_an_independent_verdict():
    text = "Checks at 7, 9 h.\nB attended both, C attended only the second."
    frozen, rows, decisions, _, sources = sample(text, "7", "B")
    for subject in ("B", "C"):
        for value in ("7", "9"):
            start = text.index(value)
            row = dict(rows[0], id=subject + value, subject=subject, basis="reread", refs=["s1", "s2"],
                       start=start, end=start + 1, value=value)
            decisions.append(dict(id=row["id"], parent=subject, candidate=row, status="unresolved",
                                  recovery="context", excerpt=sources["s1"]["quote"], series="7,9"))

    def ask(key, data, schema, prompt):
        if key == "events-plan-1":
            assert len(data["settings"]) == 2
            return schema(events=[plan(data, ["B", "C"])], other=[])
        if key == "events-members-apply-1-1":
            return schema(answers=[vote("m1", "p1", "p2"), vote("m2", "p2", exception=["p1"])])
        assert key == "events-check-1-1"
        assert len(data["questions"]) == 3
        return schema(answers=[verdict(q) for q in data["questions"]])

    rows, checks = revise(frozen, [], decisions, text, sources, ask)
    assert [(r["subject"], r["value"]) for r in rows] == [("B", "7"), ("B", "9"), ("C", "9")]
    assert sum(i["status"] == "exception" for i in checks) == 1


@pytest.mark.parametrize(("response", "status"), [
    (dict(decision="duplicate", covered_by="not-a-row"), "unconfirmed_coverage"),
    (dict(participation=[]), "missing_participation"),
    (dict(decision="no"), "rejected"),
    (dict(evidence=["s2"]), "missing_evidence"),
])
def test_shared_parent_cannot_be_released_without_valid_evidence(response, status):
    frozen, rows, decisions, text, sources = sample("Survey depth 12.\nB participated.", subject="B")
    decisions.append(dict(id="r1", recovery="rescue", status="shared_parent", candidate=rows[0]))

    def ask(key, data, schema, prompt):
        if key == "events-plan-1":
            return schema(events=[plan(data, ["B"])], other=[])
        if key == "events-members-apply-1-1":
            return schema(answers=[vote("m1", "p1")])
        return schema(answers=[verdict(q, **response) for q in data["questions"]])

    result, checks = revise(frozen, [], decisions, text, sources, ask)
    assert result == []
    assert checks[-1]["status"] == status


def test_clipped_negative_value_does_not_open_a_review():
    def ask(*args):
        pytest.fail("Clipped negative")

    rows, checks = revise(*sample("A survey used −12 units."), ask)
    assert len(rows) == 1
    assert checks[0]["status"] == "unlocated_value"


def test_duplicate_cannot_borrow_another_subject_and_retry_resolves_missing_witness():
    args = sample("A survey used 12 units.\nA and B completed this survey.")
    args[2].append(dict(id="hint", member="B", status="unresolved"))
    seen = []

    def ask(key, data, schema, prompt):
        if key == "events-plan-1":
            return schema(events=[plan(data, ["B"])], other=[])
        if key == "events-members-apply-1-1":
            return schema(answers=[vote("m1", "p1")])
        seen.append(key)
        return schema(answers=[verdict(q, decision="duplicate", covered_by="a") for q in data["questions"]])

    rows, checks = revise(*args, ask)
    assert seen == ["events-check-1-1", "events-check-1-2"]
    assert checks[-1]["status"] == "unconfirmed_coverage"
    assert len(rows) == 1


def test_rewording_the_same_activity_cannot_multiply_one_setting():
    args = sample("A survey used 12 units.\nA and B completed this survey.")
    args[2].append(dict(id="hint", member="B", status="unresolved"))

    def ask(key, data, schema, prompt):
        if key == "events-plan-1":
            first = plan(data, ["B"])
            return schema(events=[first, dict(first, occasion="same survey")], other=[])
        if key.startswith("events-members-apply-"):
            return schema(answers=[vote("m1", "p1")])
        return schema(answers=[verdict(q) for q in data["questions"]])

    rows, checks = revise(*args, ask)
    assert [row["subject"] for row in rows] == ["A", "B"]
    assert any(i["status"] == "duplicate" for i in checks)


def test_attendance_alone_cannot_extend_a_table_cell_to_another_subject():
    from niceextract.coverage_events import _check_table_sources

    parent = dict(id="a", bindings={"headers": ["h"], "entity": ["owner"], "value": ["v"]})
    item = dict(status="supported", parents=["a"], review={"evidence": ["s1", "s5"]}, candidate={"table": "t"})
    _check_table_sources([item], [parent], {"h": ["s3"], "owner": ["s4"], "v": ["s5"]}, {}, {})
    assert item["status"] == "missing_evidence"
