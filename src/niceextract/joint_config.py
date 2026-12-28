"""Validate and freeze field relationships independently of the research documents."""

import json
from pathlib import Path
import re

from .dataset_io import _read_json_object, load_dataset_options
from .errors import ConfigurationError
from .extract_project import _file, _keys, _reserved_name
from .pipeline import load_task

_LISTS = ("units", "shared", "context", "required", "header_partners", "comparisons")
_MAPS = ("partner_patterns", "excluded_uses", "permitted_uses")
_RULES = {"subject", "instructions", "partners", *_LISTS, *_MAPS}
_FILES = {"task", "dataset_config", "table_subject_file"}
_EDITABLE = ("instructions", "subject", "partners", "shared", "context", "required", "units")


def _strings(value, label):
    if (not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value)
            or len(set(value)) != len(value)):
        raise ConfigurationError(f"{label} requires a list of distinct nonempty strings.")
    return value


def validate_rules(table):
    fields = set(table["fields"])
    subject = table.get("subject")
    if not isinstance(subject, str) or subject not in fields or len(fields) < 2:
        raise ConfigurationError(f"{table['id']}: choose an existing subject and at least one attribute.")
    if not isinstance(table.get("instructions"), str) or not table["instructions"].strip():
        raise ConfigurationError("Describe what one row represents.")
    attributes = fields - {subject}
    for key in _LISTS:
        values = _strings(table.setdefault(key, []), key)
        if set(values) - attributes:
            raise ConfigurationError(f"{key} references a missing field or the subject column.")
    pairs = table.setdefault("partners", {})
    if (not isinstance(pairs, dict)
            or any(a not in attributes or not isinstance(b, str) or b not in attributes or a == b
                   for a, b in pairs.items()) or set(pairs) & set(pairs.values())):
        raise ConfigurationError("partners must map attributes to separate companion fields.")
    if set(table["header_partners"]) - pairs.keys():
        raise ConfigurationError("header_partners requires a partner mapping.")
    for key in _MAPS:
        rules = table.setdefault(key, {})
        if not isinstance(rules, dict) or rules.keys() - attributes:
            raise ConfigurationError(f"Invalid field in {key}.")
        for field, values in rules.items():
            for pattern in _strings(values, key):
                if key == "permitted_uses":
                    if pattern not in {"description", "setting", "model", "simulated", "measured", "unknown"}:
                        raise ConfigurationError("Unknown reading use.")
                    continue
                try:
                    rx = re.compile(pattern)
                except re.error:
                    raise ConfigurationError(f"Invalid {key} expression for {field}.") from None
                if key == "partner_patterns" and (field not in pairs or not rx.groups):
                    raise ConfigurationError("Partner patterns need a companion field and a capture group.")
    return table


def _table(base, entry):
    _keys(entry, {"id", "name", *_FILES, *_RULES}, "joint.tables[]")
    name = entry.get("id")
    if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,48}", name)
            or _reserved_name(name)):
        raise ConfigurationError("Use a short, safe, unique table id.")
    paths = {k: _file(base, entry[k], k) for k in _FILES if k in entry}
    if "task" not in paths:
        raise ConfigurationError("Each joint table requires a task file.")
    task = load_task(paths["task"])
    options = load_dataset_options(paths.get("dataset_config"))
    fields = {name: spec.description or name for name, spec in task.record_types.items()}
    label = entry.get("name", name)
    if not isinstance(label, str) or not label.strip():
        raise ConfigurationError("Each table needs a nonempty name.")
    table = {"id": name, "name": label, "fields": fields, "definition": task.description,
             "field_types": {k: v.model_dump(mode="json") for k, v in task.field_types.items()}}
    defaults = {"subject": options.get("subject_label_field"),
                "instructions": options.get("row_subject") or task.row_subject}
    if task.input_materials:
        defaults["instructions"] = defaults["instructions"] or task.input_materials.row_definition
        declared = [k for k, v in task.input_materials.field_types.items() if v.role == "subject"]
        if len(declared) > 1 or declared and defaults["subject"] not in (None, declared[0]):
            raise ConfigurationError("Choose one consistent subject column.")
        if declared:
            defaults["subject"] = declared[0]
        context = [k for k, v in task.input_materials.field_types.items() if v.role == "context"]
        if context:
            defaults["context"] = context
    if options.get("context_fields"):
        defaults["context"] = list(dict.fromkeys([*defaults.get("context", []), *options["context_fields"]]))
    if "table_subject_file" in paths:
        defaults["instructions"] = paths["table_subject_file"].read_text("utf-8-sig").strip()
    if defaults["subject"] and entry.get("subject", defaults["subject"]) != defaults["subject"]:
        raise ConfigurationError("Conflicting subject columns. Correct the table or its dataset configuration.")
    table.update({k: v for k, v in defaults.items() if v})
    table.update({k: entry[k] for k in entry if k in _RULES})
    return table


def load_tables(project: Path, *, draft=False):
    data = _read_json_object(project)
    if any(k in data for k in ("task", "dataset_config", "final_dataset_config", "table_subject_file")):
        raise ConfigurationError("Choose joint.tables or a single task, not both.")
    joint = data.get("joint")
    _keys(joint, {"tables"}, "joint")
    entries = joint.get("tables")
    if not isinstance(entries, list) or not entries:
        raise ConfigurationError("joint.tables must be a nonempty array.")
    tables = [_table(project.resolve().parent, item) for item in entries]
    if len({t["id"].casefold() for t in tables}) != len(tables):
        raise ConfigurationError("Duplicate table id.")
    return tables if draft else [validate_rules(t) for t in tables]


def prepare_project(project, destination, ask):
    """Only field definitions are sent. Explicit author choices always win."""
    tables = load_tables(project, draft=True)
    payload = [{k: t[k] for k in ("id", "name", "fields", "instructions", "subject") if k in t}
               for t in tables]
    prompt = (
        'Draft editable row rules using only the declared fields. Return JSON {"tables":[{"id":"...",'
        '"subject":"one column","instructions":"plain language: one row per ..., separate ..., share only '
        'with source proof, never confuse ...","partners":{"metric":"companion field"},'
        '"context":[],"shared":[],"required":[],"units":[]} ]}. Use the author language. '
        'All lists and partner keys/values must be exact field names other than the subject. '
        'Use empty arrays when inapplicable. No facts, examples or document content. Never invent columns.\n'
        + json.dumps(payload, ensure_ascii=False))
    reply = ask("prepare", prompt)
    proposed = reply.get("tables")
    if not isinstance(proposed, list) or len(proposed) != len(tables):
        raise ConfigurationError("Incomplete draft. No rules saved.")
    result = _read_json_object(project)
    for table, item, raw in zip(tables, proposed, result["joint"]["tables"], strict=True):
        _keys(item, {"id", *_EDITABLE}, "proposed rules")
        if item.get("id") != table["id"]:
            raise ConfigurationError("Draft table identities do not match.")
        merged = validate_rules({**item, **table})
        for key in _EDITABLE:
            raw[key] = merged[key]
        for key in _FILES:
            if key in raw:
                raw[key] = str((project.parent / raw[key]).resolve())
    for key in ("output_root", "env_file"):
        if key in result:
            result[key] = str((project.parent / result[key]).resolve())
    for doc in result.get("documents", []):
        if not isinstance(doc, dict) or not isinstance(doc.get("input"), str):
            raise ConfigurationError("Each project document needs an input path.")
        doc["input"] = str((project.parent / doc["input"]).resolve())
    with destination.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False)
