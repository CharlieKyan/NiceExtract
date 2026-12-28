import pytest

from niceextract import extract
from niceextract.backends import ReplayBackend
from niceextract.dataset_io import dataset_annotation


ENGLISH = "Operating voltage. Use threshold voltage only if the source explicitly states it represents operating voltage."
CHINESE = "器件的工作电压。开路电压、阈值电压有各自的直接对象或用途。只有作者另行说明它也代表工作电压时，才将其作为工作电压。"


def run_case(text, definition, property_name, owner, *, field="voltage", unit="V"):
    first = text.split("。")[0].split(".")[0]
    record = {"record_type": field, "name_handling": "as_reported", "source_property": property_name,
              "statement_basis": "reported", "reported_use": "measured", "value_role": "quantity",
              "values": {"entity": owner, "value": "8", "unit": unit, "conditions": None},
              "quotes": {"entity": first, "value": first, "unit": first, "conditions": ""}, "row_relation": None}
    return extract(text, prompt_description="Collect the requested readings.",
                   field_list={"name": "Specimen name", field: definition}, table_subject="Named specimens",
                   dataset_options={"row_policy": "research", "subject_label_field": "name"},
                   observation_protocol="source-v2", backend=ReplayBackend([{"records": [record]}]), progress="quiet").dataset


@pytest.mark.parametrize("extra", ["", " This value does not represent operating voltage.",
    " This value may represent operating voltage.", " For B, this value also represents operating voltage.",
    "\n\nThis value also represents operating voltage.",
    " This value also represents operating voltage, except for Chip A."])
def test_conditional_alternative_does_not_inherit_another_property(extra):
    data = run_case("Chip A threshold voltage was 8 V." + extra, ENGLISH, "threshold voltage", "Chip A")
    assert not any(row["voltage"] for row in data["rows"])
    assert data["observations"][0]["fit"]["reason"] == "property_equivalence_unverified"


@pytest.mark.parametrize("text,definition,prop,owner", [
    ("Chip A threshold voltage was 8 V. This value also represents operating voltage.",
     ENGLISH, "threshold voltage", "Chip A"),
    ("器件A阈值电压为8 V。该值也代表工作电压。", CHINESE, "阈值电压", "器件A"),
])
def test_explicit_equivalence_is_delivered_with_original_support(text, definition, prop, owner):
    data = run_case(text, definition, prop, owner)
    rows = [r for r in dataset_annotation(data)["records"] if "voltage" in r["fields"]]
    assert len(rows) == 1 and rows[0]["fields"]["voltage"][0]["value"] == "8"
    refs = rows[0]["fields"]["voltage"][0]["evidence"]
    assert any("represents" in ref["quote"] or "代表" in ref["quote"] for ref in refs)
    assert all(text[r["start"]:r["end"]] == r["quote"] for r in refs)


def test_unrestricted_field_preserves_the_reported_property():
    data = run_case("Chip A threshold voltage was 8 V.", "Voltage", "threshold voltage", "Chip A")
    assert any(row["voltage"] == "8" for row in data["rows"])


@pytest.mark.parametrize("text,definition,prop,owner", [
    ("The threshold voltage of Chip A was 8 V.", ENGLISH, "operating voltage", "Chip A"),
    ("For Chip A, the threshold voltage measured at startup was 8 V.", ENGLISH, "operating voltage", "Chip A"),
    ("The threshold voltage which we measured for Chip A was 8 V.", ENGLISH, "operating voltage", "Chip A"),
    ("器件A的阈值电压在室温下为8 V。", CHINESE, "工作电压", "器件A"),
])
def test_printed_property_overrules_a_relabelled_proposal(text, definition, prop, owner):
    data = run_case(text, definition, prop, owner)
    assert not data["rows"]
    assert data["observations"][0]["fit"]["reason"] == "property_equivalence_unverified"


@pytest.mark.parametrize("extra,accepted", [
    ("", False), (" This value also represents working stress.", True),
    (" This value also represents working stress, except for Panel M.", False),
])
def test_inverted_instruction_with_other_property_names(extra, accepted):
    definition = ("Only when the paper says the yield stress represents working stress "
                  "should the yield stress be included.")
    data = run_case("Panel M yield stress was 8 MPa." + extra, definition, "yield stress",
                    "Panel M", field="stress", unit="MPa")
    assert any(row["stress"] == "8" for row in data["rows"]) == accepted


@pytest.mark.parametrize("text,definition,owner,prop,proof", [
    ("Chip A threshold voltage was 8 V.",
     "Operating voltage. Do not report threshold voltage unless the authors state it is equivalent to operating voltage.",
     "Chip A", "threshold voltage", " This value is equivalent to operating voltage."),
    ("器件A阈值电压为8 V。", "工作电压。仅当文献注明阈值电压等同于工作电压时才收录阈值电压。",
     "器件A", "阈值电压", "该值等同于工作电压。"),
])
def test_equivalent_field_instructions_require_the_same_source_support(text, definition, owner, prop, proof):
    assert not run_case(text, definition, prop, owner)["rows"]
    assert run_case(text + proof, definition, prop, owner)["rows"] == [{"name": owner, "voltage": "8"}]
