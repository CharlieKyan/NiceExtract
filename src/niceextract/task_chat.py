"""Offline-first task clarification. Only a confirmed version exposes a loadable task."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from .errors import ConfigurationError
from .json_validation import digest
from .models import TaskInputMaterials
from .row_task import describe_rows
from .task_input import needs_confirmation, resolve_task, task_from_json


_SCOPE = "只提取原文明示且能归属到具体对象的信息，缺失留空，保留原值和单位。"
_SPLIT = "不同对象分行，同一对象的不同实验或测量条件也分行。"
_COMMANDS = {"主体": "subject", "分行": "split_by", "收录": "include",
             "排除": "exclude", "补充": "instructions", "说明": "description"}


def _fingerprint(task) -> str:
    return digest({"task": task.model_dump(mode="json"), "order": list(task.record_types)})


def _draft(materials, choices):
    """Build the real task first, so the preview reflects its actual row policy."""
    subject = choices.get("subject")
    types = {key: spec.model_dump(mode="json") for key, spec in materials.field_types.items()}
    if subject:
        if subject not in materials.field_list:
            raise ConfigurationError("请选择字段清单中的一列作为主体。")
        for rule in types.values():
            if rule.get("role") == "subject":
                rule.pop("role")
        types.setdefault(subject, {"kind": "text"})["role"] = "subject"

    description = choices.get("description", materials.prompt_description)
    if "description" not in choices and materials.description_source == "default":
        description = _SCOPE
    split = choices.get("split_by") or materials.row_definition or _SPLIT
    parts = [description]
    for label, key in _COMMANDS.items():
        if key not in ("description", "subject", "split_by") and choices.get(key):
            parts.append(f"{label}要求为 {choices[key]}")
    payload = {
        "columns": materials.field_list,
        "prompt_description": "\n".join(parts),
        "field_types": types,
        "examples": [e.model_dump(mode="json") for e in materials.examples],
    }
    if materials.row_definition:
        payload["row_definition"] = split
    try:
        rows = describe_rows(payload)
    except ConfigurationError as exc:
        if not str(exc).startswith(("Which column identifies", "Add a subject column")):
            raise
        return None, {"fields": materials.field_list, "question": "每行要用哪一列标识对象？请输入列名。"}

    subject = rows["subject_label_field"]
    if subject:
        types.setdefault(subject, {"kind": "text"})["role"] = "subject"
        payload["row_definition"] = split
        parts.append(f"每行用「{subject}」标识对象。")
    # With an implicit source owner, describe_rows requires its default row definition.
    # Keep the user's refinement in the instructions in both cases.
    parts.append(f"分行要求为 {split}")
    payload["prompt_description"] = "\n".join(parts)
    describe_rows(payload)
    examples = []
    for i in (1, 2):
        row = {key: f"{key}示例{i}" for key in materials.field_list}
        if subject:
            row[subject] = "对象甲" if i == 1 else "对象乙"
        examples.append(row)
    return payload, {
        "fields": materials.field_list,
        "subject": subject,
        "split_by": split,
        "description": payload["prompt_description"],
        "simulated_rows": examples,
    }


def _preview(materials, choices, previous):
    payload, preview = _draft(materials, choices)
    if previous and payload:
        before = previous["preview"]
        changes = {}
        for key, label in (("fields", "字段及含义"), ("subject", "主体"),
                           ("split_by", "分行"), ("description", "抽取要求")):
            if before[key] != preview[key]:
                changes[label] = {"before": before[key], "after": preview[key]}
        old = previous["source"]
        new = materials.model_dump(mode="json")
        for key, label in (("field_types", "字段类型"), ("examples", "用户示例")):
            if old.get(key) != new.get(key):
                changes[label] = {"before": old.get(key), "after": new.get(key)}
        if changes:
            preview["changes"] = changes
    return payload, preview


def _prompt(preview):
    fields = "、".join(key if key == value else f"{key}（{value}）"
                      for key, value in preview["fields"].items())
    if "question" in preview:
        return f"字段有 {fields}\n{preview['question']} 输入“取消”退出。\n> "
    rows = "\n".join(json.dumps(row, ensure_ascii=False) for row in preview["simulated_rows"])
    owner = preview["subject"] or "以原文中的对象为准，不新增列"
    differences = "".join(f"{label}由 {pair['before']} 改为 {pair['after']}\n"
                          for label, pair in preview.get("changes", {}).items())
    return (f"{differences}字段有 {fields}\n每行对象用 {owner}\n{preview['description']}\n"
            f"以下两行仅模拟表格格式，不会写入抽取任务。\n{rows}\n"
            "输入“确认”保存或“取消”退出。直接输入新说明可替换任务说明，"
            "也可输入“主体 列名”“分行 规则”“收录 范围”“排除 范围”“补充 要求”。\n> ")


def _interact(materials, choices, previous, ask):
    while True:
        payload, preview = _preview(materials, choices, previous)
        try:
            answer = ask(_prompt(preview)).strip()
        except (EOFError, KeyboardInterrupt):
            return None, preview
        if answer.casefold() in ("取消", "cancel", "quit"):
            return None, preview
        if not answer:
            continue
        if answer.casefold() in ("确认", "confirm"):
            if payload:
                return payload, preview
            continue
        prefix, _, detail = answer.partition(" ")
        if "question" in preview or prefix == "主体":
            subject = detail.strip() if prefix == "主体" else answer
            if subject in materials.field_list:
                choices["subject"] = subject
            continue
        if prefix in _COMMANDS and detail.strip():
            choices[_COMMANDS[prefix]] = detail.strip()
        else:
            choices["description"] = answer


def _latest(root: Path):
    versions = [(int(p.name[1:]), p) for p in root.glob("v*")
                if p.is_dir() and p.name[1:].isascii() and p.name[1:].isdigit()]
    if not versions:
        return 0, None, None
    number, path = max(versions)
    record = json.loads((path / "confirmation.json").read_text(encoding="utf-8"))
    saved = task_from_json((path / "task.json").read_text(encoding="utf-8"))
    if (not isinstance(record, dict) or record.get("version") != path.name
            or record.get("task_digest") != _fingerprint(saved)
            or record.get("confirmation_digest") != digest({k: v for k, v in record.items()
                                                           if k != "confirmation_digest"})):
        raise ConfigurationError("已确认任务与确认记录不一致，请检查任务目录。")
    return number, record, saved


def _source_materials(task, columns, edit, previous, saved):
    if edit and previous and task is None and columns is None:
        return TaskInputMaterials.model_validate(previous["source"])
    source = resolve_task(task, columns=columns)
    materials = source.input_materials
    if materials is None:
        raise ConfigurationError("任务对话需要字段清单。自定义 record_types 任务可直接沿用原入口。")
    if source.field_types != materials.field_types:
        raise ConfigurationError("这份任务已有模型预判的字段类型。请用原始任务先运行 task-chat，再运行 prepare-task。")
    # Bare column names select the confirmed task, including imported definitions,
    # types and examples. The finished task also maps back to the original inputs
    # to avoid appending the same generated instructions to its description.
    if previous:
        original = previous["source"]
        fields = original["field_list"]
        names_only = isinstance(columns, (tuple, list)) and fields.keys() == materials.field_list.keys()
        if names_only or source == saved:
            ordered = {name: fields[name] for name in materials.field_list}
            return TaskInputMaterials.model_validate({**original, "field_list": ordered})
    return materials


def _question_context(materials, choices):
    description = choices.get("description", materials.prompt_description)
    parts = [description] if "description" in choices or materials.description_source == "user" else []
    declared = next((name for name, spec in materials.field_types.items() if spec.role == "subject"), None)
    answers = {"subject": declared, "split_by": materials.row_definition, **choices}
    for label, key in _COMMANDS.items():
        if key != "description" and answers.get(key):
            parts.append(f"{label}要求为 {answers[key]}")
    return "\n".join(parts)


def _save(root, record, payload):
    # Publish both files atomically. A concurrent writer cannot replace a completed version.
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp) / record["version"]
        folder.mkdir()
        for name, data in (("task", payload), ("confirmation", record)):
            (folder / f"{name}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        folder.rename(root / record["version"])


def prepare_task_chat(columns=None, output_dir="tasks", *, task=None, description=None,
                      subject=None, split_by=None, include=None, exclude=None, instructions=None,
                      confirm=None, interactive=False, ask=None, edit=False,
                      backend=None, model=None, env_file=None, base_url=None, api_key_env=None):
    """Preview, interactively confirm, or reuse a task. confirm is a preview token."""
    root = Path(output_dir)
    number, previous, saved = _latest(root)
    materials = _source_materials(task, columns, edit, previous, saved)
    choices = dict(description=description, subject=subject, split_by=split_by, include=include,
                   exclude=exclude, instructions=instructions)
    choices = {k: v for k, v in choices.items() if v is not None}
    if any(not isinstance(value, str) or not value.strip() for value in choices.values()):
        raise ConfigurationError("任务说明和修改内容需要是非空文本。")
    original = materials.model_dump(mode="json")
    # Keep the user's answers across batches, even if the next run supplies only names.
    if previous and (original == previous["source"] or columns is not None):
        inherited = previous["choices"].copy()
        if inherited.get("subject") not in materials.field_list:
            inherited.pop("subject", None)
        choices = {**inherited, **choices}
    payload, preview = _preview(materials, choices, previous)
    reuse = bool(previous and payload and not edit and confirm is None
                 and previous["scope"] == digest(payload))
    if reuse and list(previous["preview"]["fields"]) == list(preview["fields"]):
        return _result(root, previous, "reused")
    if backend is not None and model is not None:
        raise ConfigurationError("请选择 backend 或 model 中的一种。")
    if model is None and any(arg is not None for arg in (env_file, base_url, api_key_env)):
        raise ConfigurationError("提供连接配置时请指定模型 --model-id。")
    if (model is not None or backend is not None) and confirm is None and not reuse:
        from .task_chat_questions import answer_questions, suggest

        questions = suggest(materials.field_list, _question_context(materials, choices),
                            backend=backend, model=model, env_file=env_file, base_url=base_url,
                            api_key_env=api_key_env)
        if interactive:
            if not answer_questions(materials.field_list, questions, choices, ask or input):
                return {"status": "cancelled"}
        else:
            preview["optional_questions"] = questions
    if interactive and confirm is None and not reuse:
        payload, preview = _interact(materials, choices, previous, ask or input)
        if payload is None:
            return {"status": "cancelled"}
    if payload is None:
        if confirm is not None:
            raise ConfigurationError(preview["question"])
        return {"status": "pending", "preview": preview}
    task_digest = _fingerprint(resolve_task(payload))
    token = digest({"task": task_digest, "source": original, "previous": number})
    if confirm is not None and confirm != token:
        raise ConfigurationError("确认码无效或草案已更改，请重新查看草案。")
    if not interactive and confirm is None and not reuse:
        return {"status": "pending", "confirmation_token": token, "preview": preview}
    record = {"version": f"v{number + 1:04d}", "source": original, "choices": choices,
              "task_digest": task_digest, "scope": digest(payload), "preview": preview}
    record["confirmation_digest"] = digest(record)
    _save(root, record, payload)
    return _result(root, record, "reused" if reuse else "confirmed")


def _result(root, record, status):
    return {"status": status, "version": record["version"], "preview": record["preview"],
            "task_path": str(root / record["version"] / "task.json")}


def add_parser(subparsers):
    parser = subparsers.add_parser("task-chat", help="Preview, confirm and reuse tasks (offline by default)")
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--fields", nargs="+", help="Ordered column names")
    sources.add_argument("--task", type=Path, help="Existing simple task JSON")
    parser.add_argument("--output-dir", type=Path, default=Path("tasks"))
    parser.add_argument("--model-id", help="Opt in to one model request for clarification questions")
    parser.add_argument("--base-url")
    parser.add_argument("--api-key-env")
    parser.add_argument("--env-file", type=Path)
    for key in _COMMANDS.values():
        parser.add_argument("--" + key.replace("_", "-"))
    parser.add_argument("--edit", action="store_true", help="Reopen the last matching task")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--interactive", action="store_true", default=None)
    mode.add_argument("--non-interactive", action="store_false", dest="interactive")
    mode.add_argument("--confirm", metavar="TOKEN", help="Confirm the exact preview previously returned")
    return parser


def run(args) -> int:
    task = task_from_json(args.task.read_text(encoding="utf-8-sig")) if args.task else None
    result = prepare_task_chat(
        args.fields, args.output_dir, task=task, edit=args.edit, confirm=args.confirm,
        model=args.model_id, base_url=args.base_url, api_key_env=args.api_key_env, env_file=args.env_file,
        interactive=sys.stdin.isatty() if args.interactive is None else args.interactive,
        **{key: getattr(args, key) for key in _COMMANDS.values()},
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {"pending": 2, "cancelled": 1}.get(result["status"], 0)
