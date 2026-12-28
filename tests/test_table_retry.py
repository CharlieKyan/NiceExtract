"""A failed wide-table answer can be retried without repeating successful batches."""
import json

import pytest

from niceextract import BackendResponse, first_read
from niceextract.cli import main
from niceextract.errors import ConfigurationError


TEXT = "Context.\n\n|item|length|\n|---|---|\n|X|12|\n|Y|25|\n"
TASK = {"columns": ["item", "length"], "prompt_description": "Measure each item."}


class Reader:
    name = "synthetic"

    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []

    def generate(self, request):
        self.sent.append(request.chunk_id)
        if self.fail and request.chunk_id.endswith(".2"):
            return BackendResponse(text='{"records":[', finish_reason="length")
        return BackendResponse(text='{"records":[]}', finish_reason="stop")


def test_only_clipped_table_gets_more_output():
    first = Reader(True)
    old = first_read(TEXT, TASK, table_data_rows=1, backend=first)
    assert len(first.sent) == 3
    assert old["audit"]["jobs"][-1]["code"] == "truncated_response"
    options = dict(retry_tables_from=old, output_tokens=16384, table_data_rows=1)
    plan = first_read(TEXT, TASK, check=True, **options)["plan"]
    assert plan["planned_calls"] == 1
    assert plan["table_retry"]["selected"] == ["table-0001.2"]
    second = Reader()
    run = first_read(TEXT, TASK, backend=second, max_calls=1, **options)
    assert second.sent == ["table-0001.2"]
    assert run["audit"]["job_statuses"] == {"skipped_by_focus": 2, "check_empty": 1}
    assert old["audit"]["jobs"][-1]["code"] == "truncated_response"
    assert first_read(TEXT, TASK, check=True, table_data_rows=1, retry_tables_from=run)["plan"]["planned_calls"] == 0


@pytest.mark.parametrize("bad", ["other_file", "policy", "deleted", "both", "field", "no_rows"])
def test_unrelated_or_modified_input_cannot_schedule_a_call(bad):
    old = first_read(TEXT, TASK, table_data_rows=1, backend=Reader(True))
    backend = Reader()
    args = dict(retry_tables_from=old, table_data_rows=1, backend=backend)
    if bad == "policy":
        args["table_data_rows"] = 2
    if bad == "deleted":
        old["audit"]["jobs"].pop()
    if bad == "both":
        args["focus_from"] = old
    if bad == "no_rows":
        args.pop("table_data_rows")
    with pytest.raises(ConfigurationError):
        first_read(TEXT + "!" if bad == "other_file" else TEXT,
                   dict(TASK, columns=["item", "width"]) if bad == "field" else TASK, **args)
    assert not backend.sent


def test_cli_plan_does_not_embed_prior_run(tmp_path, capsys):
    task = tmp_path / "task.json"
    source = tmp_path / "text.md"
    task.write_text(json.dumps(TASK))
    source.write_bytes(TEXT.encode())
    first_read(TEXT, TASK, backend=Reader(True), output_dir=tmp_path / "a", table_data_rows=1)
    args = ["first-read", "--task", str(task), "--input", str(source), "--output-dir", str(tmp_path / "b"),
            "--table-data-rows", "1", "--check", "--retry-tables-from", str(tmp_path / "a")]
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["planned_calls"] == 1 and preview["network_calls"] == 0
    assert preview["runs"][0]["skipped_by_focus"] == 2
    assert "retry_tables_from" not in preview["limits"]


@pytest.mark.parametrize("second", ["<th>Q</th><th>R</th>", '<td colspan="2">3</td>'])
def test_repeated_headers_or_spanning_readings_do_not_create_a_guessed_column_index(second):
    table = ("<table><tr><th>X</th><th>P</th></tr><tr><td>A</td><td>1</td></tr>"
             f"<tr>{second}</tr><tr><td>B</td><td>2</td></tr></table>")

    class Check(Reader):
        def generate(self, request):
            assert json.loads(request.messages[1]["content"])["output_scope"]["column_index"] == []
            return super().generate(request)

    reader = Check()
    first_read(table, TASK, table_data_rows=10, backend=reader)
    assert len(reader.sent) == 1
