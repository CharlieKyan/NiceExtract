"""Synthetic native conversion contract; the subprocess is mocked in these tests."""

import hashlib
import json
import sys
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from attestextract import mineru_input as adapter
from attestextract.errors import ConfigurationError


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    pdf = tmp_path / "长论文名.pdf"
    pdf.write_bytes(b"synthetic PDF byte identity")
    config = tmp_path / "mineru.json"
    config.write_text('{"llm-aided-config":{"sentinel":"private"}}')
    monkeypatch.setenv("MINERU_TOOLS_CONFIG_JSON", str(config))
    monkeypatch.setenv("MODELSCOPE_CACHE", str(tmp_path / "models"))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hf"))
    monkeypatch.delenv("MINERU_MODEL_SOURCE", raising=False)
    monkeypatch.setattr(adapter, "_runtime_python", lambda exe: Path(sys.executable))
    monkeypatch.setattr(adapter, "_check_runtime", lambda *args: None)
    models = tmp_path / "models/models/OpenDataLab/PDF-Extract-Kit-1___0"
    state = {"calls": [], "markdown": "Sample A\r\nMass = 12 mg.\r\n", "page_count": 2}

    def local_parse(cmd, **kwargs):
        assert cmd[:4] == [sys.executable, "-I", adapter.__file__, "parse"]
        _, _, _, _, path, folder, backend, method, lang, offline = cmd
        env = kwargs["env"]
        if backend == "pipeline":
            assert env["MINERU_DEVICE_MODE"] == "cpu"
        work = Path(folder)
        child_config_path = Path(env["MINERU_TOOLS_CONFIG_JSON"])
        cfg = json.loads(child_config_path.read_text(encoding="utf-8"))
        assert "llm-aided-config" not in cfg
        if offline == "1":
            assert env["MINERU_MODEL_SOURCE"] == "local"
        elif models.exists():
            assert env["MINERU_MODEL_SOURCE"] == "modelscope"
        state["calls"].append((backend, method, lang))
        models.mkdir(parents=True, exist_ok=True)
        if not (models / "weight.bin").is_file():
            (models / "weight.bin").write_bytes(b"synthetic model")
        cfg["models-dir"] = {"pipeline": str(models)}
        child_config_path.write_text(json.dumps(cfg), encoding="utf-8")
        raw = work / "raw" / "source" / "auto"
        raw.mkdir(parents=True)
        (raw / "source.md").write_bytes(state["markdown"].encode("utf-8"))
        (raw / "source_content_list.json").write_text(json.dumps([
            {"type": "text", "text": "Sample A", "page_idx": 0},
            {"type": "text", "text": "Mass = 12 mg.", "page_idx": 1}]))
        middle = {"_version_name": "3.4.4", "_backend": "pipeline" if backend == "pipeline" else "hybrid",
                  "pdf_info": [{"page_idx": 0}, {"page_idx": 1}]}
        (raw / "source_middle.json").write_text(json.dumps(middle))
        summary = {"pdf_sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(), "page_count": state["page_count"]}
        (work / "source.json").write_text(json.dumps(summary))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(adapter.subprocess, "run", local_parse)
    return pdf, models, state


@pytest.mark.parametrize(("flags", "backend", "effort"), [
    ([], "pipeline", None),
    (["--pdf-backend", "auto"], "pipeline", None),
    (["--pdf-backend", "hybrid-engine"], "hybrid-engine", "high"),
])
def test_cli_gpu_is_opt_in(runtime, tmp_path, monkeypatch, flags, backend, effort):
    from attestextract import cli

    pdf, _, state = runtime
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    args = cli._parser().parse_args(["extract", "--input", str(pdf), "--task", "task.json", *flags])
    target = tmp_path / "prepared"
    adapter.prepare_pdf(pdf, target, **cli._pdf_options(args))
    options = adapter._json(target / "manifest.json")["options"]
    assert state["calls"] == [(backend, "auto", "ch")]
    assert (options["backend"], options["effort"]) == (backend, effort)


def test_fresh_download_discovered_and_reused_offline(runtime, tmp_path):
    pdf, _, state = runtime
    first = tmp_path / "first"
    document = adapter.prepare_pdf(pdf, first)
    assert document.text == "Sample A\r\nMass = 12 mg.\r\n"
    assert document.source_name == "长论文名.pdf"
    assert document.structure.pdf_source.page_count == 2
    (first / "unrelated.txt").write_text("never copy")
    target = tmp_path / "resumed"
    assert adapter.prepare_pdf(pdf, target, offline=True, reuse_from=first) == document
    assert state["calls"] == [("pipeline", "auto", "ch")]
    assert not (target / "unrelated.txt").exists()
    receipt = adapter._json(target / "manifest.json")
    assert receipt["reused"] and receipt["options"]["model_sha256"]


@pytest.mark.parametrize("change", ["pdf_bytes", "model_bytes", "ocr", "damaged_artifact", "bad_receipt"])
def test_changed_inputs_and_incomplete_bundles_trigger_new_conversion(runtime, tmp_path, change):
    pdf, models, state = runtime
    first = tmp_path / "first"
    adapter.prepare_pdf(pdf, first)
    options = {}
    if change == "pdf_bytes":
        pdf.write_bytes(b"second synthetic version")
    if change == "model_bytes":
        (models / "weight.bin").write_bytes(b"different model")
    if change == "ocr":
        options["method"] = "ocr"
    if change == "damaged_artifact":
        (first / "source.md").write_bytes(b"modified source")
    if change == "bad_receipt":
        data = adapter._json(first / "manifest.json")
        del data["page_count"]
        (first / "manifest.json").write_text(json.dumps(data))
    target = tmp_path / "second"
    adapter.prepare_pdf(pdf, target, offline=True, reuse_from=first, **options)
    assert len(state["calls"]) == 2
    assert not adapter._json(target / "manifest.json")["reused"]


def test_offline_missing_models_no_conversion_or_published_bundle(runtime, tmp_path):
    pdf, _, state = runtime
    with pytest.raises(ConfigurationError, match="mineru-models-download"):
        adapter.prepare_pdf(pdf, tmp_path / "empty", offline=True)
    assert not state["calls"]
    assert not (tmp_path / "empty").exists()


def test_page_loss_fails_without_publishing(runtime, tmp_path):
    pdf, _, state = runtime
    state["page_count"] = 3
    with pytest.raises(ConfigurationError, match="page count"):
        adapter.prepare_pdf(pdf, tmp_path / "lost-page")
    assert not (tmp_path / "lost-page").exists()


def test_online_partial_snapshot_can_fetch_missing_weights(runtime, tmp_path):
    pdf, models, state = runtime
    models.mkdir(parents=True)
    (models / "layout.bin").write_bytes(b"partial snapshot missing OCR")
    adapter.prepare_pdf(pdf, tmp_path / "new-language", language="en")
    assert state["calls"] == [("pipeline", "auto", "en")]


def test_offline_audit_allows_windows_self_pipe_without_external_transport(monkeypatch):
    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    with socket.socket() as peer:
        adapter._offline_connections("socket.connect", (peer, ("127.0.0.1", 45374)))
        with pytest.raises(OSError, match="external"):
            adapter._offline_connections("socket.connect", (peer, ("192.0.2.1", 443)))
    with pytest.raises(OSError, match="external"):
        adapter._offline_connections("socket.getaddrinfo", ("example.invalid", 443, 0, 0, 0))
