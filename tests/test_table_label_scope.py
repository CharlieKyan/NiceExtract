from niceextract.dataset_field_fit import check_dependent_table_labels


def label_for(definition, *, reading=None):
    fields = {"name": "Device", "component": definition, "voltage": "Measured voltage"}
    types = {"component": {"kind": "text"}, "voltage": {"kind": "numeric"}}
    label = {"field": "component", "value": "Door", "eligible": True, "fit": {"status": "supported"},
             "target_match": "unknown", "fit_blockers": [],
             "table_context": {"table_start": 10, "record_group": "A", "owner": {"ref": "table-1-r2-c0"},
                               "value": {"ref": "table-1-r2-c1"}}}
    observations = [label]
    if reading:
        observations.append({"field": "voltage", "value": "20", "fit": {"status": "supported"},
                             "field_type_status": "compatible", "table_context": reading})
    check_dependent_table_labels(observations, fields, types, ["name"])
    return label


def test_only_a_label_defined_in_terms_of_a_reading_needs_its_measurement():
    assert label_for("Component name")["eligible"]
    assert label_for("零件名称")["eligible"]
    assert label_for("该表列出研究针对的所有零件，无需报告任何读数。")["eligible"]
    assert label_for("Name, even if it is not the target of this measurement.")["eligible"]
    for definition in ("Object of this measurement", "该项读数直接针对的零件"):
        item = label_for(definition)
        assert not item["eligible"] and item["fit"]["reason"] == "measurement_for_label_unresolved"
        assert item["value"] == "Door" and item["fit"]["prior_decision"]["status"] == "supported"


def test_an_unrelated_block_does_not_validate_a_label_but_a_cited_axis_can():
    definition = "Target of each measurement"
    reading = {"table_start": 10, "record_group": "B", "owner": {"ref": "table-1-r2-c0"},
               "value": {"ref": "table-1-r3-c2"}}
    assert not label_for(definition, reading=reading)["eligible"]
    assert not label_for(definition, reading={**reading, "record_group": "A", "table_start": 200})["eligible"]
    assert label_for(definition, reading={**reading, "record_group": "A"})["eligible"]
    assert not label_for(definition, reading={**reading, "record_group": "A",
                                              "owner": {"ref": "table-1-r2-c4"}})["eligible"]
    assert label_for(definition, reading={**reading, "headers": [{"ref": "table-1-r2-c1"}]})["eligible"]
    assert not label_for(definition, reading={**reading, "record_group": "A", "gap": True})["eligible"]
    assert not label_for("Object of this measurement of tensile strength",
                         reading={**reading, "record_group": "A"})["eligible"]
