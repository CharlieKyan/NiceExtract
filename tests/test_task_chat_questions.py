import argparse
import json

import pytest

from niceextract import task_chat
from niceextract.backends import ReplayBackend
from niceextract.errors import BackendError, ConfigurationError, TaskValidationError
from niceextract.models import BackendResponse, GenerationOptions
from niceextract.pipeline import load_task
from niceextract.task_chat import prepare_task_chat


FIELDS = ["装置", "温度"]
SUBJECT = {"target": "subject", "priority": 1, "question": "用哪列识别设备？", "suggestion": "装置"}
SPLIT = {"target": "split_by", "priority": 2, "question": "不同日期要不要分开？", "suggestion": "分日期记录"}
EXCLUDE = {"target": "exclude", "priority": 3, "question": "要排除什么？", "suggestion": "试运行"}


def test_only_user_confirmed_choices_enter_task_and_no_repeat_call(tmp_path):
    prompts = []
    answers = iter(["采用", "改为每周一行", "跳过", "确认"])

    def ask(prompt):
        prompts.append(prompt)
        return next(answers)

    backend = ReplayBackend([{"questions": [SPLIT, EXCLUDE, SUBJECT]}])
    result = prepare_task_chat(FIELDS, tmp_path, backend=backend, ask=ask, interactive=True)
    assert result["status"] == "confirmed"
    assert SUBJECT["question"] in prompts[0]
    assert SPLIT["question"] in prompts[1]
    task = load_task(result["task_path"])
    assert list(task.record_types) == FIELDS and task.field_types["装置"].role == "subject"
    assert "改为每周一行" in task.description
    assert "分日期记录" not in task.description and "试运行" not in task.description
    assert prepare_task_chat(FIELDS, tmp_path, backend=backend)["status"] == "reused"
    assert prepare_task_chat(FIELDS[::-1], tmp_path, backend=backend)["status"] == "reused"


def test_model_only_gets_user_fields_and_description_not_labelled_examples(tmp_path):
    source = {"columns": FIELDS, "prompt_description": "只用出厂温度", "examples": [
        {"text": "私人示例为 13。", "extractions": [{"field": "温度", "value": "13", "quote": "13"}]}]}
    requests = []

    class Capture:
        def generate(self, request):
            requests.append(request)
            return BackendResponse(text=json.dumps({"questions": [EXCLUDE]}))

    draft = prepare_task_chat(task=source, output_dir=tmp_path, backend=Capture())
    assert draft["status"] == "pending" and not list(tmp_path.iterdir())
    assert draft["preview"]["optional_questions"] == [EXCLUDE]
    assert len(requests) == 1 and "私人示例" not in str(requests[0].messages)
    assert json.loads(requests[0].messages[-1]["content"]) == {
        "fields": {"装置": "装置", "温度": "温度"}, "description": "只用出厂温度"}
    confirmed = prepare_task_chat(task=source, output_dir=tmp_path, backend=Capture(),
                                 confirm=draft["confirmation_token"])
    assert len(requests) == 1
    saved = load_task(confirmed["task_path"])
    assert "试运行" not in saved.description
    assert saved.input_materials.examples[0].text == "私人示例为 13。"


def test_model_sees_existing_user_rules_before_asking(tmp_path):
    requests = []

    class Capture:
        def generate(self, request):
            requests.append(json.loads(request.messages[-1]["content"]))
            return BackendResponse(text='{"questions":[]}')

    source = {"columns": FIELDS, "row_definition": "按周分开", "prompt_description": "只用出厂温度",
              "field_types": {"装置": {"kind": "text", "role": "subject"}}}
    prepare_task_chat(task=source, output_dir=tmp_path, include="设备读数", exclude="校准", backend=Capture())
    assert len(requests) == 1
    for rule in ("只用出厂温度", "主体要求为 装置", "按周分开", "设备读数", "校准"):
        assert rule in requests[0]["description"]


def test_prepared_model_types_are_not_silently_lost(tmp_path):
    from niceextract.field_planning import prepare_types
    from niceextract.task_input import compile_task

    plan = {"field_types": {"装置": {"kind": "text"}, "温度": {"kind": "numeric"}}}
    prepared = prepare_types(compile_task(columns=FIELDS), ReplayBackend([plan]))
    with pytest.raises(ConfigurationError, match="task-chat.*prepare-task"):
        prepare_task_chat(task=prepared, output_dir=tmp_path, backend=ReplayBackend([]))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("bad", [
    "not json", '{"questions":[], "questions":[]}', {"questions": [], "columns": ["other"]},
    {"questions": [SUBJECT, SUBJECT]}, {"questions": [dict(SUBJECT, suggestion="outside")]},
    {"questions": [dict(SPLIT, priority=True)]}, {"questions": [dict(EXCLUDE, question="")]},
    {"questions": [dict(EXCLUDE, target="columns")]},
])
def test_invalid_model_response_cannot_modify_task(tmp_path, bad):
    with pytest.raises(TaskValidationError, match="格式"):
        prepare_task_chat(FIELDS, tmp_path, backend=ReplayBackend([bad]))
    assert not list(tmp_path.iterdir())


def test_subject_must_be_a_column_even_if_an_explanation_includes_the_column_name(tmp_path):
    fields = ["仪器名称", "运行状态", "电量"]
    explanation = dict(SUBJECT, suggestion="使用仪器名称标识每台仪器")
    backend = ReplayBackend([{"questions": [SPLIT, explanation]}])
    with pytest.raises(TaskValidationError, match="已有列名"):
        prepare_task_chat(fields, tmp_path, backend=backend, interactive=True,
                          ask=lambda _: pytest.fail("No suggestions may appear before full validation"))
    assert not list(tmp_path.iterdir())
    column = dict(SUBJECT, suggestion="仪器名称")
    rule = dict(EXCLUDE, target="instructions", question="如何记电量？", suggestion="保留原值和单位")
    draft = prepare_task_chat(fields, tmp_path, backend=ReplayBackend([{"questions": [column, SPLIT, rule]}]))
    assert draft["status"] == "pending"
    assert draft["preview"]["optional_questions"] == [column, SPLIT, rule]
    assert not list(tmp_path.iterdir())


def test_declined_model_questions_never_publish_task(tmp_path):
    result = prepare_task_chat(FIELDS, tmp_path, backend=ReplayBackend([{"questions": [SUBJECT]}]),
                               interactive=True, ask=lambda _: "取消")
    assert result["status"] == "cancelled" and not list(tmp_path.iterdir())


def test_provider_errors_are_redacted(tmp_path):
    class Broken:
        def generate(self, request):
            raise BackendError("synthetic-secret")

    with pytest.raises(ConfigurationError, match="请求失败") as error:
        prepare_task_chat(FIELDS, tmp_path, backend=Broken())
    assert "synthetic-secret" not in str(error.value)


def test_direct_backend_credential_cannot_enter_prompt_or_question(tmp_path):
    class Echo:
        _api_key = "test-only-injected-credential"
        calls = 0

        def generate(self, request):
            self.calls += 1
            response = {"questions": [dict(SPLIT, suggestion=self._api_key)]}
            return BackendResponse(text=json.dumps(response))

    backend = Echo()
    with pytest.raises(ConfigurationError, match="凭据"):
        prepare_task_chat(FIELDS, tmp_path, description=backend._api_key, backend=backend)
    assert backend.calls == 0
    with pytest.raises(TaskValidationError, match="格式") as error:
        prepare_task_chat(FIELDS, tmp_path, backend=backend)
    assert backend.calls == 1 and backend._api_key not in str(error.value)
    assert not list(tmp_path.iterdir())


def test_cli_model_selection_is_single_attempt_and_skips_confirmed_task(tmp_path, monkeypatch, capsys):
    from niceextract import task_chat_questions

    calls = []

    def select(model, **kwargs):
        calls.append(model)
        assert kwargs["model_options"] == {"max_attempts": 1} and kwargs["format_retries"] == 0
        return ReplayBackend([{"questions": [SUBJECT]}]), GenerationOptions()

    monkeypatch.setattr(task_chat_questions, "_selected_backend", select)
    parser = argparse.ArgumentParser()
    task_chat.add_parser(parser.add_subparsers())
    args = ["task-chat", "--fields", *FIELDS, "--output-dir", str(tmp_path), "--model-id", "fake"]
    assert task_chat.run(parser.parse_args([*args, "--non-interactive"])) == 2
    token = json.loads(capsys.readouterr().out)["confirmation_token"]
    assert task_chat.run(parser.parse_args([*args, "--confirm", token])) == 0
    assert task_chat.run(parser.parse_args([*args, "--non-interactive"])) == 0
    assert calls == ["fake"]
