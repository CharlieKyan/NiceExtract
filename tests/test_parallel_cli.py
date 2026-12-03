"""The public extract command preserves per-pair outputs and limits requests."""

import json
import threading
from collections import Counter

import httpx
import pytest

from niceextract import cli
from niceextract.backends import OpenAICompatibleBackend, ReplayBackend
from niceextract.registry import BackendRegistry


def arguments(tmp_path):
    args = ["extract", "--base-url", "https://synthetic.invalid/v1", "--model", "synthetic",
            "--structured-output", "off", "--max-concurrency", "2", "--progress", "quiet",
            "--output-dir", str(tmp_path / "run")]
    for name in ("first", "second"):
        path = tmp_path / f"{name}.txt"
        path.write_text(f"Paper {name} uses 8 units.", encoding="utf-8")
        args.extend(["--input", str(path)])
    for name in ("mass", "volume"):
        path = tmp_path / f"{name}.json"
        task = {"name": name, "record_types": {name: {"fields": {"value": {"type": "integer"}}}}}
        path.write_text(json.dumps(task), encoding="utf-8")
        args.extend(["--task", str(path)])
    return args


def test_multi_check_returns_all_pairs_in_order_without_model_calls(tmp_path, monkeypatch, capsys):
    args = arguments(tmp_path)
    monkeypatch.setattr(httpx.Client, "send", lambda *_a, **_k: pytest.fail("unexpected network call"))
    assert cli.main(args + ["--check"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["max_concurrency"] == 2 and preview["network_calls"] == 0
    assert [(row["input"], row["task"]) for row in preview["jobs"]] == [
        (str(tmp_path / f"{doc}.txt"), str(tmp_path / f"{task}.json"))
        for doc in ("first", "second") for task in ("mass", "volume")]
    assert all(row["plan"]["chunk_count"] == 1 for row in preview["jobs"])
    assert not list((tmp_path / "run").rglob("result.json"))


def test_multiple_papers_and_tasks_overlapping_requests_keep_independent_results(tmp_path, monkeypatch):
    args = arguments(tmp_path)
    monkeypatch.setenv("NICEEXTRACT_API_KEY", "synthetic-key")
    first_wave = threading.Barrier(2)
    calls = []
    lock = threading.Lock()

    def handle(request):
        body = json.loads(request.content)["messages"]
        prompt = " ".join(message["content"] for message in body)
        doc = next(name for name in ("first", "second") if f"Paper {name} uses" in prompt)
        table = next(name for name in ("mass", "volume") if name in prompt)
        with lock:
            calls.append((doc, table))
            wait_for_peer = len(calls) <= 2
        if wait_for_peer:
            first_wave.wait(timeout=10)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"records":[]}'}, "finish_reason": "stop"}]})

    monkeypatch.setattr("niceextract.backends.OpenAICompatibleBackend",
                        lambda **kwargs: OpenAICompatibleBackend(**kwargs, transport=httpx.MockTransport(handle)))
    assert cli.main(args) == 0
    root = tmp_path / "run"
    assert Counter(calls) == Counter((doc, table) for doc in ("first", "second") for table in ("mass", "volume"))
    assert len(list(root.glob("*/*/result.json"))) == 4
    assert all((p.parent / "report.md").is_file() for p in root.glob("*/*/result.json"))


def test_bad_target_does_not_abort_other_job_plans(tmp_path, capsys):
    args = arguments(tmp_path)
    (tmp_path / "mass.json").write_text("{}", encoding="utf-8")
    assert cli.main(args + ["--check"]) == 1
    streams = capsys.readouterr()
    assert [row["exit_code"] for row in json.loads(streams.out)["jobs"]] == [1, 0, 1, 0]
    assert "mass.json" in streams.err and "first.txt" in streams.err and "second.txt" in streams.err


def test_batch_check_masks_credentials_in_reported_paths(tmp_path, capsys, monkeypatch):
    credential = "synthetic-batch-secret"
    root = tmp_path / credential
    root.mkdir()
    args = arguments(root)
    monkeypatch.setenv("NICEEXTRACT_API_KEY", credential)
    assert cli.main(args + ["--check"]) == 0
    streams = capsys.readouterr()
    saved = (root / "run" / "batch-inputs.json").read_text(encoding="utf-8")
    assert all(credential not in text for text in (streams.out, streams.err, saved))
    assert len(json.loads(saved)["jobs"]) == 4


def test_bad_tasks_in_batch_mask_selected_profile_credentials(tmp_path, capsys, monkeypatch):
    credential = "synthetic-profile-batch-key"
    monkeypatch.setenv("PROFILE_BATCH_TEST_KEY", credential)
    root = tmp_path / credential
    root.mkdir()
    args = arguments(root)
    # A profile supplies the connection instead of the explicit connection flags.
    start = args.index("--base-url")
    del args[start:start + 4]
    for name in ("mass.json", "volume.json"):
        (root / name).write_text("{}", encoding="utf-8")
    config = root / "profile.toml"
    config.write_text('[profiles.synthetic]\nbase_url="https://synthetic.invalid/v1"\n'
                      'model="synthetic"\napi_key_env="PROFILE_BATCH_TEST_KEY"\n', encoding="utf-8")
    assert cli.main([*args, "--check", "--config", str(config), "--profile", "synthetic"]) == 1
    streams = capsys.readouterr()
    saved = (root / "run" / "batch-inputs.json").read_text(encoding="utf-8")
    assert all(credential not in text for text in (streams.out, streams.err, saved))
    assert all(job["exit_code"] == 1 for job in json.loads(saved)["jobs"])


def test_impossible_shared_output_is_rejected_before_running(tmp_path, capsys):
    args = arguments(tmp_path)
    assert cli.main(args + ["--output", str(tmp_path / "same.json"), "--check"]) == 1
    assert "separate run directories" in capsys.readouterr().err
    assert not (tmp_path / "run").exists()


def two_chunks(tmp_path):
    source, task = tmp_path / "sample.txt", tmp_path / "task.json"
    source.write_text("Sample Alpha has 8 g.\n\nSample Beta has 9 g.", encoding="utf-8")
    task.write_text(json.dumps({"name": "mass", "record_types": {"mass": {
        "fields": {"value": {"type": "integer"}}}}}), encoding="utf-8")
    return ["extract", "--input", str(source), "--task", str(task),
            "--base-url", "https://synthetic.invalid/v1", "--model", "synthetic",
            "--context", "none", "--chunking", "fixed", "--max-chunk-chars", "23", "--progress", "quiet"]


@pytest.mark.parametrize("policy", [[], ["--structured-output", "off"]], ids=["automatic", "fixed"])
def test_partial_timeout_recovery_never_resends_an_unknown_request(tmp_path, monkeypatch, capsys, policy):
    args = two_chunks(tmp_path) + policy
    credential = "synthetic-checkpoint-key"
    initial, resumed = tmp_path / credential, tmp_path / "resumed"
    monkeypatch.setenv("NICEEXTRACT_API_KEY", credential)
    monkeypatch.setenv("NICEEXTRACT_MODEL_CACHE_DIR", str(tmp_path / "synthetic-cache"))
    calls = []

    def handler(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        if "Sample Beta has" in prompt:
            calls.append("beta")
            raise httpx.ReadTimeout("synthetic timeout after sending", request=request)
        assert "Sample Alpha has" in prompt
        calls.append("alpha")
        content = {"records": [{"record_type": "mass", "values": {"value": 8}, "quotes": {"value": "8"}}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}]})

    monkeypatch.setattr("niceextract.backends.OpenAICompatibleBackend",
                        lambda **kw: OpenAICompatibleBackend(**kw, transport=httpx.MockTransport(handler)))
    assert cli.main(args + ["--max-concurrency", "2", "--output-dir", str(initial)]) == 4
    error_output = capsys.readouterr().err
    assert "Checkpoint:" in error_output and credential not in error_output
    first = json.loads((initial / "result.json").read_bytes())
    assert first["candidates"][0]["fields"]["value"]["value"] == 8
    assert first["chunk_failures"][0]["chunk_id"] == "chunk-0002"
    assert sorted(calls) == ["alpha", "beta"]
    assert cli.main(args + ["--resume", str(initial), "--output-dir", str(resumed)]) == 4
    second = json.loads((resumed / "result.json").read_bytes())
    assert second["candidates"] == first["candidates"]
    assert second["chunk_failures"][0]["chunk_id"] == "chunk-0002"
    assert sorted(calls) == ["alpha", "beta"]


def test_cli_registry_replay_keeps_recorded_position_order(tmp_path):
    active = set()
    overlapped = threading.Event()
    lock = threading.Lock()

    class Recorded(ReplayBackend):
        def generate(self, request):
            with lock:
                active.add(request.chunk_id)
                if len(active) == 2:
                    overlapped.set()
            if request.chunk_id == "chunk-0001":
                overlapped.wait(0.2)
            response = super().generate(request)
            with lock:
                active.remove(request.chunk_id)
            return response

    registry = BackendRegistry()
    registry.register("recorded", lambda **_: Recorded([{"records": []}, {"records": []}]))
    args = two_chunks(tmp_path) + ["--adapter", "recorded", "--max-concurrency", "2"]
    assert cli.main(args, registry=registry) == 0
    assert not overlapped.is_set()
