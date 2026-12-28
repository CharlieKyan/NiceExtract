"""Independent expectations for the evidence and delivery boundaries."""

import csv
import json

import pytest

from niceextract.joint_config import validate_rules
from niceextract.joint_delivery import deliver
from niceextract.joint_export import write_dataset
from niceextract.joint_reader import read_document


def rules():
    return validate_rules({
        "id": "test", "name": "Test", "fields": {"sample": "label", "heat": "test temperature",
            "p": "pressure", "rate": "rate", "product": "species", "winner": "best in series"},
        "subject": "sample", "instructions": "A specimen in a particular trial.",
        "partners": {"rate": "product"}, "shared": ["heat", "p", "rate"], "units": ["heat", "p", "rate"],
        "comparisons": ["winner"], "excluded_uses": {"heat": ["calcined|焙烧"]}})


def reading(field, value, quote, **kw):
    return {"table": "test", "field": field, "value": value, "subject": "AX", "quotes": [quote],
            "fit": "supported", "use": "setting", **kw}


def run(source, items, *, roster=None, experiments=()):
    def ask(stage, prompt):
        if stage == "roster":
            return {"subjects": roster or [], "experiments": list(experiments)}
        return {"readings": items}
    t = rules()
    result = read_document(source, [t], ask, max_model_calls=4, max_analysis_calls=0, pass_calls=0)
    assert not result["errors"]
    return deliver(source, result, t)


def test_shared_cross_paragraph_and_exception():
    first = "In Run X, AX, BX and CX were tested."
    second = "All participants of Run X were tested at 300 K except CX."
    third = "In Run X, CX was tested at 320 K."
    exp = dict(id="experiment-1", label="Run X", members=["AX", "BX", "CX"], exceptions=["CX"], quotes=[first, second])
    items = [reading("heat", "300", second, experiment=exp["id"], subject="", kind="shared", unit="K"),
             reading("heat", "320", third, experiment=exp["id"], subject="CX", unit="K")]
    old, new = run("\n\n".join((first, second, third)), items, experiments=[exp])
    assert {(r["sample"], r["heat"]) for r in new["rows"]} == {("AX", "300"), ("BX", "300"), ("CX", "320")}
    assert len(new["observations"][0]["row_ids"]) == 2
    assert len(old["not_comparable"]) == 1
    assert not any(r["sample"] == "BX" for r in old["rows"])
    assert new["lineage"]["rows"][0]["occasion_label"] == "Run X"


def test_anonymous_and_group_are_never_individual_results():
    a = "AX and BX were prepared."
    b = "All runs used 305 K."
    c = "Series J gave a mean of 82%."
    _, d = run("\n".join((a, b, c)), [
        reading("heat", "305", b, unit="K", kind="shared", subject=""),
        reading("rate", "82", c, subject="Series J", use="measured", kind="group", unit="%")])
    assert [(r["sample"], r["heat"], r["rate"]) for r in d["rows"]] == [(None, "305", None), ("Series J", None, "82")]
    assert [r["record_level"] for r in d["lineage"]["rows"]] == ["experiment", "group"]
    assert [r["grades"] for r in d["lineage"]["rows"]] == [{"heat": "B"}, {"rate": "B"}]


def test_partial_cell_does_not_remove_neighbor(tmp_path):
    q = "AX was tested at 300 K and pressure 4."
    _, d = run(q, [reading("heat", "300", q, unit="K"), reading("p", "4", q)])
    assert d["lineage"]["rows"][0]["grades"] == {"heat": "A", "p": "B"}
    dest = write_dataset(d, tmp_path / "export")
    strict = json.loads((dest / "strict.json").read_text("utf-8"))
    assert [(r["sample"], r["heat"], r["p"]) for r in strict["rows"]] == [("AX", "300", None)]
    with (dest / "strict.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["p"] == "" and "p [B]" not in rows[0]["逐格判定"]
    assert "单位" in (dest / "pending.csv").read_text(encoding="utf-8-sig")
    with pytest.raises(FileExistsError):
        write_dataset(d, dest)


def test_multiple_products_separate_and_missing_partner_stays_qualified():
    q = "AX gave 20% P and 10% Q."
    _, d = run(q, [reading("rate", v, q, unit="%", use="measured", partner=p)
                   for v, p in [("20", "P"), ("10", "Q")]])
    assert [(r["product"], r["rate"]) for r in d["rows"]] == [("P", "20"), ("Q", "10")]
    _, d = run(q, [reading("rate", "20", q, unit="%", use="measured")])
    assert d["lineage"]["rows"][0]["grades"]["rate"] == "B"
    assert d["rows"][0]["product"] is None


@pytest.mark.parametrize("quote,kwargs", [
    ("AX was calcined at 300 K.", {"unit": "K"}),
    ("BX was tested at 300 K.", {"unit": "K"}),
    ("AX was tested at 300 K.", {"unit": "Pa"}),
    ("AX was tested at 300 K.", {"unit": "K", "point": "after 9 h"}),
    ("AX was tested at 300 K.", {"unit": "K", "fit": "rejected"}),
    ("AX: simulation input 300 K.", {"unit": "K", "use": "measured"}),
])
def test_wrong_use_wrong_origin_or_invented_qualifier(quote, kwargs):
    _, d = run(quote, [reading("heat", "300", quote, **kwargs)])
    assert not d["rows"] and d["observations"][0]["grade_reason"]


def test_contradictory_readings_and_unscoped_rank_are_held():
    first, second, third = "AX used 300 K.", "AX used 310 K.", "AX was the best."
    _, d = run("\n".join((first, second, third)), [reading("heat", "300", first, unit="K"),
               reading("heat", "310", second, unit="K"), reading("winner", "best", third, use="description")])
    assert d["rows"] == [] and len(d["observations"]) == 3


def test_table_requires_matching_physical_header_and_owner():
    text = "| Sample | P (%) | Q (%) |\n|---|---|---|\n| AX | 30 | 40 |\n| BX | 20 | 30 |\n"
    a = dict(table="test", field="rate", value="30", subject="AX", fit="supported",
             use="measured", unit="%", partner="P", refs=["table-0001:row0", "table-0001:row1"])
    old, d = run(text, [a])
    assert [(r["sample"], r["product"], r["rate"]) for r in d["rows"]] == [("AX", "P", "30")]
    assert old["observations"][0]["table_context"]["owner"]["quote"] == "AX"
    for change in [{"subject": "BX"}, {"partner": "Q"}, {"refs": ["table-0001:row1"]}]:
        _, d = run(text, [{**a, **change}])
        assert not d["rows"]


@pytest.mark.parametrize("quote,field,value,kwargs", [
    ("AX at 300 K and 2 MPa.", "heat", "300", {"unit": "MPa"}),
    ("AX at 300 K after 1 h and 400 K after 2 h.", "heat", "400", {"unit": "K", "point": "1 h"}),
    ("AX gave 25% P and 50% Q.", "rate", "25", {"unit": "%", "partner": "Q"}),
    ("AX used 300 to 400 K.", "heat", "400", {"unit": "K"}),
    ("AX had a group mean of 90%.", "rate", "90", {"unit": "%"}),
])
def test_no_cross_pairing_or_disaggregation(quote, field, value, kwargs):
    _, d = run(quote, [reading(field, value, quote, **kwargs)])
    assert not d["rows"]


def test_explicit_participation_and_missing_exceptions():
    first = "AX and BX were tested in Run X."
    second = "Run X used 300 K."
    exp = dict(id="x", label="Run X", members=["AX", "BX"], quotes=[first])
    def placed(clause, event):
        _, d = run(first + "\n\n" + clause, [
            reading("heat", "300", clause, unit="K", subject="", kind="shared", experiment="x")],
            experiments=[event])
        return [row["sample"] for row in d["rows"]]
    assert placed(second, exp) == ["AX", "BX"]
    assert placed("All members of Run X except BX and CX used 300 K.",
                  {**exp, "members": ["AX", "BX", "CX"], "exceptions": ["BX"]}) == [None]
    assert placed("AX and BX in Run Y were both tested at 300 K.", {**exp, "members": ["CX"]}) == [None]


def test_model_input_output_and_measurement_remain_separate():
    a, b, c = "AX model parameter 5 K.", "AX simulated 6 K.", "AX measured 7 K."
    _, d = run("\n".join([a, b, c]), [
        reading("heat", v, q, unit="K", use=u) for q, v, u in
        [(a, "5", "model"), (b, "6", "simulated"), (c, "7", "measured")]])
    assert [r["heat"] for r in d["rows"]] == ["5", "6", "7"]
    assert [o["measurement_use"] for o in d["observations"]] == ["model_input", "model_output", "measured"]


def test_catalogue_relation_is_a_lead_not_a_parent_reading():
    a = "Core AX came from Layer Z."
    b = "Core AX was measured at 300 K."
    roster = [{"label": "Core AX", "parent": "Layer Z", "relation": "sample_of", "quotes": [a]}]
    _, d = run(a + "\n" + b, [reading("heat", "300", b, subject="Core AX", unit="K"),
                               reading("heat", "300", b, subject="Layer Z", unit="K")], roster=roster)
    assert [r["sample"] for r in d["rows"]] == ["Core AX"]
    assert d["lineage"]["relations"][0]["evidence"][0]["quote"] == a


def test_reject_swapped_respectively_even_if_supported():
    q = "AX and BX gave 40% and 70%, respectively."
    roster = [{"label": name, "quotes": [q]} for name in ("AX", "BX")]
    _, d = run(q, [reading("rate", v, q, subject=n, unit="%") for n, v in [("AX", "40"), ("BX", "40")]],
               roster=roster)
    assert [(r["sample"], r["rate"]) for r in d["rows"]] == [("AX", "40")]


def test_rejected_reading_cannot_escape_by_adding_unit():
    q = "AX used 300 K."
    t = rules()
    def ask(stage, prompt):
        return {"roster": {"subjects": [], "experiments": []},
                "read": {"readings": [reading("heat", "300", q)]},
                "review": {"reviews": [{"id": "r1", "status": "rejected", "quotes": [q]}],
                           "readings": [reading("heat", "300", q, unit="K")]}}[stage]
    result = read_document(q, [t], ask, max_model_calls=3, max_analysis_calls=1, pass_calls=0)
    _, d = deliver(q, result, t)
    assert len(d["observations"]) == 2 and not d["rows"]


def test_unverified_qualifier_does_not_appear_as_fact():
    q = "AX used 300–400 K."
    _, d = run(q, [reading("heat", "300–400", q, unit="K", conditions="at 8 MPa")])
    assert d["rows"][0]["heat"] == "300–400"
    assert d["observations"][0]["conditions"] is None
    assert d["lineage"]["rows"][0]["grades"] == {"heat": "B"}



@pytest.mark.parametrize("q", ["AX is a core. Layer C has 300 K.", "AX was not tested at 300 K.",
                               "AX and BX showed a mean of 300 K."])
def test_other_sentence_negation_and_average_do_not_prove_ownership(q):
    _, d = run(q, [reading("heat", "300", q, unit="K")])
    assert not d["rows"]


@pytest.mark.parametrize("q,names", [
    ("In Run X, AX and BX both used 300 K.", ["AX", "BX"]),
    ("In Run X, all measurements on AX were at 300 K.", ["AX"]),
    ("All participants of Run X were not tested at 300 K.", []),
])
def test_subsets_are_not_all_participants(q, names):
    first = "In Run X, AX, BX and CX were tested."
    exp = dict(id="x", label="Run X", members=["AX", "BX", "CX"], quotes=[first])
    _, d = run(first + "\n\n" + q, [reading("heat", "300", q, unit="K", kind="shared",
               experiment="x", subject="")], experiments=[exp])
    assert [r["sample"] for r in d["rows"]] == names


def test_partner_source_and_query_contract():
    from niceextract.dataset import query_dataset
    q = "AX yielded 20% P."
    _, d = run(q, [reading("rate", "20", q, partner="P", unit="%", use="measured")],
               roster=[{"label": "AX", "quotes": [q]}])
    entries = query_dataset(d, subject="AX", include_descendants=True)
    assert {o["value"] for o in entries} == {"20", "P"}
    part = next(o for o in entries if o["field"] == "product")
    ref, = part["source_evidence"]
    assert q[ref["span"]["start"]:ref["span"]["end"]] == ref["quote"] == "P"


def test_local_evidence_error_goes_before_routine_review():
    from niceextract.joint_delivery import delivery_issues
    q = "AX used 300 K and 4 MPa."
    seen = []
    def ask(stage, prompt):
        if stage == "roster":
            return {"subjects": [], "experiments": []}
        if stage == "read":
            return {"readings": [reading("heat", "300", q, unit="K"), reading("p", "4", q, unit="K")]}
        seen.append(json.loads(prompt.splitlines()[-1])["issues"])
        return {"reviews": []}
    read_document(q, [rules()], ask, max_model_calls=3, max_analysis_calls=1, pass_calls=0,
                  inspect_delivery=delivery_issues)
    assert seen[0][0]["reading_id"] == "r2" and seen[0][0]["priority"] == 1



@pytest.mark.parametrize("after", ["but the pressure was not reported", "without a pressure reading"])
def test_missing_other_property_does_not_negate_the_reading(after):
    q = f"AX was tested at 300 K {after}."
    _, d = run(q, [reading("heat", "300", q, unit="K")])
    assert d["lineage"]["rows"][0]["grades"] == {"heat": "A"}


@pytest.mark.parametrize("split", [". ", ", whereas ", "; "])
def test_shared_membership_cannot_cross_trials(split):
    a = "AX and BX were tested in Run X" + split + "CX was tested in Run Y."
    b = "Run X used 300 K. Run Y used 350 K."
    exp = dict(id="x", label="Run X", members=["AX", "BX", "CX"], quotes=[a])
    _, d = run(a + "\n" + b, [reading("heat", v, b, unit="K", experiment="x", subject="", kind="shared")
                               for v in ["300", "350"]], experiments=[exp])
    assert [(r["sample"], r["heat"]) for r in d["rows"]] == [("AX", "300"), ("BX", "300"), (None, "350")]
    assert d["lineage"]["rows"][-1]["occasion_label"] is None


@pytest.mark.parametrize("q", ["AX300 was not tested at 300 K.", "For AX300, 300 K was not used."])
def test_negated_value_even_when_the_number_is_in_the_label(q):
    _, d = run(q, [reading("heat", "300", q, subject="AX300", unit="K")])
    assert not d["rows"]


def test_series_requires_a_finite_list_and_common_result():
    def rows(text):
        exp = dict(id="e1", label="Run X", members=["F-2h", "F-4h", "F-8h", "F-6h"], quotes=[text])
        return run(text, [reading("rate", "80", text, unit="%", partner="P", subject="",
                   kind="shared", experiment="e1", use="measured")], experiments=[exp])[1]
    text = r"In Run X P for the set (F-xh, $x = 2$ , 4, and 8) all reached 80\%."
    d = rows(text)
    assert [(r["sample"], r["product"], r["rate"]) for r in d["rows"]] == [
        ("F-2h", "P", "80"), ("F-4h", "P", "80"), ("F-8h", "P", "80")]
    assert all(p["grades"]["rate"] == "B" for p in d["lineage"]["rows"])
    assert not rows(text.replace("2$ , 4, and 8", "2–8$"))["rows"]
    assert not rows(text.replace("Run X", "Run Y"))["rows"]
    assert not rows(text.replace("all reached", "only some reached"))["rows"]


def test_literal_formula_presentation_can_connect_experiment_and_results():
    a = r"The test was carried out at 20 K for $Q\mathrm{-M}_{16}$."
    b = r"Results of $Q\text{-M}_{16}$ on AX and BX were measured."
    exp = dict(id="e", label="Q-M16", members=["AX", "BX"], quotes=[a, b])
    _, d = run(a + "\n" + b, [reading("heat", "20", a, unit="K", kind="shared", subject="",
               experiment="e")], experiments=[exp])
    assert [r["sample"] for r in d["rows"]] == ["AX", "BX"]
    assert {r["quote"] for r in d["lineage"]["rows"][0]["research_subjects"]["r1"]["evidence"]} == {a, b}
    for label in ["Q-M1", "Q-M16+", "Q-M16-B"]:
        _, d = run(a + "\n" + b, [reading("heat", "20", a, unit="K", kind="shared", subject="",
                   experiment="e")], experiments=[{**exp, "label": label}])
        assert [r["sample"] for r in d["rows"]] == [None]



def test_indirect_exclusion_and_explicit_subtrial():
    phrase = "The use of 300 K in Run X was ruled out."
    _, d = run(phrase, [reading("heat", "300", phrase, unit="K", subject="", kind="experiment")])
    assert d["rows"] == []
    q = "AX had no measurements, whereas another device was tested at 300 K."
    _, d = run(q, [reading("heat", "300", q, unit="K")])
    assert d["rows"] == []


def test_compound_names_require_both_component_list_and_printed_label():
    first = "Results of M and N in Trial J. Unrelated samples X/M and X/N were prepared."
    shared = "Trial J used 320 K."
    def names(q):
        exp = dict(id="j", label="Trial J", members=["X/M", "X/N"], quotes=[q])
        _, d = run(q + "\n" + shared, [reading("heat", "320", shared, subject="", experiment="j",
                     kind="shared", use="setting", unit="K")], experiments=[exp])
        return [r["sample"] for r in d["rows"]]
    assert names(first) == [None]
    assert names("Results of M, and N supported X in Trial J. X/N gave a low response.") == ["X/N"]
