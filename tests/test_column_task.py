import csv
import json

import pytest

from attestextract import assemble_from_files, describe_rows, extract
from attestextract.backends import ReplayBackend
from attestextract.cli import main
from attestextract.errors import ConfigurationError, TaskValidationError
from attestextract.task_input import resolve_task, task_from_json
from test_explanation_filing import MEASUREMENT, filing, reading


def test_preview_works_without_a_model_and_does_not_change_columns():
    task = {"columns": ["设备名称", "温度", "压力"]}
    options = describe_rows(task)
    assert options["subject_label_field"] == "设备名称" and options["row_policy"] == "research"
    assert task == {"columns": ["设备名称", "温度", "压力"]}
    with pytest.raises(ConfigurationError, match="Add a subject column"):
        describe_rows({"columns": ["温度", "压力"], "row_definition": "每台设备一行"})
    with pytest.raises(ConfigurationError, match="Add a subject column for 设备"):
        describe_rows({"columns": ["测试编号", "温度"], "row_definition": "每台设备一行"})
    assert describe_rows({"columns": ["device_id", "temperature"],
                          "row_definition": "One row per device."})["subject_label_field"] == "device_id"
    with pytest.raises(ConfigurationError, match="device_name, component_name"):
        describe_rows({"columns": ["device_name", "component_name", "temperature"]})
    assert describe_rows({"columns": ["machine", "temperature"],
                          "row_definition": "One row per machine."})["subject_label_field"] == "machine"
    with pytest.raises(TaskValidationError, match="distinct"):
        describe_rows({"columns": ["name", "value", "value"]})


def test_role_and_row_definition_survive_task_archive():
    rule = {"subject": {"kind": "text", "role": "subject"}, "test": {"kind": "text", "role": "context"}}
    compiled = resolve_task({"columns": {"subject": "Subject", "test": "Run", "value": "Value"},
                             "row_definition": "One row per test of a named object.", "field_types": rule})
    restored = task_from_json(compiled.model_dump_json())
    assert compiled == restored
    options = describe_rows(restored)
    assert options["context_fields"] == ["test"] and options["subject_label_field"] == "subject"
    with pytest.raises(ConfigurationError, match="consistent subject"):
        describe_rows(restored, dataset_options={"subject_label_field": "test"})


def test_invalid_rows_in_a_batch_never_start_pdf_conversion(tmp_path, monkeypatch, capsys):
    from attestextract import input_paths

    papers = tmp_path / "papers"
    papers.mkdir()
    for name in ("first", "second"):
        (papers / (name + ".pdf")).write_bytes(b"placeholder")
    calls = []
    monkeypatch.setattr(input_paths, "load_source", lambda *a, **kw: calls.append(a))
    task = {"columns": ["temperature", "pressure"], "row_definition": "One row per device."}
    jobs = extract(input_path=papers, task=task, output_dir=tmp_path / "python")
    assert all(j.status == "failed" and "subject column" in j.error for j in jobs)
    task_path = tmp_path / "task.json"
    task_path.write_text(json.dumps(task), encoding="utf-8")
    assert main(["extract", "--check", "--input", str(papers), "--task", str(task_path),
                 "--output-dir", str(tmp_path / "cli")]) != 0
    assert "subject column" in capsys.readouterr().err and calls == []


def test_formal_result_rebuilds_from_frozen_cli_and_python_contract(tmp_path, capsys):
    task = {"columns": {"name": "Name of the motor", "temperature": "Temperature of its bearing"},
            "row_definition": "Named motors"}
    path = tmp_path / "task.json"
    path.write_text(json.dumps(task), encoding="utf-8")
    source = tmp_path / "paper.txt"
    source.write_text(MEASUREMENT, encoding="utf-8")
    assert main(["extract", "--check", "--input", str(source), "--task", str(path), "--base-url",
                 "https://synthetic.invalid/v1", "--model", "synthetic", "--structured-output", "off",
                 "--output-dir", str(tmp_path / "preview")]) == 0
    assert json.loads(capsys.readouterr().out)["dataset"]["row_contract"]["subject_label_field"] == "name"
    result = extract(MEASUREMENT, task, backend=ReplayBackend([{"records": [reading(relation=filing())]}]),
                     backend_identity="synthetic-formal-replay", observation_protocol="source-v2",
                     output_dir=tmp_path / "run", progress="quiet", dataset_options={"row_policy": "formal"})
    expected = [{"name": "motor M4", "temperature": "60"}]
    assert result.dataset["rows"] == expected
    with (tmp_path / "run" / "dataset" / "main.csv").open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.DictReader(stream)) == expected
    again = assemble_from_files(source, tmp_path / "run")
    assert again["formal_projection"]["protocol"] == "formal-v1" and again["rows"] == expected
    assert "formal_projection" not in assemble_from_files(source, tmp_path / "run", row_policy="legacy")


def test_research_export_keeps_numbers_separate_from_owner_units_and_citations(tmp_path):
    task = {"columns": {"name": "Name of motor", "temperature": "Temperature of its bearing",
                        "读数说明": "Operator's own note"}, "row_definition": "Named motors"}
    folder = tmp_path / "research"
    data = extract(MEASUREMENT, task, backend=ReplayBackend([{"records": [reading(relation=filing())]}]),
                   backend_identity="synthetic-reading", observation_protocol="source-v2",
                   output_dir=folder, progress="quiet").dataset
    source = tmp_path / "motor.txt"
    source.write_text(MEASUREMENT, encoding="utf-8")
    replay = assemble_from_files(source, folder)
    assert replay["rows"] == data["rows"] and replay["formal_projection"]["row_policy"] == "research"
    assert json.loads((folder / "diagnostics" / "row-contract.json").read_text("utf-8"))["protocol"] == "research-v1"
    with (folder / "dataset" / "main.csv").open(encoding="utf-8-sig", newline="") as stream:
        row, = csv.DictReader(stream)
    assert (row["name"], row["temperature"], row["读数说明"]) == ("motor M4", "60", "")
    assert "Bearing B7" in row["读数说明_"] and "°C" in row["读数说明_"]
    assert "temperature [" in row["出处位置"]
    annotation = json.loads((folder / "dataset" / "annotation.json").read_text("utf-8"))
    item, = annotation["records"][0]["fields"]["temperature"]
    assert item["direct_entity"] == "Bearing B7" and item["unit"] == "°C"
    assert any(MEASUREMENT[r["start"]:r["end"]] == r["quote"] for r in item["evidence"])


def test_attribute_only_schema_files_reading_under_reported_owner(tmp_path):
    task = {"columns": ["temperature"]}
    path = tmp_path / "run"
    record = reading()
    data = extract(MEASUREMENT, task, backend=ReplayBackend([{"records": [record]}]),
                   observation_protocol="source-v2", backend_identity="synthetic-owner",
                   output_dir=path, progress="quiet").dataset
    subject = data["generated_subject_field"]
    assert data["schema"] == ["temperature", subject]
    assert data["rows"] == [{"temperature": "60", subject: "Bearing B7"}]
    source = tmp_path / "source.txt"
    source.write_text(MEASUREMENT, encoding="utf-8")
    assert assemble_from_files(source, path)["rows"] == data["rows"]
