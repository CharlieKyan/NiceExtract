"""Independent synthetic expectations for first pass, without provider traffic."""

import json

import httpx
import pytest

from niceextract import BackendResponse, compare_views, first_read, load_task, prepare_task_chat
from niceextract.cli import main
from niceextract.errors import BackendError, ConfigurationError


TASK = {"columns": ["item", "score"], "prompt_description": "Report score for each item and trial."}
SHEET = "# 1 Run\r\n\r\n|item|score|\r\n|---|---|\r\n|A|low|\r\n|B|0|\r\n|C||\r\n"


def record(value, quote, field="score"):
    return {"record_type": field, "values": {"entity": None, "value": value, "unit": None, "conditions": None},
            "quotes": {"entity": "", "value": quote, "unit": "", "conditions": ""}}


class Reader:
    name = "mock-service"

    def __init__(self, *answers):
        self.requests = []
        self.answers = iter(answers)

    def generate(self, request):
        self.requests.append(request)
        item = next(self.answers)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, BackendResponse):
            return item
        return BackendResponse(text=json.dumps({"records": item}), usage={"completion_tokens": 5})


def test_initial_coverage_is_not_recall(tmp_path):
    backend = Reader([record("low", "|A|low|"), record("0", "|B|0|")])
    run = first_read(SHEET, TASK, strategy="chapter", backend=backend, output_dir=tmp_path)
    assert json.loads(backend.requests[0].messages[1]["content"])["source"] == SHEET
    assert run["audit"]["cell_statuses"] == {"header": 2, "value_mentioned": 2, "needs_check": 3, "blank": 1}
    assert run["audit"]["requires_review"] and run["status"] == "needs_check"
    assert run["audit"]["semantic_verification"] == "not_run"
    assert run["audit"]["jobs"][0]["usage"] == {"completion_tokens": 5}
    assert json.loads((tmp_path / "initial-audit.json").read_text()) == run["audit"]
    assert (tmp_path / "responses/chapter-0001.0001.txt").is_file()
    assert (tmp_path / "initial/chapter-0001.0001.json").is_file()
    assert run["audit"]["records"][0]["value_span"]["start"] == SHEET.index("low")


def test_same_value_two_trials_and_unlocatable_quotes():
    text = SHEET.replace("|B|0|", "|B|low|")
    run = first_read(text, TASK, strategy="chapter", backend=Reader([record("low", "low"),
                                                                     record("low", "fabricated")]))
    assert not any(r["value_span"] for r in run["audit"]["records"])
    assert "value_mentioned" not in run["audit"]["cell_statuses"]
    run = first_read(text, TASK, strategy="chapter", backend=Reader([record("low", "|A|low|"),
                                                                     record("low", "|B|low|")]))
    assert run["audit"]["cell_statuses"]["value_mentioned"] == 2


def test_original_table_uses_existing_route_without_gap_call():
    anchor = {"ref": "table-0001-r0001-c0001", "quote": "low"}
    missing = {"value": None, "sources": [], "relation": None}
    table_record = {
        "record_id": "row1", "record_type": "score",
        "fields": {"entity": missing, "unit": missing, "conditions": missing,
                   "value": {"value": "low", "sources": [anchor], "relation": "anchor"}},
        "anchors": [anchor], "scope": "individual", "scope_sources": [],
    }
    backend = Reader([], [table_record])
    result = first_read(SHEET, TASK, backend=backend)
    assert len(backend.requests) == 2
    assert result["audit"]["cell_statuses"]["value_mentioned"] == 1
    assert result["audit"]["records"][0]["origin"] == ["table-0001"]
    assert result["audit"]["jobs"][0]["status"] == "check_empty"
    assert result["status"] == "needs_check"


def test_strict_truncation_never_splits_or_counts_prefix():
    reply = BackendResponse(text='{"records":[]}', finish_reason="length", usage={"completion_tokens": 79})
    reader = Reader(reply)
    result = first_read(SHEET, TASK, strategy="chapter", backend=reader)
    assert len(reader.requests) == 1
    assert result["result"]["chunk_failures"][0]["code"] == "truncated_response"
    assert result["audit"]["records"] == []
    assert result["audit"]["coverage"]["processed_body_characters"] == 0
    assert result["audit"]["usage"]["completion_tokens"] == 79
    assert result["audit"]["cell_statuses"]["incomplete"] == 5


@pytest.mark.parametrize("strategy", ["chapter", "chapter-batch", "original"])
def test_overflow_is_not_sent(strategy):
    reader = Reader()
    run = first_read(SHEET, TASK, strategy=strategy, context_tokens=100, output_tokens=50, backend=reader)
    assert not reader.requests and run["plan"]["planned_calls"] == 0
    assert run["status"] == "failed_execution"
    assert run["audit"]["coverage"]["planned_body_characters"] == len(SHEET)
    assert run["audit"]["coverage"]["processed_body_characters"] == 0
    assert all(f["code"] == "context_overflow" for f in run["result"]["chunk_failures"])


def test_batch_sees_whole_chapter_and_saves_misplaced_answers(tmp_path):
    text = "# 1 Test\n\nA scored low.\n\nB scored excellent.\n\nC scored average."
    records = [record("low", "A scored low."), record("excellent", "B scored excellent."),
               record("average", "C scored average.")]
    backend = Reader(*([records] * 3))
    run = first_read(text, TASK, strategy="chapter-batch", output_tokens=590,
                     backend=backend, output_dir=tmp_path)
    assert len(backend.requests) == 3
    assert all(json.loads(r.messages[1]["content"])["source"] == text for r in backend.requests)
    excerpts = [json.loads(r.messages[1]["content"])["output_scope"]["excerpt"] for r in backend.requests]
    assert "".join(excerpts) == text
    assert run["audit"]["jobs"][0]["deferred"][0]["owners"] == [backend.requests[1].chunk_id]
    assert len({r.messages[0]["content"] for r in backend.requests}) == 3
    assert [r["origin"] for r in run["audit"]["records"]] == [[r.chunk_id] for r in backend.requests]
    assert run["audit"]["deferred_count"] == 6
    assert run["audit"]["coverage"]["processed_body_characters"] == len(text)
    assert run["audit"]["usage"]["completion_tokens"] == 15
    assert len(json.loads((tmp_path / "responses/chapter-0001.0001.txt").read_text())["records"]) == 3


def test_oversized_single_unit_splits_return_by_field_only():
    reader = Reader(*([[record("fair", "fair"), record("A", "A", field="item")]] * 2))
    run = first_read("A ranked fair.", TASK, strategy="chapter-batch", output_tokens=50, backend=reader)
    assert [r["type"] for r in run["audit"]["records"]] == ["item", "score"]
    assert run["audit"]["deferred_count"] == 2
    assert [job["columns"] for job in run["plan"]["jobs"]] == [["item"], ["score"]]


def test_independent_views_and_index():
    reader = Reader([record("fair", "fair")], [record("fair", "fair")], [], [])
    audits = [first_read("A ranked fair.", TASK, strategy="chapter", view=view, backend=reader)["audit"]
              for view in ("direct", "descriptions", "objects", "facts")]
    assert len({r.messages[0]["content"] for r in reader.requests}) == 4
    assert len({r.messages[1]["content"] for r in reader.requests}) == 1
    assert "Skip purely numeric records" in reader.requests[1].messages[0]["content"]
    assert "Skip purely numeric records" not in reader.requests[0].messages[0]["content"]
    assert len(compare_views(audits)["mentions"][0]["references"]) == 2
    assert compare_views(audits)["distinct_mentions"]["overlap"] == 1
    with pytest.raises(ValueError):
        compare_views([audits[0], audits[0]])
    with pytest.raises(ValueError):
        compare_views([audits[0], dict(audits[1], task_sha256="other")])


def test_format_and_billing_failures_never_create_fake_empty_success():
    reader = Reader(BackendResponse(text="bad JSON"), BackendError("stop", code="billing_error"))
    run = first_read("# 1 Run\nA\n# 2 Run\nB\n# 3 Run\nC\n", TASK, strategy="chapter", backend=reader)
    assert len(reader.requests) == 2
    assert [j["status"] for j in run["audit"]["jobs"]] == ["failed", "failed", "not_sent"]
    assert len(run["result"]["chunk_failures"]) == 3
    assert run["audit"]["coverage"]["processed_body_characters"] == 0


def test_confirmation_and_offline_preflight(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CUSTOM_TEST_KEY", "hidden-test-credential")
    with pytest.raises(ConfigurationError, match="task-chat"):
        first_read(SHEET, {"columns": TASK["columns"]}, check=True)
    with pytest.raises(ConfigurationError, match="record_types"):
        first_read(SHEET, {"name": "test", "record_types": {"x": {"fields": {"raw": {"type": "string"}}}}}, check=True)
    fields = ["item", "score"]
    pending = prepare_task_chat(fields, tmp_path / "task")
    task_path = prepare_task_chat(fields, tmp_path / "task", confirm=pending["confirmation_token"])["task_path"]
    source = tmp_path / "test.md"
    source.write_bytes(b"# hidden-test-credential\nA score 4.")
    out = tmp_path / "out"
    args = ["first-read", "--task", str(task_path), "--input", str(source), "--strategy", "all",
            "--view", "all", "--output-dir", str(out)]
    assert main([*args, "--check", "--api-key-env", "CUSTOM_TEST_KEY",
                 "--env-file", str(tmp_path / "does-not-exist")]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["network_calls"] == 0 and len(summary["runs"]) == 12
    assert len({r["task_sha256"] for r in summary["runs"]}) == 1
    assert not any(b"hidden-test-credential" in p.read_bytes() for p in out.rglob("*.json"))
    assert main([*args, "--check"]) == 1
    with pytest.raises(ConfigurationError, match="max_calls"):
        first_read(SHEET, load_task(task_path), backend=Reader(), max_calls=0)


def test_three_strategies_mock_http(tmp_path, monkeypatch, capsys):
    # All HTTP endpoints are synthetic and all requests use the in-memory mock transport.
    original = httpx.Client
    posts = []

    def handle(request):
        if request.method == "GET":
            return httpx.Response(401)
        posts.append(request)
        response = json.dumps({"records": [record("fair", "fair")]})
        return httpx.Response(200, json={"model": "mock", "id": "fake",
            "choices": [{"message": {"content": response}, "finish_reason": "stop"}]})

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handle)
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setenv("NICEEXTRACT_MODEL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("NICEEXTRACT_API_KEY", "disabled-test-secret")
    task = tmp_path / "task.json"
    task.write_text(json.dumps(TASK))
    path = tmp_path / "test.md"
    path.write_bytes(b"# Run\nA scored fair.")
    args = ["first-read", "--task", str(task), "--input", str(path), "--strategy", "all",
            "--output-dir", str(tmp_path / "run"), "--base-url", "https://example.invalid/v1",
            "--model-id", "synthetic-reader"]
    assert main([*args, "--max-calls", "3"]) == 0
    assert len(posts) == 3
    assert len(json.loads(capsys.readouterr().out)["runs"]) == 3
    assert len(list((tmp_path / "run").rglob("views.json"))) == 3
    assert not any(b"disabled-test-secret" in p.read_bytes() for p in tmp_path.rglob("*.json"))
    args[8] = str(tmp_path / "refused")
    assert main([*args, "--max-calls", "2"]) == 1
    assert len(posts) == 3


def test_ten_independent_measurements_and_qualitative_cells():
    rows = [f"|{n}|{n * 11}|low|" for n in range(1, 11)]
    text = "# Readings\n|trial|score|phase|\n|---|---|---|\n" + "\n".join(rows) + "\n|11|不适用|N/A|"
    records = [record(str(n * 11), row) for n, row in enumerate(rows, 1)]
    data = first_read(text, TASK, strategy="chapter", backend=Reader(records))
    cells = data["audit"]["cells"]
    assert [c["row"] for c in cells if c["status"] == "value_mentioned"] == list(range(1, 11))
    assert cells[-2]["status"] == "explicit_not_applicable"
    assert cells[-1]["status"] == "needs_check"
    assert all(c["content_hint"] == "text" for c in cells if c["row"] and c["column"] == 2)


def test_table_value_must_land_inside_selected_anchor():
    text = SHEET.replace("|A|low|", "|A|low or high|")
    anchor = {"ref": "table-0001-r0001-c0001", "quote": "low"}
    missing = {"value": None, "sources": [], "relation": None}
    rec = {"record_id": "r1", "record_type": "score", "anchors": [anchor],
           "scope": "individual", "scope_sources": [],
           "fields": {"entity": missing, "unit": missing, "conditions": missing,
                      "value": {"value": "high", "sources": [dict(anchor, quote="high")], "relation": "anchor"}}}
    data = first_read(text, TASK, strategy="original", backend=Reader([], [rec]))
    assert data["audit"]["records"][0]["value_span"] is None
    assert data["audit"]["records"][0]["review"]


def test_empty_review_saves_range_and_manifest(tmp_path):
    data = first_read("No score appears.", TASK, strategy="chapter", backend=Reader([]), output_dir=tmp_path)
    pending, = data["audit"]["coverage"]["unresolved"]
    assert pending["literal_field_hints"] == ["score"]
    assert pending["body"] == [{"start": 0, "end": 17}]
    assert json.loads((tmp_path / "manifest.json").read_text())["status"] == "needs_check"
    # dev8 omits the default format_status in a successful serialized result.
    assert data["result"].get("format_status", "complete") == "complete"


def test_answer_outside_assignment_is_traceable_and_not_promoted():
    text = "# 1 Run\n\nA scored low.\n\nB scored excellent."
    reader = Reader([], [record("low", "A scored low.")])
    data = first_read(text, TASK, strategy="chapter-batch", backend=reader, output_tokens=590)
    cross, = data["audit"]["cross_batch"]
    assert cross["status"] == "missing_in_owner"
    assert cross["owners"] == [reader.requests[0].chunk_id]
    assert cross["reported_in"] == reader.requests[1].chunk_id
    assert data["audit"]["records"] == []
