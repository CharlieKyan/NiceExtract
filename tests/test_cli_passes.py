import json

import pytest

from attestextract.cli import main
from attestextract.models import BackendResponse
from attestextract.registry import BackendRegistry
from test_cli_output_dir import RESPONSE, setup_cli


def test_pass_preview_includes_first_round_and_separate_budgets(tmp_path, capsys):
    argv, registry, calls = setup_cli(tmp_path)
    assert main([*argv, "--check", "--passes", "3", "--pass-calls", "2",
                 "--max-model-calls", "5"], registry=registry) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["passes"]["max_additional_calls"] == 4
    assert plan["passes"]["combined_generation_limit"] == 9
    assert calls == []


@pytest.mark.parametrize(("extra", "expected"), [
    ([], 1), (["--passes", "1"], 1), (["--passes", "3"], 2), (["--passes", "2", "--pass-calls", "0"], 1)])
def test_ordinary_command_runs_once_then_only_rereads_as_needed(tmp_path, extra, expected):
    argv, _, _ = setup_cli(tmp_path)
    (tmp_path / "task.json").write_text('{"columns":["mass"]}', encoding="utf-8")
    calls = []

    class Backend:
        name = "synthetic"
        mode = "replay"
        output_protocol = "flat-v1"

        def generate(self, request):
            calls.append(request)
            record = {**RESPONSE["records"][0], "statement_basis": "reported", "reported_use": "measured",
                      "source_property": "mass", "name_handling": "as_reported", "row_relation": None}
            body = {"records": [record]} if len(calls) == 1 else {"findings": []}
            return BackendResponse(text=json.dumps(body), model=self.name)

    registry = BackendRegistry()
    registry.register("synthetic", lambda **kwargs: Backend())
    run = tmp_path / "run"
    assert main([*argv, *extra, "--observation-protocol", "source-v2",
                 "--output-dir", str(run)], registry=registry) == 0
    assert len(calls) == expected
    if extra and extra[1] != "1":
        table = run / "passes/final/dataset/main.csv"
        assert "17" in table.read_text(encoding="utf-8-sig")
        status = json.loads((run / "passes/passes.json").read_bytes())
        assert status["stop_reason"] == ("no_new_findings" if expected == 2 else "zero_budget")
    else:
        assert not (run / "passes").exists()


def test_pass_config_error_stops_before_any_model_call(tmp_path):
    argv, registry, calls = setup_cli(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text('{"row_policy":"typo"}', encoding="utf-8")
    assert main([*argv, "--final-dataset-config", str(bad)], registry=registry) == 1
    assert calls == []


@pytest.mark.parametrize("extra", [["--passes", "0"], ["--pass-calls", "-2"]])
def test_invalid_pass_counts_are_rejected(tmp_path, extra):
    argv, registry, calls = setup_cli(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main([*argv, *extra], registry=registry)
    assert exc.value.code == 2 and not calls
