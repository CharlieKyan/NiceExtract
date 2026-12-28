"""Reading controls exercised on synthetic Markdown, with no network access."""
import json

import pytest

from niceextract import BackendResponse, first_read, numeric_focus, review_descriptions
from niceextract.cli import main
from niceextract.errors import ConfigurationError


TASK = {"columns": ["device", "signal"], "prompt_description": "Collect signal descriptions per device."}
TEXT = "Blue signal strong."
TABLE = "|device|signal|\r\n|---|---|\r\n|Gamma|low|\r\n"
SHEET = "# 1 Experiment\r\n\r\n" + TEXT + "\r\n\r\n" + TABLE
FACT = {"field": None, "subject": "Blue", "property": "signal", "value": "strong", "quotes": [TEXT],
        "direction": "", "comparison": False, "comparators": [], "conditions": ""}
RECORD = {"record_type": "signal", "values": {"value": "strong", "entity": "Blue", "conditions": None, "unit": None},
          "quotes": {"value": TEXT, "entity": TEXT, "conditions": "", "unit": ""}}


class Reader:
    name = "mock-service"

    def __init__(self, *answers):
        self.requests = []
        self.answers = iter(answers)

    def generate(self, request):
        self.requests.append(request)
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        return BackendResponse(text=json.dumps(answer), finish_reason="stop")


@pytest.mark.parametrize("strategy", ["original", "chapter", "chapter-batch"])
def test_split_uses_identical_table_requests_and_owns_each_character_once(strategy):
    reference = Reader({"records": []}, {"records": []})
    first_read(SHEET, TASK, backend=reference)
    backend = Reader({"records": []}, {"records": []})
    plan = first_read(SHEET, TASK, backend=backend, strategy=strategy, table_policy="separate")["plan"]
    table, = [r for r in backend.requests if r.chunk_id == "table-0001"]
    assert table == reference.requests[1]
    assert len(backend.requests) == 2
    owners = [i for job in plan["jobs"] for s in job["body"] for i in range(s["start"], s["end"])]
    assert sorted(owners) == list(range(len(SHEET)))
    inline = first_read(SHEET, TASK, strategy=strategy, table_policy="inline", check=True)["plan"]
    assert all(not j["chunk_id"].startswith("table-") for j in inline["jobs"])


def test_table_context_cannot_become_a_second_chapter_answer():
    misplaced = dict(RECORD, values={**RECORD["values"], "value": "low"},
                     quotes={**RECORD["quotes"], "value": "|Gamma|low|"})
    backend = Reader({"records": []}, {"records": [misplaced, RECORD]})
    report = first_read(SHEET, TASK, backend=backend, strategy="chapter", table_policy="separate")
    assert json.loads(backend.requests[1].messages[1]["content"])["source"] == SHEET
    assert [r["value_span"]["start"] for r in report["audit"]["records"]] == [SHEET.index("strong")]
    assert report["audit"]["cross_batch"][0]["owners"] == ["table-0001"]


def test_dense_separate_table_never_becomes_the_prose_excerpt():
    text = SHEET + "|Delta|low|\r\n" * 35 + "\r\n\r\n# 2 Notes\r\n\r\nMore."
    plan = first_read(text, TASK, table_policy="separate", strategy="chapter-batch",
                      output_tokens=512, check=True)["plan"]
    assert plan["coverage"]["uncovered"] == []
    for job in plan["jobs"]:
        content = "".join(text[s["start"]:s["end"]] for s in job["body"])
        assert content.strip()
        if job["chunk_id"].startswith("chapter"):
            assert "Delta" not in content
            assert not job["table_rows"]


def test_damaged_table_is_separate_from_description_evidence():
    broken = "<table><tr><td>α</td><td>β</td></tr><tr><td>γ</td></tr></table>"
    plan = review_descriptions(broken, TASK, check=True)["plan"]
    assert plan["discovery_calls"] == 0
    assert plan["excluded_tables"][0]["id"] == "fallback-0001"
    plan = first_read(broken, TASK, table_policy="separate", strategy="chapter", check=True)["plan"]
    assert [j["chunk_id"] for j in plan["jobs"]] == ["fallback-0001"]


def test_loss_of_observations_blocks_numeric_focus_even_for_legacy_evidence():
    report = first_read(TEXT, TASK, backend=Reader({"records": [RECORD]}))
    assert report["audit"]["records"]
    report["audit"]["records"].clear()
    with pytest.raises(ConfigurationError):
        numeric_focus(TEXT, report["plan"], report["audit"])
    report["audit"].pop("evidence_sha256")
    with pytest.raises(ConfigurationError):
        numeric_focus(TEXT, report["plan"], report["audit"])


def test_new_description_can_stay_unassigned_without_entering_a_dataset(tmp_path):
    review = {"id": "discover-0001.1", "field": None, "decision": "supported", "property": "signal",
              "reason": "No precise target selected.", "quotes": [TEXT]}
    reader = Reader({"facts": [FACT]}, {"reviews": [review]})
    report = review_descriptions(SHEET, TASK, backend=reader, output_dir=tmp_path)
    assert report["counts"] == {"unassigned": 1}
    assert report["attempts"] == 2
    assert "field" not in json.loads(reader.requests[1].messages[1]["content"])["candidates"][0]
    assert all("Gamma" not in r.messages[1]["content"] for r in reader.requests)
    assert not (tmp_path / "dataset.json").exists()
    assert json.loads((tmp_path / "manifest.json").read_text())["status"] == "needs_check"


def test_review_failure_retains_claims_and_masks_adapter_errors(tmp_path):
    reader = Reader({"facts": [FACT]}, RuntimeError("unsafe-echo"))
    report = review_descriptions(TEXT, TASK, backend=reader, output_dir=tmp_path)
    assert report["counts"] == {"needs_review": 1}
    assert report["status"] == "partial_execution"
    assert report["claims"][0]["error"] == "adapter_error"
    assert not any(b"unsafe-echo" in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())


def test_prior_identity_and_upstream_failure_are_checked():
    prior = first_read(TEXT, TASK, view="descriptions", backend=Reader({"records": [RECORD]}))
    plan = review_descriptions(TEXT, TASK, check=True, prior=prior)["plan"]
    assert plan["review_calls"] == 1
    assert plan["prior_status"] == "complete" and plan["prior_failures"] == []
    prior["result"]["candidates"][0]["fields"]["value"]["value"] = "unrelated"
    with pytest.raises(ConfigurationError):
        review_descriptions(TEXT, TASK, check=True, prior=prior)
    failed = first_read(TEXT, TASK, view="descriptions", backend=Reader({"invalid": 1}))
    report = review_descriptions(TEXT, TASK, prior=failed, backend=Reader())
    assert report["attempts"] == 0 and report["status"] == "partial_execution"


@pytest.mark.parametrize("command", ["first-read", "review-descriptions"])
def test_cli_previews_without_credentials(tmp_path, command, capsys):
    task = tmp_path / "task.json"
    task.write_text(json.dumps(TASK))
    source = tmp_path / "example.md"
    source.write_bytes(SHEET.encode())
    args = [command, "--input", str(source), "--task", str(task), "--output-dir", str(tmp_path / "out"),
            "--env-file", str(tmp_path / "absent"), "--check"]
    if command == "first-read":
        args.extend(["--strategy", "all", "--table-policy", "separate"])
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["network_calls"] == 0
    if command == "first-read":
        assert preview["limits"]["table_policy"] == "separate" and preview["planned_calls"] == 6
    else:
        assert preview["plan"]["discovery_calls"] == 1 and preview["plan"]["review_calls"] is None
