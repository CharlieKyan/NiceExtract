"""Black-box checks for the fixed draft path and its handoff package."""
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tomllib
from zipfile import ZipFile

import httpx
import pytest

from niceextract import __version__, bridge
from niceextract.backends import ReplayBackend
from niceextract.bridge import ExtractionError, extract_table, openai_backend
from niceextract.errors import BackendError
from niceextract.task_input import compile_task, needs_confirmation, resolve_task


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "handoff/example"
TEXT = (EXAMPLE / "input.md").read_bytes().decode("utf-8")
TASK = json.loads((EXAMPLE / "task.json").read_bytes())
ANSWERS = json.loads((EXAMPLE / "replay.json").read_bytes())
EXPECTED = json.loads((EXAMPLE / "expected.json").read_bytes())
DEFAULT = "Extract the requested attributes with original source evidence for each observation."


def test_one_observation_per_row_and_original_unicode_coordinates():
    result = extract_table(TEXT, TASK, backend=ReplayBackend(ANSWERS), max_calls=5)
    assert result == {**EXPECTED, "engine_version": __version__}
    assert [row["cells"] for row in result["rows"]] == [{"功率": "18", "转速": None}, {"功率": None, "转速": "720"}]
    original = "🌍\r\n" + TEXT.replace("\n", "\r\n")
    result = extract_table(original, TASK, backend=ReplayBackend([{"records": []}, *ANSWERS]))
    assert len(result["rows"]) == 2
    for row in result["rows"]:
        span = row["value_span"]
        assert original[span["start"]:span["end"]] == row["cells"][row["field"]]
        assert row["review"] == "pending"


def test_explicit_default_keeps_its_origin_and_old_bare_columns_still_need_confirmation():
    bare = compile_task(columns=["speed"]).model_dump(mode="json")
    assert "description_source" not in bare["input_materials"]
    assert needs_confirmation(bare)
    explicit = compile_task(columns=["speed"], prompt_description=DEFAULT)
    restored = resolve_task(json.loads(explicit.model_dump_json()))
    assert not needs_confirmation(restored)
    assert restored == explicit
    result = extract_table(TEXT, {**TASK, "prompt_description": DEFAULT}, backend=ReplayBackend(ANSWERS))
    assert result["status"] == "needs_review"


@pytest.mark.parametrize("task", [{}, {"columns": ["speed"]}, {"field_list": {"speed": ""}}])
def test_invalid_tasks_never_consume_replay(task):
    reader = ReplayBackend(ANSWERS)
    with pytest.raises(ExtractionError, match="first_read/invalid_task"):
        extract_table(TEXT, task, backend=reader)
    assert reader._position == 0


def test_typed_numeric_reply_survives_evidence_validation_and_keeps_a_string_cell():
    replies = json.loads((EXAMPLE / "replay.json").read_bytes())
    replies[0]["records"][0]["values"]["value"] = 18
    task = {**TASK, "field_types": {"功率": {"kind": "numeric"}}}
    result = extract_table(TEXT, task, backend=ReplayBackend(replies))
    row = result["rows"][0]
    assert row["cells"] == {"功率": "18", "转速": None}
    assert row["value_span"]["quote"] == "18"
    with pytest.raises(ExtractionError, match="first_read/invalid_response"):
        extract_table(TEXT, TASK, backend=ReplayBackend(replies))

    replies[0]["records"][0]["values"]["value"] = True
    with pytest.raises(ExtractionError, match="first_read/invalid_response"):
        extract_table(TEXT, task, backend=ReplayBackend(replies))


def test_recognize_legacy_protocol_before_wrapping_or_spending():
    reader = ReplayBackend(ANSWERS, output_protocol="native-v1")
    with pytest.raises(ExtractionError, match="setup/unsupported_protocol"):
        extract_table(TEXT, TASK, backend=reader)
    assert reader._position == 0


def test_limits_cover_known_first_pass_and_later_dynamic_requests():
    reader = ReplayBackend(ANSWERS)
    with pytest.raises(ExtractionError, match="first_read/call_limit"):
        extract_table("Preface.\n\n" + TEXT, TASK, backend=reader, max_calls=1)
    assert reader._position == 0
    with pytest.raises(ExtractionError, match="review/call_limit"):
        extract_table(TEXT, TASK, backend=reader, max_calls=4)
    assert reader._position == 4


@pytest.mark.parametrize("function,stage", [("read_original", "first_read"), ("build_draft", "review"), ("_result", "output")])
def test_internal_errors_are_not_reported_as_bad_task(monkeypatch, function, stage):
    def fail(*args, **kwargs):
        raise TypeError("synthetic private error")
    monkeypatch.setattr(bridge, function, fail)
    with pytest.raises(ExtractionError) as error:
        extract_table(TEXT, TASK, backend=ReplayBackend(ANSWERS))
    assert str(error.value) == stage + "/internal_error"


@pytest.mark.parametrize("stage", ["first_read", "review"])
def test_untrusted_error_code_is_redacted(stage):
    class Failing(ReplayBackend):
        def generate(self, request):
            if self._position == 0 and stage == "review":
                return super().generate(request)
            raise BackendError("private message", code="private code")

    with pytest.raises(ExtractionError) as error:
        extract_table(TEXT, TASK, backend=Failing(ANSWERS))
    assert str(error.value) == stage + "/adapter_error"


def test_partial_and_empty_have_distinct_statuses():
    class Partial(ReplayBackend):
        def generate(self, request):
            if request.chunk_id == "chunk-0001":
                raise BackendError("private message", code="private code")
            return super().generate(request)

    result = extract_table("Preface.\n\n" + TEXT, TASK, backend=Partial(ANSWERS))
    assert result["status"] == "partial"
    assert result["review"]["problems"] == [{"chunk": "chunk-0001", "code": "adapter_error"}]
    assert len(result["rows"]) == 2
    empty = ReplayBackend([{"records": []}, {"claims": [], "disputes": []}, {"claims": []}])
    result = extract_table("No measurements.", TASK, backend=empty)
    assert result["rows"] == [] and result["status"] == "needs_review"
    assert result["review"]["required"]


@pytest.mark.parametrize("citations, status", [(["e3"], "needs_review"), ([], "partial"),
                                             (["e9999"], "partial"), (["e1"], "partial")])
def test_heading_status_uses_the_same_evidence_as_the_repair_prompt(citations, status):
    text = "|item|score|\n|---|---|\n|A|low|\n"
    task = {"field_list": {"score": "Reported score"}, "prompt_description": "Report each score."}
    value = {"ref": "table-0001-r0001-c0001", "quote": "low"}
    owner = {"ref": "table-0001-r0001-c0000", "quote": "A"}
    missing = {"value": None, "sources": [], "relation": None}
    record = {
        "record_id": "one", "record_type": "score", "scope": "individual", "scope_sources": [],
        "anchors": [value],
        "fields": {"entity": {"value": "A", "sources": [owner], "relation": "row"},
                   "value": {"value": "low", "sources": [value], "relation": "anchor"},
                   "unit": missing, "conditions": missing},
    }
    backend = ReplayBackend([
        {"records": [record]},
        {"meanings": [{"group": "g1", "interpretation": "score", "evidence": citations}]},
        {"claims": [], "disputes": []}, {"claims": []}, {"claims": []},
    ])
    result = extract_table(text, task, backend=backend)
    assert result["status"] == status
    problems = [{"chunk": "meaning", "code": "incomplete_heading_review"}] if status == "partial" else []
    assert result["review"]["problems"] == problems
    assert result["rows"][0]["cells"] == {"score": "low"}


def test_adapter_setup_never_exposes_property_errors():
    class Broken:
        @property
        def name(self):
            raise RuntimeError("private settings")

    with pytest.raises(ExtractionError) as error:
        extract_table(TEXT, TASK, backend=Broken())
    assert str(error.value) == "setup/invalid_backend"


def test_unpaired_surrogate_never_reaches_backend():
    reader = ReplayBackend(ANSWERS)
    with pytest.raises(ExtractionError, match="input/invalid_unicode"):
        extract_table("A\udc80B", TASK, backend=reader)
    assert reader._position == 0


def test_access_denial_stops_all_further_requests():
    requests = []

    def deny(request):
        requests.append(request)
        return httpx.Response(403, json={"error": {"message": "private text"}})

    backend = openai_backend(base_url="https://example.invalid/v1", model="mock", api_key="fixture")
    backend._transport = httpx.MockTransport(deny)
    with pytest.raises(ExtractionError, match="first_read/permission_denied"):
        extract_table("Preface.\n\n" + TEXT, TASK, backend=backend)
    assert len(requests) == 1


def test_built_source_imports_are_closed_and_demo_runs_in_isolation(tmp_path):
    target = tmp_path / "bridge.zip"
    subprocess.run([sys.executable, "scripts/build_bridge.py", str(target)], cwd=ROOT, check=True)
    directory = tmp_path / f"NiceExtract-{__version__}"
    with ZipFile(target) as archive:
        archive.extractall(tmp_path)
    metadata = tomllib.loads((directory / "pyproject.toml").read_text(encoding="utf-8"))
    assert metadata["project"]["version"] == __version__ + "+bridge.1"
    for line in (directory / "SHA256SUMS").read_text().splitlines():
        digest, path = line.split("  ", 1)
        assert hashlib.sha256((directory / path).read_bytes()).hexdigest() == digest
    core = directory / "src/niceextract_bridge/_core"
    modules = {path.stem for path in core.glob("*.py")}
    assert {"coverage_roles", "coverage_events", "coverage_rescue", "observation_reconciliation"} <= modules
    assert not modules & {"pipeline", "execution", "compare_evidence", "task_chat", "dataset", "cli"}
    for path in core.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.ImportFrom) and node.level and node.module:
                assert node.level == 1 and node.module in modules, (path.name, node.module)
    run = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c",
         "import runpy,sys;sys.path.insert(0,'src');runpy.run_path('demo.py',run_name='__main__')"],
        check=True, cwd=directory, capture_output=True)
    assert json.loads(run.stdout) == {**EXPECTED, "engine_version": __version__}
