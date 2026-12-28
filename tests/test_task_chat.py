import argparse
import json
from pathlib import Path

import pytest

from niceextract import task_chat
from niceextract.errors import ConfigurationError, TaskValidationError
from niceextract.pipeline import load_task
from niceextract.row_task import describe_rows
from niceextract.task_chat import needs_confirmation, prepare_task_chat
from niceextract.task_input import compile_task


FIELDS = ["设备名称", "温度"]


def test_only_fields_preview_never_exported_as_extraction_task(tmp_path):
    assert needs_confirmation(compile_task(columns=FIELDS))
    assert not needs_confirmation({"columns": FIELDS, "row_definition": "每台设备一行"})
    assert not needs_confirmation({"columns": FIELDS, "prompt_description": "记录启动温度"})
    draft = prepare_task_chat(FIELDS, tmp_path)
    assert draft["status"] == "pending"
    assert len(draft["preview"]["simulated_rows"]) == 2
    assert draft["preview"]["subject"] == "设备名称"
    assert "task_path" not in draft and not list(tmp_path.iterdir())
    saved = prepare_task_chat(FIELDS, tmp_path, confirm=draft["confirmation_token"])
    assert saved["status"] == "confirmed"
    path = tmp_path / "v0001" / "task.json"
    assert saved["task_path"] == str(path)
    task = load_task(path)
    assert not needs_confirmation(task)
    assert list(task.record_types) == FIELDS
    assert not task.input_materials.examples
    assert "示例1" not in path.read_text(encoding="utf-8")
    assert describe_rows(task)["subject_label_field"] == "设备名称"


def test_ambiguous_subject_requires_an_answer_before_confirmation(tmp_path):
    fields = ["作者名称", "机构名称", "年份"]
    draft = prepare_task_chat(fields, tmp_path)
    assert draft["status"] == "pending" and "confirmation_token" not in draft
    with pytest.raises(ConfigurationError, match="列名"):
        prepare_task_chat(fields, tmp_path, confirm="invalid")
    answers = iter(["确认", "不存在", "机构名称", "只保留第一作者所在的机构", "分行 按年份分开",
                    "收录 研究机构", "排除 资助方", "补充 按原文拼写", "确认"])
    saved = prepare_task_chat(fields, tmp_path, interactive=True, ask=lambda _: next(answers))
    task = load_task(saved["task_path"])
    assert describe_rows(task)["subject_label_field"] == "机构名称"
    assert task.input_materials.row_definition == "按年份分开"
    for text in ("只保留第一作者所在的机构", "按年份分开", "研究机构", "资助方", "按原文拼写"):
        assert text in task.description
    reused = prepare_task_chat(fields, tmp_path, interactive=True, ask=lambda _: pytest.fail("repeated prompt"))
    assert reused["status"] == "reused" and reused["task_path"] == saved["task_path"]
    assert reused["preview"] == saved["preview"]
    edited = prepare_task_chat(fields, tmp_path, edit=True)
    assert edited["status"] == "pending"
    assert edited["preview"] == saved["preview"]


def test_attribute_only_task_uses_source_owner_without_a_new_column(tmp_path):
    fields = ["价格"]
    answers = iter(["分行 每个季度单独记录", "确认"])
    saved = prepare_task_chat(fields, tmp_path, interactive=True, ask=lambda _: next(answers))
    task = load_task(saved["task_path"])
    assert describe_rows(task)["subject_label_field"] is None
    assert "每个季度单独记录" in task.description
    assert list(task.input_materials.field_list) == fields
    assert not needs_confirmation(task)


@pytest.mark.parametrize("changes", [
    {"subject": "温度"}, {"split_by": "按日期分开"},
    {"description": "只记录额定温度"}, {"include": "高温"}, {"exclude": "异常"},
    {"instructions": "保留型号"}, {"columns": {"设备名称": "设备代号", "温度": "环境温度"}},
])
def test_changed_scope_requires_fresh_confirmation(tmp_path, changes):
    original = prepare_task_chat(FIELDS, tmp_path)
    token = original["confirmation_token"]
    values = {"columns": FIELDS, "output_dir": tmp_path, **changes}
    with pytest.raises(ConfigurationError, match="确认码"):
        prepare_task_chat(**values, confirm=token)
    saved = prepare_task_chat(FIELDS, tmp_path, confirm=token)
    old = Path(saved["task_path"]).read_bytes()
    draft = prepare_task_chat(**values)
    assert draft["status"] == "pending"
    second = prepare_task_chat(**values, confirm=draft["confirmation_token"])
    assert second["version"] == "v0002"
    assert Path(saved["task_path"]).read_bytes() == old


def test_reordering_after_confirmation_respects_requested_order_without_prompt(tmp_path):
    args = {"interactive": True, "ask": lambda _: "确认"}
    saved = prepare_task_chat(FIELDS, tmp_path, include="仅主设备", **args)
    reordered = prepare_task_chat(FIELDS[::-1], tmp_path, interactive=True,
                                  ask=lambda _: pytest.fail("unneeded prompt"))
    assert reordered["status"] == "reused"
    assert list(load_task(saved["task_path"]).record_types) == FIELDS
    current = load_task(reordered["task_path"])
    assert list(current.record_types) == FIELDS[::-1]
    assert "仅主设备" in current.description
    assert prepare_task_chat(FIELDS[::-1], tmp_path)["task_path"] == reordered["task_path"]


def test_edit_without_fields_keeps_unchanged_answers_and_shows_changes(tmp_path):
    initial = prepare_task_chat(FIELDS, tmp_path, exclude="附件", include="全部设备",
                                interactive=True, ask=lambda _: "确认")
    prompts = []
    answers = iter(["收录 仅主设备", "确认"])

    def ask(prompt):
        prompts.append(prompt)
        return next(answers)

    changed = prepare_task_chat(output_dir=tmp_path, edit=True, interactive=True, ask=ask)
    assert "全部设备" in prompts[-1] and "仅主设备" in prompts[-1]
    assert "附件" in load_task(changed["task_path"]).description
    assert changed["task_path"] != initial["task_path"]
    assert prepare_task_chat(FIELDS, tmp_path)["task_path"] == changed["task_path"]
    draft = prepare_task_chat(FIELDS, tmp_path, split_by="按天分开")
    assert draft["preview"]["changes"]["分行"]["after"] == "按天分开"
    assert "仅主设备" in draft["preview"]["description"]


def test_cancel_and_interrupted_input_leave_no_task(tmp_path):
    assert prepare_task_chat(FIELDS, tmp_path, interactive=True, ask=lambda _: "取消")["status"] == "cancelled"

    def interrupted(_):
        raise EOFError

    assert prepare_task_chat(FIELDS, tmp_path, interactive=True, ask=interrupted)["status"] == "cancelled"
    assert not list(tmp_path.iterdir())


def test_manually_changed_file_cannot_be_reused(tmp_path):
    saved = prepare_task_chat(FIELDS, tmp_path, interactive=True, ask=lambda _: "确认")
    Path(saved["task_path"]).write_text('{"columns":["wrong"]}', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="不一致"):
        prepare_task_chat(FIELDS, tmp_path)


def test_cli_accepts_complete_task_preserving_user_field_definitions(tmp_path, capsys):
    source = tmp_path / "source.json"
    old = {"prompt_description": "Record opening prices.", "field_list": {"name": "Shop", "price": "Price"},
           "field_types": {"price": {"kind": "numeric", "role": "attribute"}}}
    source.write_text(json.dumps(old), encoding="utf-8")
    parser = argparse.ArgumentParser()
    task_chat.add_parser(parser.add_subparsers())
    args = ["task-chat", "--task", str(source), "--output-dir", str(tmp_path)]
    assert task_chat.run(parser.parse_args([*args, "--non-interactive"])) == 2
    pending = json.loads(capsys.readouterr().out)
    assert task_chat.run(parser.parse_args([*args, "--confirm", pending["confirmation_token"]])) == 0
    result = json.loads(capsys.readouterr().out)
    task = load_task(result["task_path"])
    assert task.input_materials.field_list == old["field_list"]
    assert task.field_types["price"].kind == "numeric"
    assert "Record opening prices." in task.description
    assert json.loads(source.read_text(encoding="utf-8")) == old


def test_invalid_fields_rejected_before_saving(tmp_path):
    with pytest.raises(TaskValidationError, match="distinct"):
        prepare_task_chat(["metric", "metric"], tmp_path)
    with pytest.raises(ConfigurationError, match="字段清单"):
        prepare_task_chat(FIELDS, tmp_path, subject="nonexistent")
    assert not list(tmp_path.iterdir())


def test_cli_import_reordered_fields_and_reopened_version_keep_original_inputs(tmp_path, monkeypatch, capsys):
    from niceextract import task_chat_questions

    monkeypatch.setattr(task_chat_questions, "suggest", lambda *a, **kw: pytest.fail("unexpected model call"))
    source = tmp_path / "prices.json"
    old = {"prompt_description": "Record opening prices.", "field_list": {"name": "Shop", "price": "Price"},
           "field_types": {"price": {"kind": "numeric", "role": "attribute"}},
           "examples": [{"text": "Shop A reported 13.",
                         "extractions": [{"field": "price", "value": "13", "quote": "13"}]}]}
    source.write_text(json.dumps(old), encoding="utf-8")
    parser = argparse.ArgumentParser()
    task_chat.add_parser(parser.add_subparsers())
    base = ["task-chat", "--output-dir", str(tmp_path)]
    with pytest.raises(SystemExit):
        parser.parse_args([*base, "--fields", "name", "price", "--task", str(source)])
    error = capsys.readouterr().err
    assert "--fields" in error and "--task" in error
    args = [*base, "--task", str(source)]
    assert task_chat.run(parser.parse_args([*args, "--non-interactive"])) == 2
    token = json.loads(capsys.readouterr().out)["confirmation_token"]
    assert task_chat.run(parser.parse_args([*args, "--confirm", token])) == 0
    first = json.loads(capsys.readouterr().out)
    for selection, order in [(["--fields", "name", "price"], ["name", "price"]),
                             (["--fields", "price", "name"], ["price", "name"]),
                             (["--task", first["task_path"]], ["name", "price"])]:
        args = [*base, "--non-interactive", "--model-id", "fake", *selection]
        assert task_chat.run(parser.parse_args(args)) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "reused"
        saved = load_task(result["task_path"])
        assert list(saved.record_types) == order
        assert saved.input_materials.field_list == old["field_list"]
        assert saved.field_types["price"].kind == "numeric"
        assert saved.input_materials.examples[0].text == old["examples"][0]["text"]
        assert saved.description == load_task(first["task_path"]).description
    edited = prepare_task_chat(output_dir=tmp_path, task=saved, include="published prices", edit=True)
    assert edited["preview"]["description"].count("分行要求为") == 1
    assert edited["preview"]["description"].count("标识对象") == 1
