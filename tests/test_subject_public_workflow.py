import csv
from copy import deepcopy
import json

import pytest

from attestextract import extract, organize_dataset, save_dataset
from attestextract.backends import ReplayBackend
from attestextract.dataset_organization import unorganized_dataset
from attestextract.dataset_snapshot import checked_snapshot
from attestextract.models import ExecutionOptions
from attestextract.table_routes import build_table_input
from attestextract.task_input import resolve_task
from test_source_statement_protocol import FixtureBackend


TASK = {"prompt_description": "Collect the material used for each component.",
        "field_list": {"material": "Material of the component."},
        "field_types": {"material": {"kind": "text"}}}


@pytest.mark.parametrize("table", [False, True])
def test_published_subject_layout_preserves_schema_source_and_auditable_restore(tmp_path, table):
    source = "| Component | Material |\n|---|---|\n| Q | steel |" if table else "Component Q is made of steel."
    if table:
        cells = {e["quote"].strip(): {"ref": e["ref"], "quote": e["quote"]} for e in build_table_input(source)["entries"]}
        record = {"record_id": "m1", "scope": "individual", "scope_sources": [], "anchors": [cells["steel"]],
                  "fields": {"entity": {"value": "Q", "relation": "row", "sources": [cells["Q"]]},
                             "value": {"value": "steel", "relation": "anchor", "sources": [cells["steel"]]}}}
    else:
        record = {"values": {"entity": "Component Q", "value": "steel", "unit": None, "conditions": None},
                  "quotes": {"entity": source, "value": source, "unit": "", "conditions": ""}}
    record.update(record_type="material", statement_basis="reported", reported_use="unspecified",
                  source_property="material", value_role="description", property_scope="object")
    backend = FixtureBackend({"records": [record]})
    result = extract(source, TASK, backend=backend, dataset_options={})
    assert result.task.subject_layout == "concrete-v1" and "property_scope" in json.dumps(backend.requests[0].output_schema)
    obs, = checked_snapshot(source, result.model_dump(mode="json"), None)[0]["observations"]
    assert obs["property_scope"] == "object"
    current = result.dataset
    original = unorganized_dataset(current)
    frozen = deepcopy(original)
    assert organize_dataset(original, source) == current
    assert organize_dataset(current, source) == current
    assert original == frozen
    with pytest.raises(ValueError, match="source"):
        organize_dataset(original, source + "x")
    out = save_dataset(current, tmp_path / "organized")
    with (out / "main.csv").open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == ["material"]
        assert list(reader) == [{"material": "steel"}]
    with (out / "main.annotated.csv").open(encoding="utf-8-sig", newline="") as f:
        assert "material_依据" in csv.DictReader(f).fieldnames
    with pytest.raises(FileExistsError):
        save_dataset(current, out)


def test_pre_layout_source_v2_resume_keeps_explicit_protocol_and_same_request(tmp_path):
    old_task = resolve_task(TASK).model_copy(update={"statement_protocol": "source-v2"})
    opts = dict(backend_identity="fixed replay service", table_mode="text", progress="quiet",
                execution=ExecutionOptions(max_model_calls=1))
    source = "Component Q is made of steel."
    old = tmp_path / "old"
    original = extract(source, old_task, backend=ReplayBackend([{"records": []}]), output_dir=old, **opts)
    assert original.task.subject_layout is None
    resumed = extract(source, TASK, backend=ReplayBackend([]), output_dir=tmp_path / "resumed",
                      observation_protocol="source-v2", resume_from=old, **opts)
    assert resumed.task == original.task
    assert resumed.run.response_count == original.run.response_count == 1
    assert not (tmp_path / "resumed/diagnostics/requests").exists()
