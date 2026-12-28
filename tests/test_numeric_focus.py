"""Synthetic focus decisions and dispatch counts. No live model or expert labels."""

from copy import deepcopy
import json

import pytest

from niceextract import BackendResponse, compare_views, first_read
from niceextract.cli import main
from niceextract.errors import ConfigurationError
from niceextract.numeric_focus import numeric_focus


TASK = {"columns": ["item", "score"], "prompt_description": "Report score for each item."}
INTRO = "试验背景。\r\n\r\n"
TABLE = "|item|score|\r\n|---|---|\r\n|A|0|\r\n|B|0|\r\n"


class Reader:
    name = "mock-service"

    def __init__(self, *answers):
        self.requests = []
        self.answers = iter(answers)

    def generate(self, request):
        self.requests.append(request)
        answer = next(self.answers)
        if isinstance(answer, BackendResponse):
            return answer
        return BackendResponse(text=json.dumps({"records": answer}))


def _direct(text, *answers, **options):
    return first_read(text, TASK, backend=Reader(*answers), **options)


def _focus(text, report):
    return numeric_focus(text, report["plan"], report["audit"])


@pytest.mark.parametrize(("source", "reason"), [
    ("Measured 5 kg.", "uncovered_unit"),
    (r"Measured $3\,\mathrm{m}$.", "uncovered_unit"),
    ("Measured 0.004 %.", "uncovered_decimal_or_scale"),
    ("Measured 6 ± 1.", "bound_or_uncertainty"),
    ("Result ≥ 8.", "range_or_bound"),
    ("Score 3–5.", "range_or_bound"),
    ("SCORE 7.", "missing_literal_field"),
    ("Score 1, 2, 3.", "dense_uncovered_numbers"),
])
def test_weak_empty_reply_needs_an_independent_clue(source, reason):
    report = _direct(source, [])
    focus = _focus(source, report)
    assert focus["selected"] == ["chunk-0001"]
    assert reason in focus["reasons"]["chunk-0001"]
    assert "empty_numeric_body" in focus["reasons"]["chunk-0001"]


def test_unlocated_duplicate_number_and_one_missing_table_cell():
    value = {"record_type": "score", "values": {"entity": None, "value": "0", "unit": None, "conditions": None},
             "quotes": {"entity": "", "value": "|A|0|", "unit": "", "conditions": ""}}
    report = _direct(TABLE, [value], strategy="chapter")
    assert report["audit"]["cell_statuses"]["value_mentioned"] == 1
    assert _focus(TABLE, report)["reason_counts"]["uncovered_numeric_cell"] == 1
    value["quotes"]["value"] = "0"
    ambiguous = _direct(TABLE, [value], strategy="chapter")
    assert _focus(TABLE, ambiguous)["reason_counts"]["review_needed"] == 1


def test_prior_failure_remains_visible_when_no_numbers_were_found():
    source = "No numbers."
    report = _direct(source, BackendResponse(text='{"records":[]}', finish_reason="length"))
    assert _focus(source, report)["reason_counts"] == {"failed": 1}


def test_numbered_references_alone_do_not_force_a_second_call():
    source = "References\n[1] 2019, 3, 19–21. [2] 2023, 7, 8–11."
    report = _direct(source, [])
    reader = Reader()
    run = first_read(source, TASK, view="facts", backend=reader, focus_from=report, max_calls=0)
    assert reader.requests == []
    assert run["plan"]["planned_calls"] == run["result"]["run"]["chunk_count"] == 0
    assert run["audit"]["coverage"]["processed_body_characters"] == 0
    assert run["audit"]["job_statuses"] == {"skipped_by_focus": 1}
    assert "chunk_failures" not in run["result"]


def test_only_selected_assignments_are_dispatched_and_source_is_unchanged():
    text = INTRO + TABLE
    direct = _direct(text, [], [])
    original = deepcopy(direct)
    reader = Reader([])
    run = first_read(text, TASK, view="facts", backend=reader, focus_from=direct, max_calls=1)
    assert direct == original
    assert [req.chunk_id for req in reader.requests] == ["table-0001"]
    assert run["plan"]["unfocused_planned_calls"] == 2
    assert run["plan"]["planned_calls"] == run["result"]["run"]["chunk_count"] == 1
    assert run["plan"]["numeric_focus"]["skipped"] == ["prose-0001"]
    assert run["plan"]["numeric_focus"]["reasons"]["prose-0001"] == []
    assert [j["status"] for j in run["plan"]["jobs"]] == ["skipped_by_focus", "ready"]
    assert run["audit"]["jobs"][0]["attempts"] == 0
    assert run["audit"]["coverage"]["processed_body_characters"] == len(TABLE)
    assert run["audit"]["coverage"]["planned_body_characters"] == len(text)
    assert run["result"]["run"]["request_attempts"] == 1
    assert "chunk_failures" not in run["result"]
    assert not compare_views([direct["audit"], run["audit"]])["mentions"]


def test_non_numeric_table_is_not_counted_as_examined():
    text = TABLE.replace("|0|", "|low|")
    direct = _direct(text, [])
    focused = first_read(text, TASK, view="facts", backend=Reader(), focus_from=direct)
    assert focused["audit"]["cell_statuses"] == {"header": 2, "skipped_by_focus": 4}


def test_focus_rejects_different_direct_evidence_before_dispatch():
    source = "Measured 5 kg."
    report = _direct(source, [])
    reader = Reader()
    options = dict(view="facts", backend=reader, focus_from=report)
    with pytest.raises(ConfigurationError):
        first_read(source + "\r\n", TASK, **options)
    with pytest.raises(ConfigurationError):
        first_read(source, dict(TASK, prompt_description="Use maximum score."), **options)
    with pytest.raises(ConfigurationError):
        first_read(source, TASK, strategy="chapter", **options)
    with pytest.raises(ConfigurationError):
        first_read(source, TASK, table_policy="inline", **options)
    with pytest.raises(ConfigurationError):
        first_read(source, TASK, max_calls=0, **options)
    with pytest.raises(ConfigurationError):
        first_read(source, TASK, view="direct", backend=reader, focus_from=report)
    with pytest.raises(ConfigurationError):
        first_read(source, TASK, view="facts", backend=reader, focus_from={})
    assert reader.requests == []


@pytest.mark.parametrize("issue", ["body", "receipt", "task", "coverage", "cells", "facts", "plan"])
def test_tampered_direct_plan_or_audit_is_rejected(issue):
    text = INTRO + TABLE
    report = _direct(text, [], [])
    audit, plan = report["audit"], report["plan"]
    if issue == "body":
        # Also exercise the legacy audit path without a plan hash.
        del audit["plan_sha256"]
        plan["jobs"][0]["body"][0]["start"] = 1
    elif issue == "receipt":
        audit["jobs"].pop()
    elif issue == "task":
        audit["task_sha256"] = "0" * 64
    elif issue == "coverage":
        audit["coverage"]["processed_body_characters"] = 0
    elif issue == "cells":
        audit["cells"].clear()
    elif issue == "facts":
        plan["view"] = audit["view"] = "facts"
    else:
        plan["jobs"][0]["input_sha256"] = "0" * 64
    with pytest.raises(ConfigurationError):
        _focus(text, report)


def test_view_comparison_rejects_mixed_table_policies():
    native = _direct(TABLE, [])
    inline = first_read(TABLE, TASK, backend=Reader([]), table_policy="inline", view="facts")
    with pytest.raises(ValueError, match="table policy"):
        compare_views([native["audit"], inline["audit"]])


def test_cli_offline_focus_uses_only_one_document_and_one_strategy(tmp_path, capsys):
    text = INTRO + TABLE
    direct = tmp_path / "direct"
    _direct(text, [], [], output_dir=direct)
    task = tmp_path / "task.json"
    task.write_text(json.dumps(TASK), encoding="utf-8")
    source = tmp_path / "test.md"
    source.write_bytes(text.encode("utf-8"))
    args = ["first-read", "--task", str(task), "--check", "--view", "facts", "--numeric-focus-from",
            str(direct), "--input", str(source)]
    assert main([*args, "--output-dir", str(tmp_path / "valid")]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["network_calls"] == 0
    assert summary["planned_calls"] == summary["runs"][0]["skipped_by_focus"] == 1
    assert "initial-audit" not in json.dumps(summary)
    assert main([*args, "--strategy", "all", "--output-dir", str(tmp_path / "mixed")]) == 1
    other = tmp_path / "other.md"
    other.write_text("Other", encoding="utf-8")
    assert main([*args, str(other), "--output-dir", str(tmp_path / "multi")]) == 1
