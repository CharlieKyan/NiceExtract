"""CLI acceptance with a named, in-memory backend, including frozen and interrupted results."""

import json
from pathlib import Path

import pytest

from niceextract import BackendRegistry, BackendResponse
from niceextract.cli import main
from niceextract.errors import BackendError
from niceextract.joint_config import load_tables


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), "utf-8")


def read(path):
    return json.loads(path.read_text("utf-8"))


def project(tmp_path):
    text = "In Cycle 5, cell AX delivered 41 mAh and 70% of initial capacity."
    (tmp_path / "paper.md").write_text(text, "utf-8")
    dump(tmp_path / "a.json", {"columns": ["Cell", "Capacity"]})
    dump(tmp_path / "b.json", {"columns": ["Cell", "Retention", "Basis"]})
    root = tmp_path / "project.json"
    dump(root, {"joint": {"tables": [
        {"id": "capacity", "task": "a.json", "subject": "Cell", "instructions": "one cell per cycle", "units": ["Capacity"]},
        {"id": "retention", "task": "b.json", "subject": "Cell", "instructions": "one result per cycle",
         "partners": {"Retention": "Basis"}, "units": ["Retention"]}]},
        "options": {"model_id": "deepseek:deepseek-flash"}, "documents": [
            {"id": "01", "input": "paper.md", "max_model_calls": 3, "max_analysis_calls": 1, "pass_calls": 1}]})
    return root


class Reader:
    name = "synthetic"

    def __init__(self):
        self.requests = []
        self.fail = False

    def generate(self, request):
        self.requests.append(request)
        stage = request.chunk_id.split("-")[-1]
        q = "In Cycle 5, cell AX delivered 41 mAh and 70% of initial capacity."
        if self.fail and stage == "read":
            raise BackendError("unknown delivery")
        r = {"subject": "AX", "experiment": "x", "use": "measured", "fit": "supported", "quotes": [q]}
        reply = {
            "roster": {"subjects": [{"label": "AX", "quotes": [q]}], "experiments": [
                {"id": "x", "label": "Cycle 5", "members": ["AX"], "quotes": [q]}]},
            "read": {"readings": [{**r, "table": "capacity", "field": "Capacity", "value": "41", "unit": "mAh"},
                                  {**r, "table": "retention", "field": "Retention", "value": "70", "unit": "%",
                                   "partner": "initial capacity"}]},
            "review": {"reviews": [{"id": i, "status": "supported", "quotes": [q]} for i in ("r1", "r2")]},
            "reread": {"readings": [], "outcome": "not_reported"},
            "prepare": {"tables": [{"id": t, "instructions": "cell and cycle", "subject": "Cell",
                                    "partners": {}, "units": [], "required": [], "shared": [], "context": []}
                                   for t in ("capacity", "retention")]},
        }[stage]
        return BackendResponse(text=json.dumps(reply), usage={"prompt_tokens": 53}, finish_reason="stop")


@pytest.fixture
def tool(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-local-access-credential")
    reader, registry = Reader(), BackendRegistry()
    registry.register("openai-compatible", lambda **kw: reader)
    path = project(tmp_path)
    args = ["extract", "--project", str(path), "--passes", "2"]
    return path, reader, registry, args


def test_two_tables_share_one_read_replay_and_index(tool, capsys):
    path, reader, registry, args = tool
    assert main([*args, "--check"], registry=registry) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["network_calls"] == 0 and plan["model_post_limit"] == 5 and not reader.requests
    assert not (path.parent / "outputs").exists()
    assert main(args, registry=registry) == 0
    batch, = (path.parent / "outputs").iterdir()
    assert [r.chunk_id.split("-")[-1] for r in reader.requests].count("read") == 1
    assert "synthetic-local-access-credential" not in (batch / "project-run.json").read_text("utf-8")
    for table, key, value in (("capacity", "Capacity", "41"), ("retention", "Retention", "70")):
        folder = batch / "01" / "tables" / table
        d = read(folder / "dataset/dataset.json")
        assert d["rows"][0][key] == value
        assert d["lineage"]["rows"][0]["occasion_label"] == "Cycle 5"
        assert read(folder / "dataset/strict.json")["rows"][0][key] == value
        assert (folder / "legacy/dataset.json").exists()
        assert (folder / "dataset/pending.csv").exists()
        assert f"01/tables/{table}/dataset/main.csv" in (batch / "index.html").read_text("utf-8")
    n = len(reader.requests)
    assert main([*args, "--resume", str(batch)], registry=registry) == 0
    assert len(reader.requests) == n
    saved = read(batch / "project-run.json")
    saved["documents"][0]["status"] = "中断"
    dump(batch / "project-run.json", saved)
    assert main([*args, "--resume", str(batch)], registry=registry) == 0
    assert len(reader.requests) == n
    (batch / "01/calls/00001.json").unlink()
    assert main([*args, "--resume", str(batch)], registry=registry) == 1
    assert len(reader.requests) == n


def test_unknown_answer_and_wrong_mode_never_resent(tool):
    path, reader, registry, args = tool
    reader.fail = True
    assert main(args, registry=registry) == 1
    batch, = (path.parent / "outputs").iterdir()
    assert read(batch / "01/calls/00002.json")["status"] == "unknown"
    reader.fail = False
    assert main([*args, "--resume", str(batch)], registry=registry) == 1
    saved = read(batch / "project-run.json")
    saved["mode"] = "project"
    dump(batch / "project-run.json", saved)
    assert main([*args, "--resume", str(batch)], registry=registry) == 1
    assert len(reader.requests) == 2


def test_preparation_reads_definitions_only_and_preserves_declared_choices(tool):
    path, reader, registry, _ = tool
    (path.parent / "paper.md").unlink()
    raw = read(path)
    raw["joint"]["tables"][0].pop("subject")
    dump(path, raw)
    out = path.parent / "draft"
    assert main(["prepare-task", "--joint", "--task", str(path), "--output-dir", str(out)], registry=registry) == 0
    assert len(reader.requests) == 1
    assert "paper.md" not in str(reader.requests[0].messages)
    a, b = load_tables(out / "project.json")
    assert a["subject"] == "Cell" and a["units"] == ["Capacity"]
    assert b["partners"] == {"Retention": "Basis"}
    assert b["instructions"] == "one result per cycle"


@pytest.mark.parametrize("key,value", [("partners", {"Capacity": "Absent"}), ("shared", ["Cell"]),
                         ("id", "../unsafe"), ("context", ["bad"]), ("subject", "Missing")])
def test_invalid_fields_before_generation(tool, key, value):
    path, reader, registry, args = tool
    raw = read(path)
    raw["joint"]["tables"][0][key] = value
    dump(path, raw)
    assert main(args, registry=registry) == 1
    assert not reader.requests


def test_nonexistent_original_or_changed_config_cannot_resume(tool):
    path, reader, registry, args = tool
    assert main(args, registry=registry) == 0
    root, = (path.parent / "outputs").iterdir()
    raw = read(path)
    raw["joint"]["tables"][0]["instructions"] = "new scope"
    dump(path, raw)
    n = len(reader.requests)
    assert main([*args, "--resume", str(root)], registry=registry) == 1
    assert len(reader.requests) == n


def test_lost_ledger_after_process_crash_never_starts_fresh(tool):
    path, reader, registry, args = tool
    assert main(args, registry=registry) == 0
    root, = (path.parent / "outputs").iterdir()
    saved = read(root / "project-run.json")
    doc, = saved["documents"]
    doc["status"] = "执行中"
    doc.pop("calls")
    dump(root / "project-run.json", saved)
    n = len(reader.requests)
    (root / "01/calls").rename(root / "01/missing")
    assert main([*args, "--resume", str(root)], registry=registry) == 1
    assert len(reader.requests) == n and not (root / "01/calls").exists()
