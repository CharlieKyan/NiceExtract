import json
from pathlib import Path

import pytest

from attestextract.errors import ConfigurationError
from attestextract.extract_project import run_project


def write_project(tmp):
    (tmp / "source 1.md").write_text("First material", encoding="utf-8")
    (tmp / "source 2.md").write_text("Second material", encoding="utf-8")
    (tmp / "row.txt").write_text("  One row per material.  \n", encoding="utf-8")
    for name in ("task.json", "raw.json", "final.json"):
        (tmp / name).write_text("{}", encoding="utf-8")
    project = {
        "task": "task.json", "dataset_config": "raw.json", "final_dataset_config": "final.json",
        "table_subject_file": "row.txt", "output_root": "out",
        "options": {"max_model_calls": 5, "max_analysis_calls": 3,
                    "pass_mode": "statements", "pass_read_timeout": 180},
        "documents": [{"id": "second", "input": "source 2.md", "max_model_calls": 6, "pass_calls": 1},
                      {"id": "first", "input": "source 1.md", "pass_calls": 0}],
    }
    path = tmp / "project.json"
    path.write_text(json.dumps(project))
    return path


def single(argv):
    opts = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
    if "--check" in argv:
        print(json.dumps({"chunk_count": 2, "execution": {"max_model_calls": int(opts["max-model-calls"])},
                          "analysis": {"max_analysis_calls": 3}, "max_attempts": 2,
                          "passes": {"max_additional_calls": int(opts.get("pass-calls", 0))}}))
    return 0


def test_sequential_jobs_validate_all_then_run_in_declared_order(tmp_path, monkeypatch):
    path = write_project(tmp_path)
    monkeypatch.chdir(tmp_path.parent)
    observed = []

    def spy(argv):
        observed.append(argv)
        return single(argv)

    assert run_project(path, passes=2, check=False, run_command=spy) == 0
    assert ["--check" in a for a in observed] == [True, True, False, False]
    for argv, source, tag in zip(observed[2:], ("source 2.md", "source 1.md"), ("second", "first")):
        assert argv[argv.index("--input")+1] == str(tmp_path / source)
        assert argv[argv.index("--table-subject")+1] == "One row per material."
        assert argv[argv.index("--final-dataset-config")+1] == str(tmp_path / "final.json")
        assert "--max-concurrency=2" in argv
        assert "--pass-read-timeout=180" in argv
        assert Path(argv[argv.index("--output-dir")+1]).parts[-2:] == (tag, "run")
    assert "--max-model-calls=6" in observed[2]
    assert "--max-model-calls=5" in observed[3]
    assert "--pass-calls=0" in observed[3]
    manifest, = (tmp_path / "out").glob("*/project-run.json")
    data = json.loads(manifest.read_text())
    assert data["model_post_limit"] == 35
    assert [r["exit_code"] for r in data["documents"]] == [0, 0]


def test_check_writes_nothing_and_one_pass_has_no_reread_budget(tmp_path, capsys):
    path = write_project(tmp_path)
    assert run_project(path, passes=1, check=True, run_command=single) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["network_calls"] == 0
    assert plan["model_post_limit"] == 34
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("change", [{"id": "../escape"}, {"id": "SECOND"}, {"id": "CON"},
                                   {"input": "missing.txt"}, {"pass_calls": True}])
def test_bad_later_entry_dispatches_nothing(tmp_path, change):
    path = write_project(tmp_path)
    data = json.loads(path.read_text())
    data["documents"][1].update(change)
    path.write_text(json.dumps(data))
    with pytest.raises(ConfigurationError):
        run_project(path, passes=2, check=False, run_command=lambda _: pytest.fail("unvalidated dispatch"))
    assert not (tmp_path / "out").exists()


def test_failed_second_preflight_never_enters_live_mode(tmp_path):
    path = write_project(tmp_path)
    def reject_second(argv):
        assert "--check" in argv
        if argv[argv.index("--input")+1].endswith("source 1.md"):
            return 1
        return single(argv)
    assert run_project(path, passes=2, check=False, run_command=reject_second) == 1
    assert not (tmp_path / "out").exists()


def test_omitted_pass_calls_uses_single_cli_planned_cumulative_limit(tmp_path, capsys):
    path = write_project(tmp_path)
    data = json.loads(path.read_text())
    del data["documents"][0]["pass_calls"]
    path.write_text(json.dumps(data))

    def automatic(argv):
        explicit = [a for a in argv if a.startswith("--pass-calls=")]
        if argv[argv.index("--input")+1].endswith("source 1.md"):
            assert explicit == ["--pass-calls=0"]
            return single(argv)
        assert not explicit
        print(json.dumps({"chunk_count": 2, "execution": {"max_model_calls": 6},
                          "analysis": {"max_analysis_calls": 3}, "max_attempts": 2,
                          "passes": {"max_additional_calls": 8, "calls_per_pass": 4}}))
        return 0

    assert run_project(path, passes=3, check=True, run_command=automatic) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["documents"][0]["generation_limits"]["additional_passes"] == 8
    assert plan["model_post_limit"] == 42


@pytest.mark.parametrize(("cap", "expected"), [(6, 6), (None, 4)])
def test_project_counts_required_field_preparation(tmp_path, capsys, monkeypatch, cap, expected):
    from attestextract.cli import main
    import httpx

    def reject_network(*args, **kwargs):
        pytest.fail("Local project preflight must not send HTTP requests.")

    monkeypatch.setattr(httpx.Client, "send", reject_network)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-project-check")
    (tmp_path / "source.md").write_text("Material A has mass 17 g.", encoding="utf-8")
    (tmp_path / "task.json").write_text(json.dumps({
        "prompt_description": "Extract the reported mass of each material.",
        "field_list": {"mass": "Reported sample mass"},
        "examples": [{"text": "B has mass 2 g.", "extractions": [
            {"field": "mass", "entity": "B", "value": "2", "unit": "g", "quote": "B has mass 2 g."}]}],
    }), encoding="utf-8")
    model_options = ({"model_id": "deepseek:deepseek-flash"} if cap is None
                     else {"model": "custom-check", "base_url": "https://example.invalid/v1"})
    project = {"task": "task.json", "options": {**model_options, "max_attempts": 1},
               "documents": [{"id": "material", "input": "source.md"}]}
    if cap is not None:
        project["documents"][0]["max_model_calls"] = cap
    config = tmp_path / "project.json"
    config.write_text(json.dumps(project), encoding="utf-8")
    assert main(["extract", "--project", str(config), "--check"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["network_calls"] == 0
    assert plan["documents"][0]["generation_limits"]["extraction"] == expected
    assert plan["model_post_limit"] == expected
