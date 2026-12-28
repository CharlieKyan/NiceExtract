"""Run ordered project documents through the ordinary single-document extract CLI."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import sys
from tempfile import TemporaryDirectory

from .dataset_io import _read_json_object
from .diagnostics import RunTrace
from .envconfig import load_env_file
from .errors import ConfigurationError
from .output_names import article_names, article_title, batch_name, main_table, task_file_label


_FILES = {"task": "--task", "dataset_config": "--dataset-config",
          "final_dataset_config": "--final-dataset-config", "env_file": "--env-file"}
_LIMITS = {"max_model_calls", "max_analysis_calls", "pass_calls"}
_OPTIONS = {
    "model_id", "model", "base_url", "region", "adapter", "api_key_env", "max_attempts", "format_retries",
    "temperature", "max_output_tokens", "timeout", "read_timeout", "tls_mode", "structured_output",
    "max_concurrency", "observation_protocol", "max_chunk_chars", "max_split_depth", "chunking",
    "context", "neighbor_chars", "tables", "analysis_max_steps", "analysis_input_budget", "pass_mode", "pass_read_timeout",
    "pdf_backend", "pdf_method", "ocr_language", "progress", "share_recovery_budget", "retry_unsent",
} | _LIMITS


def _reserved_name(name):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def _keys(data, allowed, location):
    if not isinstance(data, dict):
        raise ConfigurationError(f"Expected a JSON object at {location}.")
    extra = data.keys() - allowed
    if extra:
        raise ConfigurationError(f"Unknown option at {location}: " + ", ".join(sorted(extra)))


def _path(base, value, name):
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{name} must be a nonempty path.")
    return (base / value).resolve()


def _file(base, value, name):
    path = _path(base, value, name)
    if not path.is_file():
        raise ConfigurationError(f"{name} is not a file: {path}")
    return path


def _load(project, trace):
    base = project.resolve().parent
    data = _read_json_object(project)
    _keys(data, {*_FILES, "table_name", "table_subject_file", "output_root", "options", "documents"}, "project")
    files = {k: _file(base, value, k) for k, value in data.items() if k in _FILES}
    if "task" not in files:
        raise ConfigurationError("A project requires a task file.")
    shared = [arg for key, path in files.items() for arg in (_FILES[key], str(path))]
    label = data.get("table_name", task_file_label(files["task"]))
    if not isinstance(label, str) or not label.strip():
        raise ConfigurationError("table_name must be a nonempty string.")
    if "table_name" in data:
        shared.extend(["--table-name", label])
    elif label.casefold() == "task":
        label = project.stem
    if "table_subject_file" in data:
        subject = _file(base, data["table_subject_file"], "table_subject_file").read_text(encoding="utf-8-sig").strip()
        if not subject:
            raise ConfigurationError("table_subject_file must describe a row.")
        shared.extend(["--table-subject", subject])
    options = data.get("options", {})
    _keys(options, _OPTIONS, "options")
    options = {"max_concurrency": 2, **options}
    for flag in ("share_recovery_budget", "retry_unsent"):
        enabled = options.pop(flag, False)
        if type(enabled) is not bool:
            raise ConfigurationError(f"{flag} must be a boolean.")
        if enabled:
            shared.append("--" + flag.replace("_", "-"))
    trace.add_env_secrets(os.environ, options.get("api_key_env"))
    if "env_file" in files:
        trace.add_env_secrets(load_env_file(files["env_file"]), options.get("api_key_env"))
    docs = data.get("documents")
    if not isinstance(docs, list) or not docs:
        raise ConfigurationError("documents must be a nonempty ordered array.")
    seen, jobs = {"project-run.json", "project-run.json.tmp", "index.html", "index.html.tmp"}, []
    for pos, entry in enumerate(docs, 1):
        _keys(entry, {"input", "id"} | _LIMITS, f"documents[{pos}]")
        name = entry.get("id")
        if "id" in entry:
            if (not isinstance(name, str) or not name.strip() or name.endswith((".", " "))
                    or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or _reserved_name(name)):
                raise ConfigurationError(f"Document {pos} requires a safe single-directory id.")
            if name.casefold() in seen:
                raise ConfigurationError(f"Duplicate or reserved document id: {name}")
            seen.add(name.casefold())
        source = _file(base, entry.get("input"), f"documents[{pos}].input")
        per_doc = {**options, **{k: v for k, v in entry.items() if k in _LIMITS}}
        for k, value in per_doc.items():
            if k in _LIMITS and (type(value) is not int or value < 0):
                raise ConfigurationError(f"{k} must be a nonnegative integer for {name}.")
            if type(value) not in (str, int, float):
                raise ConfigurationError(f"{k} must be a string or number for {name}.")
        jobs.append((name, source, per_doc))
    root = _path(base, data.get("output_root", "outputs"), "output_root")
    if root.exists() and not root.is_dir():
        raise ConfigurationError(f"output_root is not a directory: {root}")
    batch = root / batch_name([trace._mask_text(label)])
    titles = {src: trace._mask_text(article_title(src)) for _, src, _ in jobs}
    generated = iter(article_names((src for name, src, _ in jobs if name is None), titles=titles,
                                   parent=batch, child_names=["run"], reserved=seen))
    jobs = [(next(generated) if name is None else name, src, opts, titles[src]) for name, src, opts in jobs]
    return shared, jobs, batch, label


def run_project(path, *, passes, check, run_command, trace=None):
    """Preflight every input before dispatch, then execute each ordinary CLI command once."""
    from .result_index import write_result_index
    trace = trace or RunTrace(None)
    shared, jobs, batch, label = _load(Path(path), trace)
    rows, commands = [], []
    for name, source, options, title in jobs:
        destination = batch / name / "run"
        argv = ["extract", "--input", str(source), *shared, "--passes", str(passes)]
        selected = {k: v for k, v in options.items() if k != "pass_calls"}
        if passes > 1 and "pass_calls" in options:
            selected["pass_calls"] = options["pass_calls"]
        argv.extend(f"--{key.replace('_', '-')}={value}" for key, value in selected.items())
        output = io.StringIO()
        with TemporaryDirectory(prefix="niceextract-check-") as temp, redirect_stdout(output):
            try:
                code = run_command([*argv, "--check", "--output-dir", str(Path(temp) / "run")])
            except SystemExit as exc:
                raise ConfigurationError(f"Invalid extract options for document {name}.") from exc
        if code:
            print(trace._mask_text(f"Project preflight failed for {name}."), file=sys.stderr)
            return code
        plan = json.loads(output.getvalue())
        preparation = plan.get("field_preparation", {}).get("generation_reservations_upper_bound", 0)
        budgets = {"extraction": plan["execution"]["max_model_calls"] + preparation,
                   "analysis": plan.get("analysis", {}).get("max_analysis_calls", 0),
                   "additional_passes": plan.get("passes", {}).get("max_additional_calls", 0)}
        extraction_posts = plan.get("max_http_attempts_upper_bound")
        if extraction_posts is None:
            extraction_posts = budgets["extraction"] * plan["max_attempts"]
        bound = extraction_posts + budgets["analysis"] * plan["max_attempts"] + budgets["additional_passes"]
        if "recovery_budget" in plan:
            bound = plan["recovery_budget"]["combined_generation_limit"]
        rows.append({"id": name, "input": str(source), "article_title": title, "output_dir": str(destination),
                     "chunk_count": plan["chunk_count"], "generation_limits": budgets,
                     "model_post_limit": bound})
        if "recovery_budget" in plan:
            rows[-1]["recovery_budget"] = plan["recovery_budget"]
        if plan.get("retry_unsent"):
            rows[-1]["retry_unsent"] = True
        commands.append([*argv, "--output-dir", str(destination)])
    summary = {"mode": "local_check" if check else "project", "output_dir": str(batch),
               "model_post_limit": sum(r["model_post_limit"] for r in rows), "documents": rows}
    if check:
        print(json.dumps(trace._mask({**summary, "network_calls": 0}), ensure_ascii=False, indent=2))
        return 0
    batch.mkdir(parents=True, exist_ok=False)
    print(trace._mask_text(f"Project results: {batch}"), file=sys.stderr)

    def save():
        temporary = batch / "project-run.json.tmp"
        public = trace._mask(summary)
        temporary.write_text(json.dumps(public, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(batch / "project-run.json")
        write_result_index(batch, rows, table_label=label, trace=trace)

    save()
    for argv, report in zip(commands, rows):
        report["exit_code"] = run_command(argv)
        report.update(main_table(report["output_dir"], passes=passes > 1 or "--final-dataset-config" in shared))
        save()
        if report["exit_code"] == 130:
            return 130
    codes = {row["exit_code"] for row in rows}
    return next((code for code in (1, 2, 4, 3) if code in codes), max(codes))
