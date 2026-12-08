import json
from threading import Event

import pytest

from niceextract import Document, cli, extract
from niceextract.backends import ReplayBackend
from niceextract.errors import ConfigurationError
from niceextract.input_paths import discover_inputs


TASK = {"name": "sample", "record_types": {"reading": {"fields": {"mass": {"type": "integer"}}}}}


def test_directory_selection_preserves_manual_overrides_and_skips_own_runs(tmp_path):
    for name in ("甲.pdf", "甲.md", "甲-补充.md", "乙.TXT", "nested/甲.md", "previous/report.md"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("example", encoding="utf-8")
    (tmp_path / "previous/batch-inputs.json").write_text("{}")
    bundle = tmp_path / "export.json.source"
    bundle.mkdir()
    for name in ("manifest.json", "source.md", "middle.json", "content_list.json"):
        (bundle / name).touch()
    found = discover_inputs([tmp_path], recursive=True)
    assert [p.relative_to(tmp_path).as_posix() for p in found.paths] == [
        "nested/甲.md", "乙.TXT", "甲-补充.md", "甲.pdf"]
    assert found.skipped == [{"path": str(tmp_path / "甲.md"), "reason": "same_stem_pdf"}]
    assert tmp_path / "nested/甲.md" not in discover_inputs([tmp_path]).paths
    assert discover_inputs([tmp_path / "甲.md"]).paths == [tmp_path / "甲.md"]


def test_python_single_text_file_preserves_line_endings_and_old_entry(tmp_path):
    path = tmp_path / "an intentionally long synthetic title.md"
    path.write_bytes("Mass was 9 g.\r\n".encode())
    kwargs = dict(task=TASK, backend=ReplayBackend([{"records": []}]))
    result = extract(input_path=path, **kwargs)
    assert result.source.sha256 == Document.from_text("Mass was 9 g.\r\n").text_sha256
    with pytest.raises(ConfigurationError, match="either text or input_path"):
        extract(text="text", input_path=path, **kwargs)


def test_python_batch_manifest_masks_credentials_without_changing_output_paths(tmp_path, monkeypatch):
    credential = "synthetic-python-batch-key"
    monkeypatch.setenv("NICEEXTRACT_API_KEY", credential)
    papers = tmp_path / credential
    papers.mkdir()
    (papers / "sample.txt").write_text("Synthetic mass 9.", encoding="utf-8")
    out = papers / "run"
    [job] = extract(input_path=papers, task=TASK, backend=ReplayBackend([{"records": []}]),
                    output_dir=out, backend_identity="synthetic-replay", progress="quiet")
    assert job.status == "complete" and job.output_dir.is_dir()
    payload = (out / "batch-inputs.json").read_text(encoding="utf-8")
    assert credential in str(job.output_dir) and credential not in payload
    assert json.loads(payload)["jobs"][0]["status"] == "complete"


def test_preparation_overlaps_extraction_and_one_pdf_serves_two_tasks(tmp_path, monkeypatch):
    papers = tmp_path / "papers"
    papers.mkdir()
    for name in ("A.pdf", "A.md", "B.pdf"):
        (papers / name).touch()
    started, converting = Event(), Event()
    calls = []

    def convert(path, destination, **kwargs):
        assert kwargs["backend"] == "pipeline"
        calls.append(path.name)
        if path.name == "B.pdf":
            converting.set()
            assert started.wait(8)
        return Document.from_text("Synthetic mass 9.", source_name=path.name)

    class Recorded(ReplayBackend):
        def generate(self, request):
            started.set()
            assert converting.wait(8)
            return super().generate(request)

    monkeypatch.setattr("niceextract.mineru_input.prepare_pdf", convert)
    out = tmp_path / "output"
    results = extract(input_path=papers, task=[TASK, TASK], output_dir=out,
                      backend=Recorded([{"records": []}] * 4), backend_identity="synthetic-overlap", progress="quiet")
    assert [(r.document_index, r.task_index, r.status) for r in results] == [
        (0, 0, "complete"), (0, 1, "complete"), (1, 0, "complete"), (1, 1, "complete")]
    assert calls == ["A.pdf", "B.pdf"]
    assert json.loads((out / "batch-inputs.json").read_text(encoding="utf-8"))["skipped"][0]["path"].endswith("A.md")


def test_bad_pdf_is_reported_and_text_file_completes_cli_and_python(tmp_path, monkeypatch, capsys):
    def reject(*args, **kwargs):
        raise ConfigurationError("Synthetic PDF parse failure.")

    monkeypatch.setattr("niceextract.mineru_input.prepare_pdf", reject)
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "broken.pdf").touch()
    (papers / "valid.txt").write_text("Synthetic reading.", encoding="utf-8")
    task_path = tmp_path / "task.json"
    task_path.write_text(json.dumps(TASK))
    result = extract(input_path=papers, task=TASK, backend=ReplayBackend([{"records": []}]),
                     output_dir=tmp_path / "python", backend_identity="synthetic-replay", progress="quiet")
    assert [item.status for item in result] == ["failed", "complete"]
    assert "parse failure" in result[0].error
    args = ["extract", "--input", str(papers), "--task", str(task_path), "--check",
            "--base-url", "https://synthetic.invalid/v1", "--model", "offline",
            "--output-dir", str(tmp_path / "cli")]
    assert cli.main(args) == 1
    plan = json.loads(capsys.readouterr().out)
    assert [row["exit_code"] for row in plan["jobs"]] == [1, 0]
    assert plan["network_calls"] == 0


def test_batch_preserves_valid_explicit_input_after_missing_file(tmp_path, capsys):
    good = tmp_path / "good.txt"
    good.write_text("Synthetic source.")
    task = tmp_path / "task.json"
    task.write_text(json.dumps(TASK))
    assert cli.main(["extract", "--input", str(tmp_path / "missing.txt"), "--input", str(good),
                     "--task", str(task), "--output-dir", str(tmp_path / "out"), "--check",
                     "--base-url", "https://synthetic.invalid/v1", "--model", "offline"]) == 1
    jobs = json.loads(capsys.readouterr().out)["jobs"]
    assert jobs[0]["error"] and [row["exit_code"] for row in jobs] == [1, 0]


def test_python_path_batch_separates_reviewable_table_from_plain_success(tmp_path):
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "a.md").write_text("Synthetic reading.", encoding="utf-8")
    (papers / "b.md").write_text("<table><tr><td>10</td><td>mass</td></tr>"
                                 "<tr><td>11</td></tr></table>", encoding="utf-8")
    out = tmp_path / "run"
    jobs = extract(input_path=papers, task=TASK, backend=ReplayBackend([{"records": []}] * 2),
                   output_dir=out, backend_identity="synthetic-grid-review", progress="quiet")
    assert [item.status for item in jobs] == ["complete", "review_required"]
    manifest = json.loads((out / "batch-inputs.json").read_bytes())
    assert len(manifest["jobs"]) == 2
    [attention] = manifest["needs_attention"]
    assert attention["input"] == str(papers / "b.md")
    assert attention["output_dir"] == str(jobs[1].output_dir)
    [summary] = attention["table_fallbacks"]
    assert summary["table_id"] == "table-0001" and summary["route"] == "text_review"
    assert "candidates" not in summary


def test_resume_from_a_batch_task_can_reuse_its_document_bundle(tmp_path, monkeypatch):
    prior_bundles = []

    def convert(path, destination, **options):
        prior_bundles.append(options["reuse_from"])
        destination.mkdir(parents=True)
        return Document.from_text("Synthetic observation.", source_name=path.name)

    monkeypatch.setattr("niceextract.mineru_input.prepare_pdf", convert)
    papers = tmp_path / "papers"
    papers.mkdir()
    paper = papers / "synthetic.pdf"
    paper.touch()
    batch = tmp_path / "batch"
    args = dict(task=TASK, backend_identity="synthetic-replay", progress="quiet")
    jobs = extract(input_path=papers, backend=ReplayBackend([{"records": []}]), output_dir=batch, **args)
    assert jobs[0].status == "complete"
    result = extract(input_path=paper, backend=ReplayBackend([]), resume_from=jobs[0].output_dir,
                     output_dir=tmp_path / "resumed", **args)
    assert result.format_status == "complete"
    assert jobs[0].output_dir == batch / "synthetic" / "sample"
    assert prior_bundles == [None, batch / "synthetic" / "source"]
