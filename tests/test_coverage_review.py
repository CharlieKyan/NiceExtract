"""Synthetic checks of scoped additions and abstention, independent of literature labels."""

import json

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.coverage_review import Gap, Gaps, LedgerEntry, Verdicts, _evaluate, _packets
from niceextract.errors import InvalidResponseError
from niceextract.observation_sources import source_index


def part(text, ref="s1", **extra):
    return dict(text=text, ref=ref, **extra)


def member(*parts, proof=("s1",)):
    return dict(parts=list(parts), proof=list(proof))


def gap(value, *members, relation="individual", **extra):
    return Gap(parent="p", field="k1", relation=relation, members=list(members), value=value,
               support=extra.pop("support", []), conditions=extra.pop("conditions", ""), **extra)


def run(text, *claims, prior=(), blocked=(), reply=None, refs=("s1",)):
    sources = source_index(text)
    task = {"fields": {"attribute": "reported observation"}, "description": "as specified"}
    parents = {"p": LedgerEntry(field_name="attribute", sources=list(refs))}
    def ask(key, data, schema, prompt):
        if schema is Gaps:
            return Gaps(claims=[])
        assert schema is Verdicts
        answers = []
        for q in data["questions"]:
            proof = q["member"]["proof"] if q["member"] else []
            answer = dict(id=q["id"], decision="yes", participation=proof, evidence=q["required"],
                          reason="Direct source.")
            if reply:
                answer.update(reply(q))
            answers.append(answer)
        return Verdicts(answers=answers)
    return _evaluate(task, [(c, sources, {"p"}) for c in claims], parents, prior, blocked, sources, text, ask)


def test_shared_points_and_split_labels_without_numeric_or_list_heuristic():
    text = "Sites W(x), x = A or B, both sampled at −20 and +30 min."
    members = [member(part("W("), part(k), part(")")) for k in ("A", "B")]
    claims = [gap(part(v), *members, relation="shared", unit="min", unit_ref="s1") for v in ("−20", "+30")]
    rows, items = run(text, *claims)
    assert [(r["subject"], r["value"]) for r in rows] == [
        ("W(A)", "−20"), ("W(B)", "−20"), ("W(A)", "+30"), ("W(B)", "+30")]
    assert all(text[r["start"]:r["end"]] == r["value"] for r in rows)
    assert [text[s["start"]:s["end"]] for s in items[-1]["spans"]] == ["+30", "min", "W(", "B", ")"]


@pytest.mark.parametrize("kind", ["aggregate", "document", "group", "comparison"])
def test_unnamed_scope_and_qualitative_negation_survive(kind):
    rows, _ = run("No delay was observed.", gap(part("No delay was observed"), relation=kind))
    assert [(r["scope"], r["subject"], r["value"]) for r in rows] == [(kind, "", "No delay was observed")]


@pytest.mark.parametrize("relation", ["unknown", "aggregate", "group", "respective", "exception", "comparison"])
def test_never_distribute_a_collective_or_respective_statement(relation):
    claim = gap(part("fast"), member(part("Alpha")), member(part("Beta")), relation=relation)
    rows, items = run("Alpha and Beta averaged fast.", claim)
    assert not rows and [i["status"] for i in items] == ["unresolved_scope"] * 2


def test_a_roster_or_missing_member_proof_does_not_assign_the_group_result():
    claim = gap(part("fast", "s2"), member(part("Alpha"), proof=()), member(part("Beta"), proof=("s2",)),
                relation="subset")
    text = "Roster Alpha and Beta.\nSelected systems were fast."
    rows, items = run(text, claim, reply=lambda q: {"participation": []})
    assert not rows and [i["status"] for i in items] == ["missing_participation"] * 2


def test_question_owns_its_citations_and_participation_independently_of_order():
    text = "Alpha was stable.\nContext\nMore\nMore\nBeta drifted."
    a = gap(part("stable"), member(part("Alpha")))
    b = gap(part("drifted", "s5"), member(part("Beta", "s5"), proof=("s5",)), support=["s4"])
    def challenge(q):
        if q["observation"]["subject"] == "Alpha":
            assert "s5" not in q["context"]
            return {"evidence": ["s1", "s5"]}
        return {"evidence": ["s5"]}
    for claims in ((a, b), (b, a)):
        rows, items = run(text, *claims, reply=challenge, refs=("s1",))
        assert not rows and {i["status"] for i in items} == {"invalid_citation", "unavailable_evidence"}
    rows, items = run(text, b, reply=challenge, refs=("s5",))
    assert not rows and items[0]["status"] == "missing_evidence"


def test_same_location_can_have_different_occasions_without_duplicate_questions():
    text = "N logged 7 ms during setup and production."
    setup, main = [gap(part("7"), member(part("N")), unit="ms", unit_ref="s1", event=e, event_ref="s1")
                   for e in ("setup", "production")]
    rows, items = run(text, setup, setup, main)
    assert [r["occasion"] for r in rows] == ["setup", "production"]
    assert [i["status"] for i in items] == ["supported", "duplicate", "supported"]
    rows, items = run(text, setup, main, prior=rows[:1])
    assert [r["occasion"] for r in rows] == ["production"]
    assert items[0]["status"] == "covered"


def test_past_rejection_and_competing_units_are_not_overridden():
    text = "Node measured 2 min or h."
    claims = [gap(part("2"), member(part("Node")), unit=u, unit_ref="s1") for u in ("min", "h")]
    rows, items = run(text, *claims)
    assert not rows and [i["status"] for i in items] == ["unit_disagreement"] * 2
    blocked = [dict(subject="Node", field="attribute", start=14, end=15)]
    rows, items = run(text, claims[0], blocked=blocked)
    assert not rows and items[0]["status"] == "conflicting_basis"


def test_direct_cell_is_enough_for_a_name_but_cannot_cross_into_another_panel():
    text = "| Site | Time | Site | Time |\n|---|---|---|---|\n| A | 8 | B | 9 |"
    owner = member(part("A", "s5"), proof=("s5", "s6"))
    good = gap(part("8", "s6"), owner, support=["s2"])
    bad = gap(part("9", "s8"), owner, support=["s4"])
    rows, items = run(text, good, bad, refs=("s6", "s8"))
    assert [(r["subject"], r["value"]) for r in rows] == [("A", "8")]
    assert items[-1]["status"] == "table_scope"


def test_large_packet_is_not_silently_clipped():
    parents = {str(i): LedgerEntry(field_name="attribute", sources=["s1"]) for i in range(77)}
    batches = list(_packets(parents, {"s1": {}}))
    assert len(batches) > 1 and [k for b in batches for k in b] == list(parents)


def test_a_second_table_caption_cannot_supply_the_unit():
    text = ("<table><tr><th>Device</th><th>Score</th></tr><tr><td>A</td><td>3</td></tr></table>\n"
            "<table><caption>Hz</caption><tr><td>B</td><td>4</td></tr></table>")
    claim = gap(part("3", "s4"), member(part("A", "s3"), proof=("s3", "s4")), unit="Hz", unit_ref="s5")
    rows, items = run(text, claim, refs=("s4",))
    assert not rows and items[0]["status"] == "table_scope"


def test_proposals_do_not_expand_each_others_proof_sets_even_for_one_subject():
    text = "Alpha improved.\none\ntwo\nthree\nAlpha declined."
    sources = source_index(text)
    a = gap(part("improved"), member(part("Alpha")))
    b = gap(part("declined", "s5"), member(part("Alpha", "s5"), proof=("s5",))).model_copy(update={"parent": "b"})
    def ask(key, data, schema, prompt):
        q1, q2 = data["questions"]
        assert "s5" not in q1["context"] and "s1" not in q2["context"]
        return schema(answers=[dict(id=q["id"], decision="yes", participation=q["required"],
                                    evidence=["s1", "s5"], reason="Wrong extra citation") for q in (q1, q2)])
    parents = {"p": LedgerEntry(field_name="attr", sources=["s1"]),
               "b": LedgerEntry(field_name="attr", sources=["s5"])}
    rows, items = _evaluate(dict(fields={"attr": "trend"}, description="Trend per method"),
                            [(a, sources, {"p"}), (b, sources, {"b"})], parents,
                            [], [], sources, text, ask)
    assert not rows and [i["status"] for i in items] == ["invalid_citation"] * 2


def test_ambiguity_cannot_be_resolved_by_answer_order():
    text = "North used 5 Hz for calibration and collection."
    first, second = [gap(part("5 Hz"), member(part("North")), conditions=c)
                     for c in ("collection", "calibration")]
    for claims in ((first, second), (second, first)):
        rows, items = run(text, *claims)
        assert not rows and all(i["status"] == "ambiguous_occasion" for i in items)


def test_repeated_name_keeps_all_locations_but_value_requires_one():
    text = "D fitted D. D scored 2 vs 2."
    claim = gap(part("2", within="scored 2"), member(part("D")))
    rows, items = run(text, claim, gap(part("2"), member(part("D"))))
    assert len(rows) == 1 and rows[0]["start"] == text.index("2")
    assert [s["start"] for s in items[0]["spans"] if s["role"] == "name"] == [0, 9, 12]
    assert items[1]["status"] == "unlocated_value"


def test_implicit_field_and_blank_subject_reach_an_independent_review():
    task = {"columns": ["device", "rate", "use"], "prompt_description": "Rate and use per active device"}
    text = "North was active for calibration at 7 Hz."
    class Adapter:
        name = "mock"
        fail = False

        def generate(self, req):
            data = json.loads(req.messages[1]["content"]) if req.chunk_id.startswith("coverage-") else {}
            if req.chunk_id == "repair":
                reply = {"claims": [], "disputes": []}
            elif req.chunk_id == "independent":
                reply = {"claims": [dict(field="rate", value="seven", source="s1", owners=[],
                                         conditions="North for calibration", evidence=["s1"])]}
            elif req.chunk_id == "coverage-find-1":
                assert data["hints"][0][2] == ""
                reply = Gaps(claims=[gap(part(v), member(part("North"))).model_copy(
                    update={"parent": "reread-1-1", "field": f}) for f, v in (("rate", "7 Hz"), ("use", "calibration"))]
                    ).model_dump()
            elif req.chunk_id == "coverage-check-1" or req.chunk_id.startswith("coverage-check-challenge-"):
                reply = {"answers": [] if self.fail else [
                    dict(id=q["id"], decision="yes", evidence=["s1"], participation=["s1"], reason="Tested.")
                    for q in data["questions"]]}
            else:
                reply = {"records": [dict(record_type="device", values={"entity": "North", "value": "North"},
                                          quotes={"entity": text, "value": text})]}
            return BackendResponse(text=json.dumps(reply))

    backend = Adapter()
    prior = first_read(text, task, backend=backend)
    options = dict(backend=backend, review_observations=True, reread=True)
    old = compare_evidence(text, task, prior, recover_evidence="context", **options)
    result = compare_evidence(text, task, prior, recover_evidence="coverage", **options)
    assert result["arms"]["B"] == old["arms"]["B"]
    assert result["decisions"][:len(old["decisions"])] == old["decisions"]
    assert result["arms"]["C"][:-2] == old["arms"]["C"]
    assert [r["value"] for r in result["arms"]["C"][-2:]] == ["7 Hz", "calibration"]
    backend.fail = True
    with pytest.raises(InvalidResponseError, match="coverage"):
        compare_evidence(text, task, prior, recover_evidence="coverage", **options)


def test_one_shared_question_can_recover_multiple_points_without_grid_completion():
    text = "Systems M and N sampled at 10 and 30 min. N skipped the later run."
    task = dict(fields={"time": "reported points"}, description="Each active system")
    parents = {"p": LedgerEntry(field_name="time", value="10 and 30", unit="min", sources=["s1"])}
    sources = source_index(text)
    both = [member(part(k)) for k in ("M", "N")]
    first = gap(part("ten and thirty"), *both, relation="shared")
    calls = []
    def ask(key, data, schema, prompt):
        calls.append(key)
        if schema is Gaps:
            assert len(data["hints"]) == 2
            return Gaps(claims=[
                gap(part("10"), *both, relation="shared", unit="min", unit_ref="s1"),
                gap(part("30 min"), both[0], relation="individual")])
        return schema(answers=[dict(id=q["id"], decision="yes", evidence=["s1"], participation=["s1"],
                                    reason="Direct point") for q in data["questions"]])
    rows, items = _evaluate(task, [(first, sources, {"p"})], parents, [], [], sources, text, ask)
    assert calls == ["coverage-find-focus-1", "coverage-check-1",
                     "coverage-check-challenge-1-1", "coverage-check-challenge-1-2"]
    assert [(r["subject"], r["value"]) for r in rows] == [("M", "10"), ("N", "10"), ("M", "30 min")]
    assert [i["status"] for i in items[:2]] == ["unlocated_value", "unlocated_value"]


def test_common_value_over_two_events_with_same_label_requires_both_event_locations():
    text = "T recorded 8 per run in both trials.\nMorning trial.\nEvening trial."
    claims = [gap(part("8"), member(part("T")), event="trial", event_ref=s) for s in ("s2", "s3")]
    rows, _ = run(text, *claims)
    assert [r["event_ref"] for r in rows] == ["s2", "s3"]


def test_reuse_bound_formula_and_discontinuous_name_without_changing_source():
    text = r"$\mathrm{Q}/$ D-x (x = 2) ran at $50\mathrm{Hz}$."
    anchor = dict(id="p", field="attribute", subject="series", value="50", unit="Hz", basis="direct",
                  bindings={"unit": ["s1"]}, start=text.index("50"), end=text.index("50") + 2, table="",
                  scope="group", conditions="", occasion="")
    owner = member(part("Q/D-"), part("2"))
    claim = gap(part("50"), owner, unit="Hz", unit_ref="s1", relation="subset")
    rows, items = run(text, claim, prior=[anchor])
    assert [(r["subject"], r["value"], r["unit"]) for r in rows] == [("Q/D-2", r"$50\mathrm{Hz}$", "")]
    pieces = [text[p["start"]:p["end"]] for p in items[0]["spans"] if p["role"] == "part"]
    assert pieces == ["Q", "/", "D-", "2"]
    assert not run(text, claim, prior=[dict(anchor, unit="kHz")])[0]


def test_same_formula_twice_requires_a_distinguishing_reference():
    text = "North registered $7$ and later $7$."
    start = text.rindex("$7$")
    anchor = dict(id="p", field="attribute", subject="all", value="$7$", unit="", basis="direct",
                  start=start, end=start + 3, table="", scope="group", conditions="", occasion="")
    claim = gap(part("$7$"), member(part("North")))
    assert not run(text, claim)[0]
    rows, _ = run(text, claim, prior=[anchor])
    assert rows[0]["start"] == start


def test_intersecting_fragments_are_not_two_independent_parts():
    rows, items = run("North at 5 Hz.", gap(part("5 Hz"), member(part("North"), part("th"))))
    assert not rows and items[0]["status"] == "overlapping_name_parts"


def test_only_a_supported_answer_is_challenged_and_both_verdicts_are_kept():
    calls = []
    def review(q):
        calls.append(q["id"])
        assert "review" not in q and "decision" not in q
        return {"decision": "yes" if len(calls) == 1 else "uncertain"}
    rows, items = run("North did not improve.", gap(part("improve"), member(part("North"))), reply=review)
    assert not rows and len(calls) == 2
    assert items[0]["review"]["decision"] == "yes"
    assert items[0]["challenge"]["decision"] == "uncertain"


def test_an_unknown_parent_cannot_unlock_a_new_context():
    sources = source_index("Y ran.\nZ ran.")
    claim = gap(part("ran"), member(part("Y")), relation="shared")
    parents = {"p": LedgerEntry(field_name="method", sources=["s2"])}
    rows, items = _evaluate({"fields": {"method": ""}}, [(claim, sources, {"x"})], parents,
                            [], [], sources, "Y ran.\nZ ran.", None)
    assert not rows and items[0]["status"] == "unknown_parent"


def test_decimal_fragment_in_a_broken_formula_is_not_a_standalone_reading():
    text = r"R measured $_{2 5 0 . ~ 9 ~ u}$."
    rows, items = run(text, gap(part("2 5 0"), member(part("R"))))
    assert not rows and items[0]["status"] == "unlocated_value"


def test_printed_tex_unit_and_unique_anchor_have_to_describe_the_same_full_expression():
    text = r"Station V reported $40\mathrm{ms}$."
    start = text.index("40")
    anchor = dict(id="p", field="attribute", subject="", value="40", unit="ms", basis="direct",
                  start=start, end=start + 2, table="", bindings={"unit": ["s1"]},
                  scope="", conditions="", occasion="")
    claim = gap(part("40", within=text), member(part("V")), unit=r"\mathrm{ms}", unit_ref="s1")
    rows, _ = run(text, claim, prior=[anchor])
    assert rows[0]["value"] == r"$40\mathrm{ms}$" and rows[0]["unit"] == ""
    assert not run(text, claim.model_copy(update={"unit": "s"}), prior=[anchor])[0]
