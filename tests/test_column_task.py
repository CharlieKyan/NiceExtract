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
    assert describe_rows(task)["subject_label_field"] == "设备名称"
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
                     output_dir=tmp_path / "run", progress="quiet")
    expected = [{"name": "motor M4", "temperature": "60"}]
    assert result.dataset["rows"] == expected
    with (tmp_path / "run" / "dataset" / "main.csv").open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.DictReader(stream)) == expected
    again = assemble_from_files(source, tmp_path / "run")
    assert again["formal_projection"]["protocol"] == "formal-v1" and again["rows"] == expected
    assert "formal_projection" not in assemble_from_files(source, tmp_path / "run", row_policy="legacy")
