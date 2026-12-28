"""Bounded extraction state and immutable-run checkpoint recovery.

Checkpoints are local diagnostic data, not accepted facts. Completed responses
are revalidated and grounded again; credentials never form part of this state.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal
from typing_extensions import NotRequired, TypedDict

from pydantic import Field, ValidationError, model_serializer

from .diagnostics import RunTrace, _checkpoint_path
from .json_validation import digest
from .errors import BackendError, ConfigurationError, InvalidResponseError
from .models import (BackendResponse, ContextOptions, ContractModel, DocumentChunk, ExecutionOptions,
                     GenerationOptions, OutputProtocol, SourceSpan, TaskSpec)
from .planning import plan_chunks, split_chunk, split_at_sentence_boundary
from .output_protocol import output_protocol_for_backend
# Hold the concrete built-in type, not a mutable registry/factory replacement.
from .backends import OpenAICompatibleBackend as _CompatibleBackend
from .responses_backend import DeepSeekResponsesBackend as _ResponsesBackend

# Change this when prompts, planning, parsing, or evidence semantics change.
# Transport-only releases deliberately retain the dev19 extraction revision.
ENGINE_REVISION = "dev19-extraction-1"
SIMPLE_TASK_REVISION = "scoped-observations-1"

def simple_task_revision(task):
    return "value-first-observations-2" if task.statement_protocol == "source-v2" else SIMPLE_TASK_REVISION


class _StructureFeedback(ContractModel):
    code: Literal["unexpected_object_in_object"]
    path: str = Field(max_length=256)
    actual_token: Literal["{"]
    previous_key: str | None = Field(default=None, max_length=64)
    next_key: str = Field(max_length=64)
    # Legacy checkpoints retain these fields; new diagnostics do not emit them.
    wrong_shape: str | None = Field(default=None, max_length=384)
    correct_shape: str | None = Field(default=None, max_length=384)
    message: str = Field(max_length=256)


class _FormatFeedback(ContractModel):
    path: str = Field(max_length=256)
    code: str = Field(max_length=256)
    expected: str = Field(max_length=256)
    line: int | None = Field(default=None, ge=1)
    column: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=256)
    structure: _StructureFeedback | None = None


class _ProseGap(ContractModel):
    response_sha256: list[str] = Field(min_length=2, max_length=2)
    retry_status: Literal["available", "outcome_unknown", "exhausted", "recovered"] = "available"


class _Node(ContractModel):
    segments: list[SourceSpan]
    body_segments: list[SourceSpan] = Field(default_factory=list)
    depth: int = Field(ge=0)
    status: Literal["pending", "in_flight", "failed", "split", "completed", "quarantined"] = "pending"
    children: list[str] = Field(default_factory=list)
    calls: int = Field(default=0, ge=0)
    cache_hash: str | None = None
    error_code: str | None = None
    format_failures: int = Field(default=0, ge=0, le=2)
    format_retries_reserved: int = Field(default=0, ge=0, le=1)
    format_feedback: list[_FormatFeedback] = Field(default_factory=list, max_length=5)
    table_retry_pending: bool = False
    table_retries_reserved: int = Field(default=0, ge=0, le=1)
    table_original_hash: str | None = None
    prose_gap: _ProseGap | None = None
    # A missing receipt after a concurrent submission is never proof of non-delivery.
    parallel_unconfirmed: bool = False
    parallel_not_sent: bool = False
    coverage_failure: bool = False

    @model_serializer(mode="wrap")
    def _serialize_node(self, handler):
        payload = handler(self)
        if not self.parallel_unconfirmed:
            payload.pop("parallel_unconfirmed", None)
        if not self.parallel_not_sent:
            payload.pop("parallel_not_sent", None)
        if not self.coverage_failure:
            payload.pop("coverage_failure", None)
        return payload


class _ProseSyntaxSplit(TypedDict):
    kind: Literal["prose-syntax-split-v1"]
    chunk_id: str
    source_diagnostics: str | None
    attempt_diagnostics: NotRequired[list[str | None]]
    split_policy: NotRequired[Literal["sentence-midpoint-v1"]]
    response_sha256: list[str]
    children: list[str]


class _State(ContractModel):
    checkpoint_version: Literal["2", "3"] = "3"
    fingerprint: str
    engine_revision: str = ENGINE_REVISION
    package_version: str | None = None
    transport_settings: dict[str, Any] = Field(default_factory=dict)
    transport_changes: list[dict[str, Any]] = Field(default_factory=list)
    migrations: list[dict[str, str] | _ProseSyntaxSplit] = Field(default_factory=list)
    output_protocol: OutputProtocol = "native-v1"
    roots: list[str]
    nodes: dict[str, _Node]
    max_model_calls: int = Field(gt=0)
    calls_used: int = Field(default=0, ge=0)
    response_count: int = Field(default=0, ge=0)
    request_attempts: int = Field(default=0, ge=0)
    usage: dict[str, int] = Field(default_factory=dict)
    model: str | None = None
    history: list[str] = Field(default_factory=list)
    format_retries: int = Field(default=0, ge=0, le=1)
    policy_changes: list[dict[str, dict[str, int]]] = Field(default_factory=list)


def _read_state(envelope: dict) -> _State:
    if (not isinstance(envelope, dict) or set(envelope) != {"state", "sha256"} or
            not isinstance(envelope["state"], dict) or digest(envelope["state"]) != envelope["sha256"]):
        raise ValueError("checksum")
    if envelope["state"].get("checkpoint_version") == "4":
        from .automatic_execution import AutomaticState, validate_automatic_state
        state = AutomaticState.model_validate(envelope["state"])
        validate_automatic_state(state)
        return state
    if envelope["state"].get("checkpoint_version") not in {"2", "3"}:
        raise ConfigurationError("This checkpoint uses an older or unsupported execution format. Start a new run; dev12 chunk plans cannot be resumed with the sentence-aware planner.")
    if envelope["state"].get("checkpoint_version") == "3" and not {
        "engine_revision", "package_version", "transport_settings", "transport_changes", "migrations"
    }.issubset(envelope["state"]):
        raise ValueError("missing v3 identity metadata")
    return _State.model_validate(envelope["state"])


def check_resume_paths(resume_from: str | Path, targets: list[Path]) -> None:
    """Reject writes into any previous run before CLI creates output directories."""
    path = _checkpoint_path(resume_from)
    try:
        envelope = json.loads(path.read_bytes().decode("utf-8"))
        state = _read_state(envelope)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ConfigurationError("Resume checkpoint is damaged or incompatible.") from None
    for directory in [*_resume_directories(resume_from), *(Path(value) for value in state.history)]:
        root = (directory.parent if directory.name == "diagnostics" else directory).resolve()
        for target in targets:
            resolved = target.resolve()
            if resolved.is_relative_to(root) or root.is_relative_to(resolved):
                raise ConfigurationError("Resume outputs, reports and diagnostics must be outside previous run directories; choose a new destination.")


def _resume_directories(resume_from: str | Path) -> list[Path]:
    # Keep both the logical run boundary and the real checkpoint location when
    # diagnostics/execution is a directory link.
    requested = Path(resume_from).absolute()
    if requested.is_dir():
        logical = requested / "diagnostics" if (requested / "diagnostics").is_dir() else requested
    else:
        logical = requested.parent.parent
    actual = _checkpoint_path(resume_from).parent.parent
    return list(dict.fromkeys([logical, actual]))


class ExecutionSession:
    def __init__(self, text: str, chunks: list[DocumentChunk], options: ExecutionOptions,
                 fingerprint: str, *, trace: RunTrace | None = None,
                 resume_from: str | Path | None = None, format_retries: int = 0,
                 output_protocol: OutputProtocol = "flat-v1", structure=None,
                 transport_settings: dict[str, Any] | None = None, legacy_compatibility=None,
                 table_migration=None, task: TaskSpec | None = None) -> None:
        from . import __version__
        if resume_from is not None and trace is not None and trace.directory is not None:
            check_resume_paths(resume_from, [trace.directory])
        self.text, self.options, self.trace = text, options, trace
        self.structure = structure
        self.task = task
        self._legacy_compatibility = legacy_compatibility
        self._table_migration = table_migration
        self.retry_tables = False
        self.transport_retry = None
        self.protect_in_flight = False
        self.table_originals: dict[str, BackendResponse] = {}
        self.chunks = {chunk.chunk_id: chunk for chunk in chunks}
        self.cached: dict[str, BackendResponse] = {}
        self.format_recoveries: dict[str, dict] = {}
        self.syntax_hashes: dict[tuple[str, int], str | None] = {}
        self.resumed_prose_gaps: set[str] = set()
        self.reused = 0
        # Only an explicitly pooled fresh run can issue these credits. A
        # resumed run retains the charged limit, never unspent permissions.
        self.recovery_allowance = 0
        self._split_credits = 0
        self._format_credits = 0
        self.state = _State(fingerprint=fingerprint, output_protocol=output_protocol, roots=list(self.chunks),
                            package_version=__version__, transport_settings=transport_settings or {},
                            nodes={chunk.chunk_id: _Node(segments=chunk.segments, body_segments=chunk.body_segments, depth=0) for chunk in chunks},
                            max_model_calls=options.max_model_calls or max(1, 3 * len(chunks)),
                            format_retries=format_retries)
        if resume_from is not None:
            self._load(resume_from)
        changes = {}
        if options.max_model_calls is not None:
            if options.max_model_calls < self.state.calls_used:
                raise ConfigurationError("The requested total model-call budget is below the reservations already saved in the checkpoint.")
            if options.max_model_calls != self.state.max_model_calls:
                changes["max_model_calls"] = {"from": self.state.max_model_calls, "to": options.max_model_calls}
                self.state.max_model_calls = options.max_model_calls
        if format_retries != self.state.format_retries:
            changes["format_retries"] = {"from": self.state.format_retries, "to": format_retries}
            self.state.format_retries = format_retries
        if changes:
            self.state.policy_changes.append(changes)
        # Copy only verified completed responses into the NEW run. Failed source
        # artifacts stay in the old, unmodified run referenced by history.
        if trace is not None and trace.directory is not None:
            for chunk_id, response in self.cached.items():
                self._write_cache(chunk_id, response)
            for chunk_id, response in self.table_originals.items():
                trace.write_json(f"execution/table-original/{chunk_id}.json", response.model_dump(mode="json"))
            for key, bundle in self.format_recoveries.items():
                trace.write_json(f"execution/format-recovery/{key}.json", bundle)
        self.save()

    def _load(self, resume_from: str | Path) -> None:
        path = _checkpoint_path(resume_from)
        try:
            envelope = json.loads(path.read_bytes().decode("utf-8"))
            state = _read_state(envelope)
            if state.checkpoint_version == "4" and not getattr(self, "automatic", False):
                raise ConfigurationError("This automatic checkpoint requires the automatic model entry point.")
            legacy = state.checkpoint_version == "2"
            if legacy:
                if self._legacy_compatibility is None:
                    raise ConfigurationError("This v2 checkpoint cannot be verified for migration. Only supported dev19 built-in backend runs can migrate; start a new run.")
                self._legacy_compatibility.migrate_identity(state, path, self.state)
            table_migrated = False
            if state.fingerprint != self.state.fingerprint and self._table_migration is not None:
                self._table_migration.migrate_identity(state, path, self.state)
                table_migrated = True
            if (state.fingerprint != self.state.fingerprint or state.roots != self.state.roots
                    or state.output_protocol != self.state.output_protocol
                    or state.engine_revision != self.state.engine_revision):
                raise ConfigurationError("Resume identity mismatch: use the same source, task, engine revision, output protocol, model, endpoint and generation/planning settings. Connection settings, total call budget and format-retry allowance may change; consumed allowances are retained.")
            pending = [(self.chunks[key], 0) for key in state.roots]
            visited = set()
            from .format_recovery import recovery_entries, read_recovery_cache
            recovered = recovery_entries(state)
            sentence_splits = {e["chunk_id"]: e for e in state.migrations
                               if e.get("kind") == "prose-syntax-split-v1" and e.get("split_policy") == "sentence-midpoint-v1"}
            while pending:
                chunk, depth = pending.pop(0)
                key = chunk.chunk_id
                node = state.nodes[key]
                if (key in visited or node.depth != depth or node.segments != chunk.segments
                        or node.body_segments != chunk.body_segments):
                    raise ValueError("chunk tree")
                if node.status in {"completed", "split", "in_flight"} and node.calls < 1:
                    raise ValueError("missing call reservation")
                transport_split = (node.status == "split" and node.parallel_unconfirmed and node.calls == 1
                                   and node.error_code in {"transport_error", "timeout"} and bool(state.history))
                if node.parallel_unconfirmed and not transport_split and (not node.calls or node.status not in {"in_flight", "failed"}):
                    raise ValueError("invalid unresolved parallel reservation")
                if node.coverage_failure and (not key.endswith(".coverage") or node.status != "failed"):
                    raise ValueError("invalid coverage failure")
                if node.parallel_not_sent and (node.parallel_unconfirmed or not node.calls or node.status != "failed"):
                    raise ValueError("invalid transport non-delivery receipt")
                if node.prose_gap:
                    from .document_routing import is_table_chunk
                    retry = node.prose_gap.retry_status
                    statuses = {"available": {"quarantined"}, "exhausted": {"quarantined"},
                                "outcome_unknown": {"in_flight", "failed", "quarantined"}, "recovered": {"completed"}}
                    if (not self.task or self.task.statement_protocol != "source-v2" or is_table_chunk(chunk)
                            or getattr(self, "automatic", False) or node.status not in statuses[retry]
                            or node.format_failures != 2 or node.format_retries_reserved != 1
                            or node.calls != (2 if retry == "available" else 3)):
                        raise ValueError("invalid prose gap ledger")
                    # Never repeat a reservation when a previous process stopped before recording a result.
                    if retry == "outcome_unknown":
                        node.status = "quarantined"
                        # The gap ledger already blocks its consumed one-off retry.
                        node.parallel_unconfirmed = node.parallel_not_sent = False
                elif node.status == "quarantined":
                    raise ValueError("missing prose gap receipt")
                if (node.format_failures > node.calls or
                        node.format_failures > 1 + node.format_retries_reserved or
                        node.format_retries_reserved and (not node.format_failures or node.calls < 2) or
                        node.status == "completed" and node.format_failures > 1 and key not in recovered and not node.prose_gap or
                        bool(node.format_feedback) != bool(node.format_failures)):
                    raise ValueError("format retry ledger")
                visited.add(key)
                self.chunks[key] = chunk
                if node.status == "split":
                    from .document_routing import is_table_chunk
                    if transport_split and not is_table_chunk(chunk):
                        raise ValueError("transport subdivision requires an original table")
                    if is_table_chunk(chunk) and not transport_split and node.error_code != "truncated_response":
                        raise ValueError("table split requires a known truncation")
                    children = self._split_children(chunk)
                    if key in sentence_splits:
                        entry = sentence_splits.pop(key)
                        if (children or is_table_chunk(chunk) or node.error_code != "invalid_response"
                                or node.calls != 2 or node.format_failures != 2 or node.format_retries_reserved != 1
                                or entry["children"] != node.children or len(entry["response_sha256"]) != 2):
                            raise ValueError("invalid sentence subdivision receipt")
                        children = split_at_sentence_boundary(self.text, chunk, self.structure)
                    if depth >= self.options.max_split_depth or not children or node.children != [c.chunk_id for c in children]:
                        raise ValueError("split tree")
                    pending[0:0] = [(child, depth + 1) for child in children]
                elif node.children:
                    raise ValueError("unexpected children")
                if node.status == "completed":
                    cache = (path.parent / "cache" / f"{key}.json").resolve()
                    if not cache.is_relative_to(path.parent.resolve()):
                        raise ValueError("cache path")
                    payload = json.loads(cache.read_bytes().decode("utf-8"))
                    if digest(payload) != node.cache_hash:
                        raise ValueError("cache checksum")
                    response = BackendResponse.model_validate(payload)
                    if response.finish_reason not in (None, "stop"):
                        raise ValueError("incomplete cache")
                    self.cached[key] = response
                    if key in recovered:
                        self.format_recoveries[key] = read_recovery_cache(path, key, recovered[key], response)
                    reread_key = key + ".coverage"
                    if reread_key in state.nodes:
                        from .document_routing import is_table_chunk
                        child = state.nodes[reread_key]
                        if (not is_table_chunk(chunk) or not self.task or not self.task.input_materials
                                or child.calls > 1 or child.children or child.format_failures
                                or child.table_retry_pending or child.table_original_hash):
                            raise ValueError("invalid table coverage reread")
                        pending.append((chunk.model_copy(update={"chunk_id": reread_key}), depth))
                elif node.cache_hash is not None:
                    raise ValueError("unexpected cache")
                if node.table_original_hash is not None:
                    from .table_retry import read_original
                    from .document_routing import table_input_for_chunk
                    table_input = table_input_for_chunk(self.text, chunk, self.structure)
                    self.table_originals[key] = read_original(path.parent, key, node, table_input=table_input, task=self.task)
                elif node.table_retry_pending or node.table_retries_reserved:
                    raise ValueError("missing original table response")
            if sentence_splits or visited != set(state.nodes) or sum(n.calls for n in state.nodes.values()) != state.calls_used:
                raise ValueError("call ledger")
            if state.calls_used > state.max_model_calls or any(v < 0 for v in state.usage.values()):
                raise ValueError("budget ledger")
            if state.response_count > state.calls_used or state.request_attempts < state.response_count:
                raise ValueError("response ledger")
            if legacy:
                self._legacy_compatibility.validate_requests(state, path, self.chunks)
            if table_migrated:
                self._table_migration.validate_requests(state, path, self.chunks)
        except ConfigurationError:
            raise
        except (OSError, ValueError, TypeError, KeyError, ValidationError, RecursionError):
            raise ConfigurationError("Resume checkpoint/cache is missing, damaged, redacted or incompatible; no cached result was trusted.") from None
        if state.transport_settings != self.state.transport_settings:
            state.transport_changes.append({"from": state.transport_settings, "to": self.state.transport_settings})
        state.transport_settings = self.state.transport_settings
        state.package_version = self.state.package_version
        self.state = state
        self.state.history.extend(str(directory) for directory in _resume_directories(resume_from)
                                  if str(directory) not in self.state.history)

    def leaves(self) -> list[str]:
        pending = list(self.state.roots)
        result = []
        while pending:
            key = pending.pop(0)
            node = self.state.nodes[key]
            if node.status == "split":
                pending[0:0] = node.children
            else:
                result.append(key)
        return result

    def processing_order(self) -> list[str]:
        """Finish ordinary leaves before spending any reservations on old prose gaps."""
        return sorted(self.leaves(), key=self.resumed_prose_gaps.__contains__)

    def can_retry_prose_gap(self, key: str) -> bool:
        node = self.state.nodes[key]
        return (key in self.resumed_prose_gaps and node.status == "quarantined"
                and node.prose_gap.retry_status == "available" and self.state.calls_used < self.state.max_model_calls)

    def quarantine_prose(self, key: str, hashes: list[str]) -> None:
        node = self.state.nodes[key]
        node.prose_gap = _ProseGap(response_sha256=hashes)
        node.status = "quarantined"
        self.save()
        self.event("prose_quarantined", chunk_id=key, reason="unsplittable_json_syntax")

    def coverage_job(self, parent):
        """A reread has independent receipts but consumes the ordinary generation budget."""
        key = parent + ".coverage"
        if key not in self.state.nodes:
            chunk = self.chunks[parent].model_copy(update={"chunk_id": key})
            self.chunks[key] = chunk
            self.state.nodes[key] = _Node(segments=chunk.segments, body_segments=chunk.body_segments,
                                          depth=self.state.nodes[parent].depth)
            self.save()
        return self.chunks[key]

    def finish_interrupted_coverage(self, key, code):
        node = self.state.nodes[key]
        node.status, node.error_code = "failed", code
        self.save()

    def summary(self) -> dict[str, Any]:
        keys = self.leaves()
        leaves = [self.state.nodes[key] for key in keys]
        gaps = [{"chunk_id": key, "body_segments": [s.model_dump() for s in (node.body_segments or node.segments)],
                 "reason": "unsplittable_json_syntax", "calls_reserved": node.calls, "retry_reserved": node.calls == 3,
                 "retry_status": node.prose_gap.retry_status}
                for key, node in zip(keys, leaves) if node.prose_gap and node.status != "completed"]
        return {"budget_unit": "backend.generate invocations", "max_model_calls": self.state.max_model_calls,
                "calls_reserved": self.state.calls_used, "initial_chunks": len(self.state.roots),
                "leaf_chunks": len(self.leaves()), "completed_chunks": len(self.cached),
                "reused_chunks": self.reused, "split_chunks": sum(n.status == "split" for n in self.state.nodes.values()),
                "response_count": self.state.response_count, "request_attempts": self.state.request_attempts,
                "usage": self.state.usage, "history": self.state.history,
                "format_retries": self.state.format_retries,
                "format_retries_reserved": sum(n.format_retries_reserved for n in self.state.nodes.values()),
                "first_pass_chunks": sum(n.status == "completed" and n.calls == 1 for n in leaves),
                "format_recovered_chunks": sum(n.status == "completed" and n.format_retries_reserved == 1 for n in leaves),
                "failed_chunks": sum(n.status == "failed" for n in leaves),
                "prose_gaps": gaps,
                "pending_chunks": sum(n.status in {"pending", "in_flight"} for n in leaves),
                "policy_changes": self.state.policy_changes,
                **({"transport_replacement": self.transport_retry.summary()} if self.transport_retry else {}),
                "transport_settings": self.state.transport_settings,
                "transport_changes": self.state.transport_changes,
                "migrations": self.state.migrations,
                "table_retry_chunks": [key for key in self.leaves() if self.state.nodes[key].table_retry_pending],
                "table_retries_reserved": sum(node.table_retries_reserved for node in leaves),
                "coverage_reread_calls": sum(n.calls for k, n in self.state.nodes.items() if k.endswith(".coverage"))}

    def table_retry_allowed(self, chunk_id: str) -> bool:
        node = self.state.nodes[chunk_id]
        return self.retry_tables and node.table_retry_pending and node.table_retries_reserved == 0

    def save(self) -> None:
        if self.trace is not None and self.trace.directory is not None:
            payload = self.state.model_dump(mode="json")
            self.trace.write_json("execution/checkpoint.json", {"state": payload, "sha256": digest(payload)}, atomic=True)
            self.trace.write_json("execution/summary.json", self.summary(), atomic=True)

    def event(self, event: str, **details: Any) -> None:
        if self.trace is not None:
            self.trace.event("execution", event, **details)

    def format_attempt(self, chunk_id: str) -> tuple[int, list[dict]]:
        """Resume the pending regeneration without issuing fresh allowances."""
        node = self.state.nodes[chunk_id]
        if self.can_retry_prose_gap(chunk_id):
            return 3, [item.model_dump(exclude_none=True) for item in node.format_feedback]
        if not node.format_failures:
            return 1, []
        if node.format_retries_reserved >= self.state.format_retries:
            self.event("format_retry_exhausted", chunk_id=chunk_id, **self.summary())
            if self.trace is not None:
                self.trace.stage = "validation"
            raise InvalidResponseError(
                "This chunk has no remaining format regeneration allowance. Resume retains used or interrupted regeneration reservations; increasing the total call budget does not reset them. Inspect the saved failures before starting a new run.",
                attempts=0, code="format_retry_exhausted")
        return 2, [item.model_dump(exclude_none=True) for item in node.format_feedback]

    def reject_format(self, chunk_id: str, feedback: list[dict]) -> None:
        node = self.state.nodes[chunk_id]
        node.parallel_unconfirmed = False
        if node.prose_gap:
            self._finish_rejected_gap_retry(chunk_id, "invalid_response")
            return
        node.format_failures += 1
        node.format_feedback = [_FormatFeedback.model_validate(item) for item in feedback]
        node.status, node.error_code = "failed", "invalid_response"
        self.save()

    def mark_reservation(self, chunk_id: str) -> None:
        from .parallel_runtime import current_run
        node = self.state.nodes[chunk_id]
        if self.transport_retry is not None:
            if not self.transport_retry.allows(chunk_id):
                raise ConfigurationError("Only the selected transport failure may be replaced.")
            if self.transport_retry.split:
                if node.calls:
                    raise ConfigurationError("A table part was already reserved.")
                node.parallel_unconfirmed = True
            else:
                if node.calls != 1 or not node.parallel_unconfirmed:
                    raise ConfigurationError("Only one named lost response may be replaced.")
                self.transport_retry.reserve()
                self.event("transport_replacement_reserved", **self.transport_retry.summary())
            return
        if node.parallel_unconfirmed:
            raise BackendError("The earlier model call has no confirmed outcome. Its reservation remains consumed.",
                               attempts=0, code="outcome_unknown")
        # A review-only table request may fail without stopping a serial run.
        # Use the same locked reservation if its transport outcome is unknown.
        node.parallel_unconfirmed = self.protect_in_flight or current_run() is not None or chunk_id.startswith("fallback-")
        node.parallel_not_sent = False

    def fund_primary_work(self, chunk_id: str, format_attempt: int) -> None:
        """Restore first attempts displaced by splits or already reserved regenerations."""
        state = self.state
        if (not self.recovery_allowance or state.calls_used < state.max_model_calls
                or format_attempt != 1 or state.nodes[chunk_id].calls or chunk_id.endswith(".coverage")):
            return
        if self._split_credits:
            self._split_credits -= 1
            reason = "truncation_recovery"
        elif self._format_credits:
            self._format_credits -= 1
            reason = "format_recovery"
        else:
            return
        self.recovery_allowance -= 1
        state.max_model_calls += 1
        state.policy_changes.append({reason: {"from": state.max_model_calls - 1, "to": state.max_model_calls}})

    def reserve(self, chunk_id: str, *, format_attempt: int = 1) -> None:
        node = self.state.nodes[chunk_id]
        if node.prose_gap or format_attempt == 3:
            if format_attempt != 3 or not self.can_retry_prose_gap(chunk_id):
                raise ConfigurationError("This prose gap has no available retry reservation.")
        if node.table_retry_pending and (not self.retry_tables or node.table_retries_reserved):
            raise ConfigurationError("Table retry requires explicit authorization and unused allowance.")
        if format_attempt == 2:
            self.format_attempt(chunk_id)
        self.fund_primary_work(chunk_id, format_attempt)
        if self.state.calls_used >= self.state.max_model_calls:
            self.event("budget_exhausted", **self.summary())
            raise BackendError("Model-call budget exhausted. Completed chunks are retained; resume with a larger explicit total --max-model-calls budget.",
                               attempts=0, code="call_budget_exhausted")
        self.mark_reservation(chunk_id)
        self.state.calls_used += 1
        node.calls += 1
        if node.table_retry_pending:
            node.table_retry_pending = False
            node.table_retries_reserved = 1
        if format_attempt == 2:
            node.format_retries_reserved += 1
            if self.recovery_allowance:
                self._format_credits += 1
        if format_attempt == 3:
            node.prose_gap.retry_status = "outcome_unknown"
        node.status = "in_flight"
        self.save()  # Reserve before contacting the backend, including crashes.
        self.event("call_reserved", chunk_id=chunk_id, used=self.state.calls_used, limit=self.state.max_model_calls)
        if format_attempt == 3:
            self.event("prose_gap_retry_reserved", chunk_id=chunk_id)

    def observe(self, response: BackendResponse) -> None:
        self.state.response_count += 1
        self.state.request_attempts += response.attempts
        self.state.model = response.model or self.state.model
        for key, value in response.usage.items():
            self.state.usage[key] = self.state.usage.get(key, 0) + value
        self.save()

    def backend_failed(self, exc: BackendError) -> None:
        metadata = getattr(exc, "response_metadata", None)
        if metadata is not None:
            self.observe(BackendResponse(text="", **metadata))
        else:
            self.state.request_attempts += exc.attempts
            self.save()

    def failed(self, chunk_id: str, exc: Exception) -> None:
        node = self.state.nodes[chunk_id]
        diagnostic = exc.http_diagnostics if isinstance(exc, BackendError) else None
        if (diagnostic and exc.code in {"timeout", "transport_error"}
                and diagnostic.get("request_outcome") == "unknown" and diagnostic.get("model_post_attempts")
                and diagnostic.get("connection_observation", {}).get("headers_received")):
            # Even without opt-in protection, an interrupted HTTP reply is
            # evidence that this serial request reached the server.
            node.parallel_unconfirmed = True
        if node.parallel_unconfirmed and isinstance(exc, BackendError) and exc.confirmed_not_sent:
            node.parallel_not_sent = True
            node.parallel_unconfirmed = False
        if (isinstance(exc, InvalidResponseError) or isinstance(exc, BackendError)
                and (exc.status_code is not None or exc.code == "truncated_response"
                     or exc.attempts == 0 and exc.code != "outcome_unknown")):
            node.parallel_unconfirmed = False
        # A failed replacement (even a 401 or a failure before send) cannot
        # resolve the original POST. Ordinary resume must not repeat it.
        if (self.transport_retry and not self.transport_retry.split and self.transport_retry.allows(chunk_id)
                and not (isinstance(exc, BackendError) and exc.code == "truncated_response")):
            node.parallel_not_sent = False
            node.parallel_unconfirmed = True
        if node.status == "quarantined":
            return
        if node.prose_gap and node.status == "in_flight" and isinstance(exc, BackendError):
            known_response = (isinstance(exc, InvalidResponseError) and exc.response_metadata is not None
                              and exc.code in {"refusal", "unsupported_response", "empty_response",
                                               "response_failed", "invalid_response"})
            if exc.code == "truncated_response" or known_response:
                self._finish_rejected_gap_retry(chunk_id, exc.code)
                return
        node.status = "failed"
        node.error_code = exc.code if isinstance(exc, BackendError) else "execution_error"
        self.save()

    def _finish_rejected_gap_retry(self, chunk_id: str, code: str) -> None:
        node = self.state.nodes[chunk_id]
        node.prose_gap.retry_status = "exhausted"
        node.status, node.error_code = "quarantined", code
        self.save()
        self.event("prose_gap_retry_failed", chunk_id=chunk_id, reason=code)

    def _write_cache(self, chunk_id: str, response: BackendResponse) -> None:
        if self.trace is not None:
            self.trace.write_json(f"execution/cache/{chunk_id}.json", response.model_dump(mode="json"), atomic=True)

    def complete(self, chunk_id: str, response: BackendResponse) -> None:
        self._write_cache(chunk_id, response)
        self.cached[chunk_id] = response
        node = self.state.nodes[chunk_id]
        node.parallel_unconfirmed = False
        node.cache_hash = digest(response.model_dump(mode="json"))
        node.status, node.error_code = "completed", None
        if node.prose_gap:
            node.prose_gap.retry_status = "recovered"
        self.save()
        if node.prose_gap:
            self.event("prose_gap_recovered", chunk_id=chunk_id)

    def subdivide(self, chunk_id: str, *, syntax_receipt: dict | None = None) -> list[str]:
        node = self.state.nodes[chunk_id]
        from .document_routing import is_table_chunk
        replacement = self.transport_retry
        split_lost = replacement and replacement.split and replacement.chunk_id == chunk_id
        if is_table_chunk(self.chunks[chunk_id]) and not split_lost and (
                node.status != "failed" or not node.calls or node.error_code != "truncated_response"):
            self.event("unsplittable", chunk_id=chunk_id, reason="no_known_table_truncation")
            return []
        children = [] if node.depth >= self.options.max_split_depth else self._split_children(self.chunks[chunk_id])
        if not children and syntax_receipt and node.depth < self.options.max_split_depth:
            children = split_at_sentence_boundary(self.text, self.chunks[chunk_id], self.structure)
            if children:
                syntax_receipt = {**syntax_receipt, "split_policy": "sentence-midpoint-v1"}
        if not children:
            self.event("unsplittable", chunk_id=chunk_id, depth=node.depth)
            return []
        if split_lost:
            replacement.reserve()
            self.event("transport_replacement_reserved", **replacement.summary())
        node.status = "split"
        node.children = [child.chunk_id for child in children]
        if self.recovery_allowance and node.calls and node.error_code == "truncated_response":
            self._split_credits += len(children)
        for child in children:
            self.chunks[child.chunk_id] = child
            self.state.nodes[child.chunk_id] = _Node(segments=child.segments, body_segments=child.body_segments, depth=node.depth + 1)
        if syntax_receipt:
            self.state.migrations.append({**syntax_receipt, "children": node.children})
        self.save()
        self.event("split", chunk_id=chunk_id, children=node.children, leaf_chunks=len(self.leaves()),
                   reason=node.error_code)
        return node.children

    def _split_children(self, chunk: DocumentChunk) -> list[DocumentChunk]:
        from .document_routing import is_table_chunk
        if is_table_chunk(chunk):
            from .table_windows import split_table_chunk
            return split_table_chunk(self.text, chunk, structure=self.structure)
        return split_chunk(self.text, chunk, min_chars=self.options.min_chunk_chars, structure=self.structure)

    def plan_saved_table_splits(self) -> None:
        """Expand known failures offline; never reserve or repeat their requests."""
        from .document_routing import is_table_chunk
        for key in self.leaves():
            node = self.state.nodes[key]
            if (is_table_chunk(self.chunks[key]) and node.status == "failed"
                    and node.error_code == "truncated_response" and node.calls):
                self.subdivide(key)


def prepare_execution(text: str, task: TaskSpec, backend: Any, generation: GenerationOptions,
                      options: ExecutionOptions, *, max_chars: int = 6000,
                      table_rows_per_chunk: int = 12, format_retries: int = 0,
                      source_name: str | None = None, backend_identity: str | None = None,
                      trace: RunTrace | None = None, resume_from: str | Path | None = None,
                      context: ContextOptions | None = None, structure=None,
                      table_mode: str = "text", retry_tables: bool = False,
                      recover_format_from: str | Path | None = None, retry_prose_syntax: bool = False) -> ExecutionSession:
    if retry_prose_syntax and (resume_from is None or task.statement_protocol != "source-v2"):
        raise ConfigurationError("Retrying an exhausted prose syntax failure requires its source-v2 resume checkpoint.")
    if recover_format_from is not None:
        if resume_from is not None:
            raise ConfigurationError("Choose either format recovery into a fresh run or ordinary resume.")
        if trace is not None and trace.directory is not None:
            check_resume_paths(recover_format_from, [trace.directory])
    from .document_routing import routing_revision, routing_structure
    routed = routing_structure(text, table_mode, structure)
    if routed is not None:
        structure = routed
    builtin = type(backend) in (_CompatibleBackend, _ResponsesBackend)
    if backend_identity is None:
        if builtin:
            backend_identity = digest({key: getattr(backend, key, None) for key in (
                "name", "base_url", "model", "structured_output",
                "provider_options", "output_token_parameter")})
        elif resume_from is not None or trace is not None and trace.directory is not None:
            raise ConfigurationError("Persistent execution with a custom backend needs an explicit backend_identity string binding its model and configuration.")
        else:
            backend_identity = backend.name
    if not isinstance(backend_identity, str) or not backend_identity:
        raise ConfigurationError("backend_identity must be a nonempty string; do not include credentials.")
    chunks = plan_chunks(text, task, generation, options, max_chars=max_chars, table_rows_per_chunk=table_rows_per_chunk,
                         context=context, structure=structure, table_mode=table_mode)
    output_protocol = output_protocol_for_backend(backend)
    identity = {"engine_revision": ENGINE_REVISION, "output_protocol": output_protocol, "source": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                          "source_name": source_name, "task": task.model_dump(mode="json"),
                          "backend": backend_identity, "backend_name": backend.name,
                          "generation": generation.model_dump(mode="json"),
                          "policy": options.model_dump(exclude={"max_model_calls"}),
                          "max_chars": max_chars, "table_rows_per_chunk": table_rows_per_chunk,
                          "context": (context or ContextOptions()).model_dump(),
                          "structure": structure.model_dump(mode="json") if structure is not None else None}
    if task.input_materials is not None:
        identity["simple_task_revision"] = simple_task_revision(task)
    if routed is not None:
        identity["table_routing"] = {"mode": "auto", "revision": routing_revision(routed)}
    transport = {key: getattr(backend, key, None) for key in (
        "timeout", "read_timeout", "tls_mode", "max_attempts")} if builtin else {}
    if builtin and backend.retry_unsent:
        transport["retry_unsent"] = True
    legacy_compatibility = None
    if builtin and resume_from is not None and routed is None:
        from .execution_migration import Dev19Migration
        legacy_compatibility = Dev19Migration(backend, task, generation, identity)
    table_migration = None
    if retry_tables:
        from .table_retry import validate_retry_options
        validate_retry_options(backend, options, resume_from, table_mode)
    if builtin and routed is not None and resume_from is not None:
        from .table_window_migration import TableWindowMigration
        table_migration = TableWindowMigration(backend, task, generation, identity, text, structure,
                                              allow_dev30=retry_tables and type(backend) is _CompatibleBackend)
    # An unsuccessful import must never publish a fresh zero-spend checkpoint
    # that ordinary resume could use instead of the two historical reservations.
    session = ExecutionSession(text, chunks, options, digest(identity), trace=None if recover_format_from else trace,
                            resume_from=resume_from,
                            format_retries=format_retries, output_protocol=output_protocol, structure=structure,
                            transport_settings=transport, legacy_compatibility=legacy_compatibility,
                            table_migration=table_migration, task=task)
    session.protect_in_flight = builtin and backend.retry_unsent
    if recover_format_from is not None:
        from .format_recovery import recover_format
        session.trace = trace
        recover_format(recover_format_from, session, identity, backend, generation)
    if not retry_tables and any(node.table_retry_pending for node in session.state.nodes.values()):
        # A preview is a saved plan, not authorization to generate. Reject before
        # the processing loop can mark a still-unreserved retry as failed.
        raise ConfigurationError("This checkpoint contains planned table retries; use retry_tables=True or --retry-tables with an explicit cumulative budget to execute them.")
    if resume_from and task.statement_protocol == "source-v2":
        from .prose_syntax_retry import split_verified_syntax_failure, verify_saved_prose_gaps
        verify_saved_prose_gaps(session)
        failing = [key for key in session.leaves() if session.state.nodes[key].status == "failed"]
        split = [key for key in failing if split_verified_syntax_failure(session, key)]
        session.resumed_prose_gaps = {key for key in session.leaves() if session.state.nodes[key].status == "quarantined"}
        if retry_prose_syntax and not (split or session.resumed_prose_gaps):
            raise ConfigurationError("This recovery requires a verified double prose JSON syntax failure.")
    if retry_tables:
        from .table_retry import select_table_retries
        select_table_retries(session)
    else:
        session.plan_saved_table_splits()
    return session
