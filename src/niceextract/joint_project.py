"""Opt-in, per-paper joint extraction. Handles no observation-only checkpoints."""

from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from .dataset_io import _read_json_object
from .envconfig import load_env_file
from .errors import BackendError, ConfigurationError, InvalidResponseError
from .execution import digest
from .extract_project import _file, _keys, _path, _reserved_name
from .joint_config import load_tables, prepare_project
from .joint_delivery import deliver, delivery_issues
from .joint_export import write_dataset, write_index
from .joint_reader import read_document, read_plan
from .json_validation import load_json
from .models import ExtractionRequest
from .parallel_runtime import generate
from .providers import resolve_model_config, resolve_model_credentials
from .registry import default_registry


_LIMITS = ("max_model_calls", "max_analysis_calls", "pass_calls")
_OPTIONS = {"model_id", "max_attempts", "read_timeout", "temperature", "max_output_tokens", "base_url",
            "api_key_env", "timeout", "tls_mode", *_LIMITS}


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


class Calls:
    """Each response is tied to its exact input. Never resend an unanswered request."""

    def __init__(self, folder, backend, config, trace, limit, identity):
        self.folder = folder
        self.folder.mkdir(exist_ok=True)
        self.backend, self.config, self.trace = backend, config, trace
        self.limit = limit
        self.identity = identity
        self.count = 0
        self.usage = Counter()
        self.ledger = folder / "reserved.lock"
        self.high_water = 0
        if self.ledger.exists():
            book = _read_json_object(self.ledger)
            self.high_water = book.get("count")
            if (book.get("identity") != identity or type(self.high_water) is not int
                    or not 0 <= self.high_water <= limit):
                raise ConfigurationError("Invalid joint call counter.")
        else:
            with self.ledger.open("x", encoding="utf-8") as handle:
                json.dump({"identity": identity, "count": 0}, handle)
        existing = sorted(p.name for p in folder.glob("*.json") if p != self.ledger)
        if existing != [f"{n:05}.json" for n in range(1, self.high_water + 1)]:
            raise ConfigurationError("Missing or extra joint receipt. No automatic resubmission.")

    def __call__(self, stage, prompt):
        if self.count >= self.limit:
            raise ConfigurationError("Joint generation budget exhausted.")
        self.count += 1
        path = self.folder / f"{self.count:05}.json"
        key = digest([self.identity, stage, prompt])
        if self.count <= self.high_water:
            if path.is_symlink() or not path.is_file():
                raise ConfigurationError("Missing joint receipt. No automatic resubmission.")
            row = _read_json_object(path)
            if row.get("key") != key or row.get("status") not in {"received", "invalid"}:
                raise ConfigurationError("Unconfirmed or mismatched joint call. No automatic resubmission.")
            if row.get("checksum") != digest([key, row.get("text")]):
                raise ConfigurationError("Joint receipt changed after recording.")
        else:
            row = {"stage": stage, "key": key, "status": "pending"}
            request = ExtractionRequest(chunk_id=f"joint-{self.count:05}-{stage}",
                messages=[{"role": "system", "content": "Read scientific sources. Return one JSON object only."},
                          {"role": "user", "content": prompt}], generation=self.config.generation)
            with path.open("x", encoding="utf-8") as handle:
                json.dump(row, handle)
            _save(self.ledger, {"identity": self.identity, "count": self.count})
            self.high_water = self.count
            try:
                answer = generate(self.backend, request)
            except BackendError as exc:
                row.update(status="not_sent" if exc.confirmed_not_sent else "unknown", code=exc.code)
                _save(path, row)
                raise
            text = self.trace._mask_text(answer.text)
            row.update(status="received", text=text, checksum=digest([key, text]), usage=answer.usage,
                       elapsed_seconds=answer.elapsed_seconds, finish_reason=answer.finish_reason,
                       model=self.trace._mask_text(answer.model or self.config.model))
            _save(path, row)
        self.usage.update(row.get("usage", {}))
        try:
            value = load_json(row["text"])
            if row.get("finish_reason") not in (None, "stop", "completed") or not isinstance(value, dict):
                raise ValueError("Incomplete response.")
            return value
        except (ValueError, RecursionError):
            row["status"] = "invalid"
            _save(path, row)
            raise InvalidResponseError("Invalid or incomplete joint JSON response.") from None


def _connection(project, data, trace, *, offline):
    options = data.get("options", {})
    _keys(options, _OPTIONS, "options")
    env = os.environ
    if data.get("env_file") is not None and not offline:
        env = load_env_file(_file(project.parent, data["env_file"], "env_file"))
    trace.add_env_secrets(env, options.get("api_key_env"))
    overrides = {k: v for k, v in options.items() if k not in {*_LIMITS, "model_id", "temperature", "max_output_tokens"}}
    overrides["generation"] = {k: options[k] for k in ("temperature", "max_output_tokens") if k in options}
    config = resolve_model_config(options.get("model_id"), environment=env, overrides=overrides)
    if config.max_attempts != 1 or config.structured_output != "json_object":
        raise ConfigurationError("Joint mode requires a JSON-object model with max_attempts=1.")
    return config, env


def _backend(registry, config, env, trace):
    key = resolve_model_credentials(config, env)
    trace.add_secrets(key)
    return (registry or default_registry()).create(config.adapter, config=config, api_key=key, trace=None)


def prepare_joint(project, directory, registry, trace):
    project = project.resolve()
    raw = _read_json_object(project)
    load_tables(project, draft=True)
    config, env = _connection(project, raw, trace, offline=False)
    backend = _backend(registry, config, env, trace)
    directory.mkdir(parents=True, exist_ok=False)
    calls = Calls(directory / "calls", backend, config, trace, 1, "joint-prepare-v1")
    prepare_project(project, directory / "project.json", calls)
    print(trace._mask_text(f"Prepared {directory / 'project.json'}; one task-only request."))
    return 0


def _preflight(path, raw, tables, passes, config):
    _keys(raw, {"joint", "env_file", "table_name", "output_root", "options", "documents"}, "project")
    if passes not in (1, 2):
        raise ConfigurationError("Joint extraction supports at most one extra reading pass.")
    if not isinstance(raw.get("documents"), list) or not raw["documents"]:
        raise ConfigurationError("Supply a nonempty documents array.")
    rows, seen = [], set()
    for pos, doc in enumerate(raw["documents"], 1):
        _keys(doc, {"input", "id", *_LIMITS}, "documents[]")
        label = doc.get("id", f"{pos:02d}")
        if (not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,64}", label)
                or _reserved_name(label) or label.casefold() in seen):
            raise ConfigurationError("Document ids must be distinct safe directory names.")
        seen.add(label.casefold())
        source = _file(path.parent, doc.get("input"), "input")
        if source.suffix.lower() not in {".md", ".txt", ".markdown"}:
            raise ConfigurationError("Joint projects read original UTF-8 text or Markdown.")
        text = source.read_bytes().decode("utf-8-sig")
        limits = {k: doc.get(k, raw["options"].get(k, 0)) for k in _LIMITS}
        if any(type(v) is not int or v < 0 for v in limits.values()) or not limits["max_model_calls"]:
            raise ConfigurationError("Set a positive max_model_calls and nonnegative verification limits.")
        if passes == 1:
            limits["pass_calls"] = 0
        plan = read_plan(text, limits["max_model_calls"])
        identity = digest(["joint-v1", label, str(source), sha256(text.encode()).hexdigest(),
                           config.model_dump(mode="json"), tables, limits])
        rows.append({"id": label, "input": str(source), "identity": identity,
                     "source_sha256": sha256(text.encode()).hexdigest(), "limits": limits,
                     "model_post_limit": sum(limits.values()), "reading_plan": plan, "status": "等待执行"})
    return rows


def _publish(root, row, result, text, tables):
    folder = root / row["id"]
    final = folder / "tables"
    with TemporaryDirectory(dir=folder, prefix=".joint-") as temp:
        stage = Path(temp)
        _build_views(stage, row, result, text, tables)
        if final.exists():
            expected = {p.relative_to(stage): p.read_bytes() for p in stage.rglob("*") if p.is_file()}
            actual = {p.relative_to(final): p.read_bytes() for p in final.rglob("*") if p.is_file()}
            if expected != actual:
                raise ConfigurationError("Cached table results differ. No existing output was replaced.")
        else:
            # Publish all tables and both projections at once.
            stage.rename(final)


def _build_views(root, row, result, text, tables):
    row["outputs"] = []
    for table in tables:
        control, joint = deliver(text, result, table)
        folder = Path(table["id"])
        for group, data in (("legacy", control), ("dataset", joint)):
            data["document_id"] = row["id"]
            write_dataset(data, root / folder / group)
        row["outputs"].append({"name": table["name"], "id": table["id"],
            "path": (Path(row["id"]) / "tables" / folder / "dataset").as_posix(), "partial": result["partial"]})


def run_joint(project, raw, *, passes, check, registry, trace, resume=None):
    project = project.resolve()
    tables = load_tables(project)
    config, env = _connection(project, raw, trace, offline=check)
    rows = _preflight(project, raw, tables, passes, config)
    root = _path(project.parent, raw.get("output_root", "outputs"), "output_root")
    batch = root / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-joint-" + uuid4().hex[:8])
    summary = {"mode": "joint-v1", "tables": [t["id"] for t in tables], "output_dir": str(batch),
               "model_post_limit": sum(r["model_post_limit"] for r in rows), "documents": rows}
    if resume:
        prior = _read_json_object(resume / "project-run.json")
        frozen = prior.get("documents")
        if (prior.get("mode") != "joint-v1" or Path(prior.get("output_dir", "")).resolve() != resume.resolve()
                or not isinstance(frozen, list) or len(frozen) != len(rows)
                or any(not isinstance(old, dict) or any(old.get(k) != fresh[k] for k in fresh if k != "status")
                       for old, fresh in zip(frozen, rows, strict=True))):
            raise ConfigurationError("Joint checkpoint requires the same project, source, settings and model.")
        batch = resume.resolve()
        summary["output_dir"] = str(batch)
    if check:
        print(json.dumps(trace._mask({**summary, "network_calls": 0}), ensure_ascii=False, indent=2))
        return 0
    backend = _backend(registry, config, env, trace)
    if resume:
        for row, old in zip(rows, frozen, strict=True):
            folder = batch / row["id"]
            if folder.is_symlink() or (folder / "calls").is_symlink():
                raise ConfigurationError("Invalid checkpoint directory.")
            if old.get("status") not in ("等待执行", "执行中", "中断", "部分完成", "完成"):
                raise ConfigurationError("Invalid checkpoint status.")
            if old.get("status") != "等待执行":
                lock = folder / "calls" / "reserved.lock"
                if not lock.is_file() or lock.is_symlink():
                    raise ConfigurationError("Missing joint call ledger. No automatic resubmission.")
                receipts = Calls(folder / "calls", None, config, trace, row["model_post_limit"], row["identity"])
                if receipts.high_water < old.get("calls", 0):
                    raise ConfigurationError("Missing previously reserved calls.")
                row.update(status=old["status"], elapsed_seconds=old.get("elapsed_seconds", 0),
                           calls=receipts.high_water)
            if old.get("status") in ("部分完成", "完成"):
                if not (folder / "joint.json").is_file():
                    raise ConfigurationError("Missing completed joint record.")
                if not all((folder / "tables" / t["id"] / "dataset" / "dataset.json").is_file() for t in tables):
                    raise ConfigurationError("Missing completed joint table.")
                row.update({k: old[k] for k in ("status", "usage", "calls", "elapsed_seconds")})
                row["outputs"] = [{"name": t["name"], "id": t["id"],
                                   "path": f'{row["id"]}/tables/{t["id"]}/dataset',
                                   "partial": row["status"] == "部分完成"} for t in tables]
    else:
        batch.mkdir(parents=True, exist_ok=False)
        _save(batch / "tables.json", tables)
    print(trace._mask_text(f"Project results: {batch}"), file=sys.stderr)

    def save():
        public = trace._mask(summary)
        _save(batch / "project-run.json", public)
        write_index(batch, public)

    save()
    for row in rows:
        if row["status"] in ("完成", "部分完成"):
            continue
        folder = batch / row["id"]
        folder.mkdir(exist_ok=True)
        text = Path(row["input"]).read_bytes().decode("utf-8-sig")
        if sha256(text.encode()).hexdigest() != row["source_sha256"]:
            raise ConfigurationError("Source changed after preflight.")
        calls = Calls(folder / "calls", backend, config, trace, row["model_post_limit"], row["identity"])
        start = monotonic()
        row["status"] = "执行中"
        save()
        try:
            result = read_document(text, tables, calls, inspect_delivery=delivery_issues, **row["limits"])
            result.update(source_sha256=row["source_sha256"], identity=row["identity"])
            _save(folder / "joint.json", result)
            _publish(batch, row, result, text, tables)
            row["status"] = "部分完成" if result["partial"] else "完成"
        finally:
            if row["status"] == "执行中":
                row["status"] = "中断"
            row.update(calls=calls.high_water, usage=dict(calls.usage),
                       elapsed_seconds=row.get("elapsed_seconds", 0) + monotonic() - start)
            save()
    return 2 if any(r["status"] == "部分完成" for r in rows) else 0
