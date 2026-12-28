"""Quality command contracts with synthetic paper, task, and provider replies."""

import hashlib
import json

import pytest

from niceextract import BackendResponse, bridge, quality_cli
from niceextract.backends import OpenAICompatibleBackend
from niceextract.cli import main


@pytest.fixture
def command(tmp_path, monkeypatch):
    for name in ("NICEEXTRACT_MODEL", "NICEEXTRACT_BASE_URL", "NICEEXTRACT_API_KEY", "ATTESTEXTRACT_API_KEY",
                 "DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "QWEN_API_KEY", "DASHSCOPE_API_KEY", "VLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    source = tmp_path / "input.md"
    task = tmp_path / "task.json"
    output = tmp_path / "draft.json"
    source.write_bytes(b"Site A.\r\n")
    task.write_text('{"columns":["site"], "prompt_description":"Record site labels."}', encoding="utf-8")
    monkeypatch.setattr(OpenAICompatibleBackend, "generate", lambda *a: pytest.fail("Unexpected network request"))
    return ["quality", "--input", str(source), "--task", str(task), "--output", str(output)], output


def test_check_validates_task_offline_without_credentials_or_files(command, tmp_path, capsys):
    args, output = command
    assert main([*args, "--check", "--env-file", str(tmp_path / "missing.env")]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "checked", "first_read_calls": 1, "network_calls": 0}
    (tmp_path / "task.json").write_text('{"columns":["site"]}', encoding="utf-8")
    assert main([*args, "--check"]) == 1
    assert not output.exists()


def test_quality_requires_explicit_model_and_fresh_destination(command, monkeypatch, capsys):
    args, output = command
    monkeypatch.setenv("NICEEXTRACT_MODEL", "configured")
    assert main(args) == 1
    assert "--model-id" in capsys.readouterr().err
    output.write_bytes(b"keep")
    assert main([*args, "--model-id", "deepseek:deepseek-flash"]) == 1
    assert "already exists" in capsys.readouterr().err
    assert output.read_bytes() == b"keep"


@pytest.mark.parametrize("options", [["--check"], ["--model-id", "example"]])
def test_plaintext_endpoint_is_rejected_before_setup(command, options, capsys):
    args, output = command
    assert main([*args, "--base-url", "http://example.org/v1", *options]) == 1
    assert "HTTPS" in capsys.readouterr().err
    assert not output.exists()


def test_non_https_resolved_endpoint_never_receives_paper(command, monkeypatch, capsys):
    args, output = command
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://api.deepseek.com")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-secret")
    assert main([*args, "--model-id", "deepseek:deepseek-flash"]) == 1
    assert "HTTPS" in capsys.readouterr().err
    assert not output.exists()


def test_check_masks_early_validation_errors(command, monkeypatch, capsys):
    args, output = command
    monkeypatch.setenv("SYNTHETIC_CREDENTIAL", "synthetic-secret")

    def reject_task(path):
        raise ValueError("Task error: synthetic-secret")

    monkeypatch.setattr(quality_cli, "load_task", reject_task)
    assert main([*args, "--check", "--api-key-env", "SYNTHETIC_CREDENTIAL"]) == 1
    error = capsys.readouterr().err
    assert "Task error" in error and "synthetic-secret" not in error
    assert not output.exists()


def test_quality_runs_independent_review_and_preserves_original_coordinates(command, tmp_path, monkeypatch, capsys):
    args, output = command
    env_file = tmp_path / "test.env"
    monkeypatch.delenv("SYNTHETIC_CREDENTIAL", raising=False)
    env_file.write_text("SYNTHETIC_CREDENTIAL=synthetic-secret", encoding="utf-8")
    stages = []

    def generate(self, request):
        assert self._api_key == "synthetic-secret"
        stages.append(request.chunk_id)
        replies = {
            "chunk-0001": {"records": [{"record_type": "site", "values": {"entity": "A", "value": "A"},
                                        "quotes": {"entity": "Site A.", "value": "Site A."}}]},
            "repair": {"claims": [], "disputes": []},
            "independent": {"claims": []},
            "coverage-find-1": {"claims": []},
            "roles-criteria": {"criteria": [{"field": "k1", "expected": "name", "requirement": "Site label",
                                             "distinction": "", "preserve": ""}]},
            "roles-align-1": {"answers": [{"id": "q1", "actual": "Site label", "issue": "match", "form": "text",
                                           "use": "other", "evidence": ["s1"]}]},
        }
        return BackendResponse(text=json.dumps(replies[request.chunk_id]))

    monkeypatch.setattr(OpenAICompatibleBackend, "generate", generate)
    assert main([*args, "--model-id", "deepseek-flash", "--base-url", "https://api.deepseek.com",
                 "--api-key-env", "SYNTHETIC_CREDENTIAL", "--env-file", str(env_file), "--max-calls", "6"]) == 0
    assert "independent" in stages and "roles-criteria" in stages
    saved = output.read_text(encoding="utf-8")
    result = json.loads(saved)
    assert result["source_sha256"] == hashlib.sha256(b"Site A.\r\n").hexdigest()
    assert result["rows"][0]["value_span"] == {"start": 5, "end": 6, "quote": "A"}
    assert result["rows"][0]["review"] == "pending"
    console = capsys.readouterr()
    assert json.loads(console.out) == {"status": "needs_review", "rows": 1, "calls": 6, "review": "pending"}
    assert "synthetic-secret" not in saved + console.out + console.err


def test_budget_exhaustion_cleans_up_output_and_keeps_error_public(command, monkeypatch, capsys):
    args, output = command
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-secret")
    monkeypatch.setattr(OpenAICompatibleBackend, "generate", lambda *a: BackendResponse(text='{"records":[]}'))
    assert main([*args, "--model-id", "deepseek:deepseek-flash", "--max-calls", "1"]) == 1
    error = capsys.readouterr().err
    assert "review/call_limit" in error and "synthetic-secret" not in error
    assert not output.exists()


def test_partial_draft_is_saved_with_distinct_exit_code(command, monkeypatch, capsys):
    args, output = command
    monkeypatch.setenv("ATTESTEXTRACT_API_KEY", "synthetic-secret")
    draft = {"status": "partial", "calls": 4, "rows": [], "review": {"required": True}}
    monkeypatch.setattr(bridge, "extract_quality", lambda *a, **kw: draft)
    assert main([*args, "--model-id", "example", "--base-url", "https://example.org/v1"]) == 3
    assert json.loads(output.read_text(encoding="utf-8")) == draft
    assert json.loads(capsys.readouterr().out)["status"] == "partial"


def test_credential_in_draft_is_neither_published_nor_substituted_in_evidence(command, monkeypatch, capsys):
    args, output = command
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-secret")
    draft = {"status": "needs_review", "calls": 4, "rows": [{"evidence": [{"quote": "synthetic-secret"}]}]}
    monkeypatch.setattr(bridge, "extract_quality", lambda *a, **kw: draft)
    assert main([*args, "--model-id", "deepseek:deepseek-flash"]) == 1
    console = capsys.readouterr()
    assert "synthetic-secret" not in console.out + console.err
    assert "withheld" in console.err
    assert not output.exists()
