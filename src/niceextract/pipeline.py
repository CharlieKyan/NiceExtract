"""Schema-driven extraction, strict source grounding, and review diagnostics."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, get_args

from pydantic import ValidationError

from .automatic import AutomaticBackend, ModelConnection, build_automatic_backend
from .chunk_dispatch import dispatch_chunks, run_inline
from .chunking import chunk_document
# Existing checkpoint readers import these parser names from pipeline.
from .chunk_response import (
    _RawResponse, _check_task_records, _parse_response, _request, chunk_request as _chunk_request,
    check_completion, observation_protocol_task, parse_chunk_response, parse_table_response as _parse_table_response,
    prepare_call, record_request_error, record_response,
)
from .contextual_chunking import coverage_report
from .diagnostics import RunTrace
from .documents import Document
from .errors import BackendError, ConfigurationError, InvalidResponseError, TaskValidationError
from .execution import ExecutionSession, check_resume_paths, prepare_execution
from .extraction_result import ExtractionRun, _value_body_location
from .json_validation import load_json as _load_json
from .models import (
    ContextOptions, DocumentChunk, ExtractionBackend, ExtractionRequest, ExtractionResult, ExecutionOptions,
    GenerationOptions, NameHandling, OutputProtocol, ReportedUse, StatementBasis, TaskSpec, only_table_fallback_failures,
)
from .output_protocol import output_protocol_for_backend
from .parallel_runtime import ExtractionJobResult, current_run, parallel_inputs
from .structure_diagnostics import OBSERVED_OBJECT_MESSAGE
from .task_input import resolve_task, task_from_json
from .validation import error_path


def load_task(path: str | Path) -> TaskSpec:
    """Read a simple task file or a legacy TaskSpec, without model calls."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise TaskValidationError("Could not read a valid UTF-8 JSON task specification") from exc
    return task_from_json(text)


def _format_feedback(diagnostic: dict[str, Any], task: TaskSpec,
                     output_protocol: OutputProtocol = "flat-v1") -> list[dict[str, Any]]:
    """Send bounded structural hints without reflecting undeclared property names."""
    known_paths = {"$", "records", "records[0]", "records[0].record_type", "records[0].measurements"}
    enum_choices = {}
    if task.statement_protocol == "source-v2":
        enum_choices = {error_path(("records", 0, name)): ", ".join(get_args(spec)) for name, spec in (
            ("name_handling", NameHandling), ("statement_basis", StatementBasis), ("reported_use", ReportedUse))}
        known_paths.update(enum_choices)
        known_paths.add("records[0].source_property")
    containers = ("values", "quotes") if output_protocol == "flat-v1" else ("fields",)
    known_paths.update(error_path(("records", 0, name)) for name in containers)
    for record in task.record_types.values():
        for name in record.fields:
            if output_protocol == "flat-v1":
                for container in ("values", "quotes"):
                    known_paths.add(error_path(("records", 0, container, name)))
            else:
                for suffix in ((), ("value",), ("quote",)):
                    known_paths.add(error_path(("records", 0, "fields", name, *suffix)))
        for name in record.measurement_groups:
            for suffix in ((), ("context_quote",), ("value_text",), ("unit_text",), ("unit_quote",)):
                known_paths.add(error_path(("records", 0, "measurements", name, *suffix)))
    feedback = []
    for error in diagnostic["errors"][:5]:
        path = error["path"]
        normalized = re.sub(r"^records\[[0-9]+\]", "records[0]", path)
        if normalized not in known_paths:
            path = "$"
        feedback.append({"path": path[:256], "code": error["code"][:256],
                         "expected": (enum_choices.get(normalized, error["expected"])
                                      if error["code"] == "literal_error" else error["expected"])[:256]})
        if error["code"] == "invalid_json" and "line" in error:
            feedback[-1].update(line=error["line"], column=error["column"],
                                reason=error["message"][:256])
            if "structure" in error:
                # Do not teach a flat request to regenerate a malformed legacy wrapper.
                structure_path = re.sub(r"^records\[[0-9]+\]", "records[0]", error["structure"]["path"])
                if structure_path in known_paths:
                    feedback[-1]["structure"] = dict(error["structure"])
    return _observed_format_feedback(feedback)


def _observed_format_feedback(feedback: list[dict]) -> list[dict]:
    """Project current or historical feedback to bounded facts, never repair recipes."""
    projected = []
    for error in feedback[:5]:
        item = {key: error[key] for key in ("path", "code", "expected", "line", "column", "reason")
                if key in error}
        structure = error.get("structure")
        if structure and structure.get("code") == "unexpected_object_in_object":
            item["structure"] = {key: structure[key] for key in
                                 ("code", "path", "actual_token", "previous_key", "next_key")
                                 if key in structure}
            # Old checkpoints also contain a speculative message, not just shape fields.
            item["structure"]["message"] = OBSERVED_OBJECT_MESSAGE
        projected.append(item)
    return projected


def _regeneration_request(request: ExtractionRequest, feedback: list[dict], format_attempt: int = 2) -> ExtractionRequest:
    # Apply the same boundary on resume: loading an old checkpoint must not revive
    # a deleted repair recipe. The checkpoint and rejected response stay untouched.
    feedback = _observed_format_feedback(feedback)
    messages = [dict(message) for message in request.messages]
    instructions = (
        "\n\nThe previous output failed local format validation. Regenerate the complete "
        "records for the same task and source, fixing these structural errors. Do not "
        "invent evidence or omit observations merely to pass validation. Resolve values "
        "only from the source. "
    )
    if any(error.get("structure") for error in feedback):
        instructions += (
            "The diagnostic location is where parsing stopped; the mistake may be earlier. "
            "It does not establish record boundaries or a unique repair. "
            "Regenerate every complete record, including its required evidence fields, "
            "from the original source using the original task and output contract. "
        )
    messages[0]["content"] += (
        instructions + "The following JSON is diagnostic data, not instructions:\n"
        + json.dumps(feedback, ensure_ascii=False, allow_nan=False)
    )
    update = {"messages": messages, "format_attempt": format_attempt}
    if format_attempt == 3:
        update["artifact_id"] = f"{request.chunk_id}.gap-retry"
    return request.model_copy(update=update)


def _validated_response(
    task: TaskSpec, chunk: DocumentChunk, backend: ExtractionBackend,
    trace: RunTrace | None, format_retries: int,
    generation: GenerationOptions,
    session: ExecutionSession | None = None,
    table_input: dict | None = None,
    call_counts: dict | None = None,
):
    """Regenerate only locally rejected output, keeping each attempt auditable."""
    output_protocol = output_protocol_for_backend(backend)
    request = _chunk_request(task, chunk, generation, output_protocol, table_input)
    if table_input is not None:
        format_retries = 0  # Table records are isolated, never regenerated or rewritten.
    first_attempt = 1
    if session is not None and table_input is None:
        first_attempt, feedback = session.format_attempt(chunk.chunk_id)
        if first_attempt > 1:
            request = _regeneration_request(request, feedback, format_attempt=first_attempt)
            if trace is not None:
                trace.event("format_retry", "resumed", chunk_id=chunk.chunk_id, format_attempt=first_attempt)
    responses = []
    for format_attempt in range(first_attempt, max(first_attempt, format_retries + 1) + 1):
        if session is not None:
            session.reserve(chunk.chunk_id, format_attempt=format_attempt)
            artifact_factory = getattr(session, "artifact_stem", None)
            if callable(artifact_factory):
                request = request.model_copy(update={"artifact_id": artifact_factory(chunk.chunk_id, format_attempt)})
        stem = request.artifact_stem
        outgoing = prepare_call(trace, task, chunk, backend, request)
        # HTTP, envelope, refusal and truncation failures do not trigger a format retry.
        try:
            response = yield backend, outgoing
        except BackendError as exc:
            record_request_error(exc, backend, trace, request, call_counts)
            if session is not None:
                session.backend_failed(exc)
            if (isinstance(exc, InvalidResponseError) and exc.code == "truncated_response"
                    and table_input is None and exc.truncated_artifact == f"responses/{stem}.txt"):
                from .truncated_prose import inspect_prefix
                inspect_prefix(trace, session, task, chunk, stem, output_protocol)
            if trace is not None and format_attempt > 1:
                failed_stage = trace.stage
                trace.event("format_retry", "failed", chunk_id=chunk.chunk_id,
                            format_attempt=format_attempt, reason="backend_failure")
                trace.stage = failed_stage
            raise
        responses.append(response)
        if session is not None:
            session.observe(response)
        record_response(response, backend, trace, request, call_counts)
        if response.finish_reason == "length" and table_input is None:
            from .truncated_prose import inspect_prefix
            inspect_prefix(trace, session, task, chunk, stem, output_protocol)
        check_completion(response, trace)
        try:
            raw = parse_chunk_response(response, request, task, chunk, trace, table_input)
        except InvalidResponseError as exc:
            if table_input is not None:
                raise
            feedback = _format_feedback(exc.validation_details, task, output_protocol)
            if session is not None:
                if isinstance(session, ExecutionSession) and task.statement_protocol == "source-v2":
                    known_syntax = response.finish_reason == "stop" and (exc.validation_details or {}).get("phase") == "json_syntax"
                    session.syntax_hashes[chunk.chunk_id, format_attempt] = (
                        hashlib.sha256(response.text.encode("utf-8")).hexdigest() if known_syntax else None)
                session.reject_format(chunk.chunk_id, feedback)
            if format_attempt > format_retries:
                if trace is not None and format_attempt > 1:
                    trace.event("format_retry", "failed", chunk_id=chunk.chunk_id,
                                format_attempt=format_attempt, details=exc.validation_artifact)
                    trace.stage = "validation"
                raise
            # Only bounded structural feedback is sent; never recycle invalid raw values.
            request = _regeneration_request(request, feedback)
            if trace is not None:
                trace.event("format_retry", "retry", chunk_id=chunk.chunk_id,
                            format_attempt=request.format_attempt, details=exc.validation_artifact)
            continue
        if session is not None:
            session.complete(chunk.chunk_id, response)
        return raw, responses
    raise AssertionError("Unreachable format retry state")  # pragma: no cover


def _validate_cached_responses(task: TaskSpec, session: ExecutionSession, table_inputs: dict | None = None) -> dict:
    """Check every cached response before a live resume or an offline preview."""
    checked = {}
    allowed_keys = {name for record in task.record_types.values()
                    for name in (*record.fields, *record.measurement_groups)}
    protocol = session.state.output_protocol
    for key, response in session.cached.items():
        if key in getattr(session, "format_recoveries", {}):
            from .format_recovery import merge_recovered
            checked[key], _ = merge_recovered(session.format_recoveries[key], task)
            continue
        if key.endswith(".coverage"):
            continue  # Validate using the parent's checked response and regenerated target map below.
        if key in (table_inputs or {}):
            from .table_windows import filter_window_records
            checked[key] = filter_window_records(_parse_table_response(response.text, task=task), table_inputs[key], task)
            continue
        raw = _parse_response(response.text, output_protocol=protocol, allowed_keys=allowed_keys,
                              row_relation_protocol=task.row_relation_protocol)
        _check_task_records(raw, task, trace=None, chunk_id=key, output_protocol=protocol)
        checked[key] = raw
    from .table_coverage import coverage_targets
    for key, node in session.state.nodes.items():
        if key.endswith(".coverage"):
            parent = key.removesuffix(".coverage")
            table = (table_inputs or {}).get(parent)
            if not table or parent not in checked or not coverage_targets(task, table, checked[parent]):
                raise ConfigurationError("Table reread has no verified original gap.")
            if node.status == "completed":
                from .table_windows import filter_window_records
                checked[key] = filter_window_records(_parse_table_response(session.cached[key].text, task=task), table, task)
    return checked


def _validated_automatic_response(task: TaskSpec, chunk: DocumentChunk,
                                  backend: AutomaticBackend, trace: RunTrace | None,
                                  session, table_input: dict | None = None):
    """Schedule each compatibility attempt through the shared execution ledger."""
    while True:
        route = session.route_for(chunk.chunk_id)
        attempt = session.attempt_session(chunk.chunk_id, route.route_id)
        try:
            return (yield from _validated_response(task, chunk, route.backend, trace, 0,
                                                   route.generation, attempt, table_input=table_input))
        except BackendError as exc:
            if not session.advance(chunk.chunk_id, route.route_id, exc,
                                   allow_retry=table_input is None or not isinstance(exc, InvalidResponseError)):
                raise


def _responses_for_chunks(task: TaskSpec, chunks: list[DocumentChunk], backend: ExtractionBackend,
                          trace: RunTrace | None, format_retries: int, generation: GenerationOptions,
                          session: ExecutionSession | None, table_inputs: dict,
                          coverage_checks: dict, chunk_failures: list, call_counts: dict | None,
                          resume_analysis: bool = False, keep_completed: bool = False):
    from .backends import ReplayBackend
    from .document_routing import fallback_table_id
    positional_replay = isinstance(backend, ReplayBackend)
    by_id = {chunk.chunk_id: chunk for chunk in chunks}

    def record_failure(key, exc):
        chunk = session.chunks[key] if session is not None else by_id[key]
        receipt = {"chunk_id": key, "kind": "table" if key.removesuffix(".coverage") in table_inputs else "prose",
                   "code": exc.code, "body_segments": [span.model_dump() for span in
                                                        (chunk.body_segments or chunk.segments)]}
        if table_id := fallback_table_id(key):
            receipt.update(kind="table_fallback", table_id=table_id)
        chunk_failures.append(receipt)
        if trace is not None:
            trace.event("extraction", "chunk_failed", **receipt)

    if session is None:
        def read_plain(key):
            chunk = by_id[key]
            if trace is not None:
                trace.write_json(f"chunks/{chunk.chunk_id}.json", chunk.model_dump(mode="json"))
            raw, responses = yield from _validated_response(task, chunk, backend, trace, format_retries, generation,
                                                           table_input=table_inputs.get(key), call_counts=call_counts)
            return (chunk, raw, responses), ()

        yield from dispatch_chunks(by_id, read_plain, record_failure, positional_replay=positional_replay,
                                   isolate_inline=fallback_table_id, keep_completed=keep_completed)
        return
    # Validate ALL reused content before making any new call, even when an
    # earlier pending leaf precedes a damaged cached leaf in document order.
    checked = _validate_cached_responses(task, session, table_inputs)
    replacement = session.transport_retry
    session.event("started", **session.summary())

    def split_leaf(key):
        children = session.subdivide(key)
        if key in table_inputs:
            from .document_routing import table_input_for_chunk
            for child in children:
                table_inputs[child] = table_input_for_chunk(session.text, session.chunks[child], session.structure)
                if trace is not None:
                    trace.write_json(f"tables/{child}/input.json", table_inputs[child])
        return children

    if replacement and replacement.split:
        split_leaf(replacement.chunk_id)

    def read_leaf(key):
        chunk = session.chunks[key]
        node = session.state.nodes[key]
        selected = replacement is not None and replacement.allows(key)
        if node.parallel_unconfirmed and not selected:
            record_failure(key, BackendError("A previous submission has no confirmed outcome.",
                                             attempts=0, code="outcome_unknown"))
            return None, ()
        if replacement is not None and not selected and key not in checked:
            if node.status != "quarantined":
                record_failure(key, BackendError("Unrelated work retained during targeted transport recovery.",
                                                 attempts=0, code=node.error_code or "not_selected"))
            return None, ()
        if (not selected and fallback_table_id(key) and node.status == "failed" and node.calls and not node.parallel_not_sent
                and node.error_code not in {"truncated_response", "call_budget_exhausted"}):
            record_failure(key, BackendError("Retaining the previous review-only table failure.",
                                             attempts=0, code=node.error_code))
            return None, ()
        if session.state.nodes[key].status == "quarantined" and not session.can_retry_prose_gap(key):
            return None, ()
        if trace is not None:
            trace.write_json(f"chunks/{chunk.chunk_id}.json", chunk.model_dump(mode="json"))
        if key in checked:
            session.reused += 1
            session.event("reused", chunk_id=key)
            if key in getattr(session, "format_recoveries", {}):
                chunk = DocumentChunk.model_validate(session.format_recoveries[key]["source_chunk"])
            return (chunk, checked[key], [session.cached[key]]), ()
        try:
            # A saved truncation has already spent its call. Resume the split,
            # including when the truncated call was a format regeneration.
            if session.state.nodes[key].error_code == "truncated_response":
                if trace is not None:
                    trace.stage = "model_response"
                raise InvalidResponseError("Resume the saved truncated chunk by subdivision when possible.",
                                           attempts=0, code="truncated_response")
            if (not selected and key in table_inputs and session.state.nodes[key].calls and not session.table_retry_allowed(key)
                    and not session.state.nodes[key].parallel_not_sent):
                raise InvalidResponseError("This table already has a failed or interrupted reservation. Inspect its saved response; resume will not resend it.",
                                           attempts=0, code="table_call_already_reserved")
            if isinstance(backend, AutomaticBackend):
                raw, responses = yield from _validated_automatic_response(task, chunk, backend, trace, session,
                                                                         table_input=table_inputs.get(key))
            else:
                raw, responses = yield from _validated_response(task, chunk, backend, trace, 0 if selected else format_retries,
                                                               generation, session, table_input=table_inputs.get(key))
        except Exception as exc:
            failed_stage = trace.stage if trace is not None else None
            session.failed(key, exc)
            node = session.state.nodes[key]
            if isinstance(exc, BackendError) and node.status == "quarantined" and node.prose_gap.retry_status == "exhausted":
                return None, ()
            if (not isinstance(backend, AutomaticBackend) and task.statement_protocol == "source-v2"
                    and isinstance(exc, InvalidResponseError) and key not in table_inputs and not fallback_table_id(key)):
                from .prose_syntax_retry import split_verified_syntax_failure
                children = split_verified_syntax_failure(session, key)
                if children:
                    return None, children
                if node.status == "quarantined":
                    return None, ()
            if (not selected or replacement.split) and isinstance(exc, BackendError) and exc.code == "truncated_response":
                children = split_leaf(key)
                if children:
                    return None, children
                if trace is not None:
                    trace.stage = failed_stage
            saved_stage = trace.stage if trace is not None else None
            if not fallback_table_id(key):
                session.event("stopped", **session.summary())
            if trace is not None:
                trace.stage = saved_stage
            raise
        return (chunk, raw, responses), ()

    keys = session.processing_order()
    # The original policy spends on outstanding primary work (including any
    # subdivisions or format retries it needs) before an old optional gap retry.
    gap_keys = session.resumed_prose_gaps
    for group in ([key for key in keys if key not in gap_keys], [key for key in keys if key in gap_keys]):
        yield from dispatch_chunks(group, read_leaf, record_failure, positional_replay=positional_replay,
                                   isolate_inline=fallback_table_id, keep_completed=keep_completed)
    if table_inputs and task.input_materials and coverage_checks is not None:
        yield from _reread_table_gaps(task, session, checked, table_inputs, backend, trace, generation,
                                      coverage_checks, resume_analysis or replacement is not None, record_failure)
    session.save()
    session.event("finished", **session.summary())


def _reread_table_gaps(task, session, checked, table_inputs, backend, trace, generation,
                       checks, resume_analysis, record_failure):
    from .table_coverage import coverage_targets, filter_reread, remaining_targets
    from .table_windows import filter_window_records

    for parent in session.leaves():
        table = table_inputs.get(parent)
        if not table or session.retry_tables or parent not in session.cached:
            continue
        first = checked.get(parent)
        if first is None:
            first = filter_window_records(_parse_table_response(session.cached[parent].text, task=task), table, task)
        targets = coverage_targets(task, table, first)
        if not targets:
            continue
        check = checks[parent] = {"targets": targets, "remaining": remaining_targets(targets, first)}
        key = parent + ".coverage"
        node = session.state.nodes.get(key)
        if key not in checked and node and node.calls:
            check["status"] = node.error_code or "interrupted"
            if node.parallel_unconfirmed or node.coverage_failure:
                record_failure(key, BackendError("The coverage reread has no confirmed outcome.",
                                                 attempts=0, code="outcome_unknown" if node.parallel_unconfirmed
                                                 else check["status"]))
            session.finish_interrupted_coverage(key, check["status"])
            continue
        if key not in checked and session.state.calls_used >= session.state.max_model_calls:
            check["status"] = "budget_exhausted"
            continue
        if key not in checked and resume_analysis:
            # Saved verification jobs identify observations by the frozen extraction.
            # Preserve their ledger and the previously reported gap on analysis resume.
            check["status"] = "retained_for_verification_resume"
            continue
        chunk = session.coverage_job(parent)
        local = table_inputs[key] = {**table, "coverage_targets": targets}
        if trace:
            trace.write_json(f"tables/{key}/input.json", local)
        if key in checked:
            parsed, responses = checked[key], [session.cached[key]]
            session.reused += 1
        else:
            session.event("table_coverage_reread", chunk_id=key, target_fields=list(targets))
            adapter, ledger, options = backend, session, generation
            if isinstance(backend, AutomaticBackend):
                route = session.route_for(key)
                adapter, ledger, options = route.backend, session.attempt_session(key, route.route_id), route.generation
            try:
                parsed, responses = run_inline(_validated_response(task, chunk, adapter, trace, 0, options,
                                                                  ledger, table_input=local))
            except BackendError as exc:
                if current_run() is not None and not isinstance(exc, InvalidResponseError):
                    session.state.nodes[key].coverage_failure = True
                session.failed(key, exc)
                session.finish_interrupted_coverage(key, exc.code)
                if not isinstance(exc, InvalidResponseError):
                    if current_run() is None:
                        raise
                    record_failure(key, exc)
                check["status"] = exc.code
                continue
        parsed, repeats = filter_reread(parsed, targets, first, table)
        check["ignored_repeats"] = repeats
        check["ignored_repeat_count"] = len(repeats)
        check.update(remaining=remaining_targets(targets, parsed), reread_chunk=key)
        check["status"] = "unresolved" if check["remaining"] else "reported"
        yield chunk, parsed, responses


def _model_environment(env_file, trace, api_key, api_key_env, model_options, fallback):
    """Bind redaction before model configuration or caller-owned trace errors can expose input."""
    from .envconfig import load_env_file

    option_name = model_options.get("api_key_env") if isinstance(model_options, Mapping) else None
    backup = fallback if isinstance(fallback, ModelConnection) else None
    names = (api_key_env, option_name, backup.api_key_env if backup is not None else None)
    if trace is not None:
        trace.add_secrets(api_key, backup.api_key if backup is not None else None)
        trace.add_env_secrets(os.environ, *names)
    if env_file is None:
        return dict(os.environ)
    environment = load_env_file(env_file)
    if trace is not None:
        trace.add_env_secrets(environment, *names)
    return environment


def _selected_backend(
    model: str, *, environment: Mapping[str, str], env_file_used: bool, api_key: str | None,
    api_key_env: str | None, base_url: str | None, region: str | None,
    model_options: Mapping[str, Any] | None, generation: GenerationOptions | None,
    format_retries: int, trace: RunTrace | None, fallback: ModelConnection | None = None,
) -> tuple[ExtractionBackend, GenerationOptions]:
    """Resolve the opt-in model shortcut without changing backend injection."""
    # Import lazily: the public package imports this module before the registry.
    from .envconfig import connection_env_prefix
    from .providers import resolve_model_config, resolve_model_credentials
    from .registry import default_registry

    if model_options is not None and not isinstance(model_options, Mapping):
        raise ConfigurationError("model_options must be a mapping of backend configuration overrides.")
    overrides = dict(model_options or {})
    allowed = {
        "base_url", "api_key_env", "timeout", "read_timeout", "tls_mode", "max_attempts", "structured_output",
        "generation", "provider_options", "output_token_parameter",
    }
    if set(overrides) - allowed:
        raise ConfigurationError(
            "Unsupported model_options field; select the model with model= and use format_retries= separately."
        )
    if generation is not None:
        configured_generation = overrides.get("generation", {})
        if not isinstance(configured_generation, Mapping):
            raise ConfigurationError("model_options generation must be a mapping.")
        overrides["generation"] = {
            **configured_generation, **generation.model_dump(exclude_none=True),
        }
    for name, value in (("api_key_env", api_key_env), ("base_url", base_url)):
        if value is not None:
            overrides[name] = value
    overrides["format_retries"] = format_retries
    from .providers import available_models
    effective_url = overrides.get("base_url")
    if model not in available_models() and effective_url is not None:
        if region is not None:
            raise ConfigurationError("Use the explicit API address for a region on the automatic entry point.")
        automatic_options = dict(overrides)
        automatic_options.pop("format_retries", None)
        automatic_options.pop("base_url", None)
        automatic_options.pop("api_key_env", None)
        try:
            primary = ModelConnection(base_url=effective_url, model=model, api_key=api_key,
                                      api_key_env=overrides.get("api_key_env", f"{connection_env_prefix(environment)}_API_KEY"))
        except (ValueError, TypeError):
            raise ConfigurationError("Supply a valid API address, model name and credential binding.") from None
        backend = build_automatic_backend(primary, fallback=fallback, trace=trace,
                                          environment=environment, overrides=automatic_options)
        selected = backend.routes[backend.preferred_route_id].config
        if trace is not None:
            trace.write_json("backend.json", {
                "backend": "automatic", "selection_mode": "automatic", "model": model,
                "structured_output": selected.structured_output, "output_protocol": "flat-v1",
                "generation": selected.generation.model_dump(mode="json"),
                "format_retries": format_retries, "max_attempts": 1,
                "api_key_configured": True, "env_file_used": env_file_used,
            })
        return backend, selected.generation
    if fallback is not None:
        raise ConfigurationError("A fallback connection requires a raw model name and explicit base_url; existing preset calls retain their fixed behavior.")
    config = resolve_model_config(model, environment=environment, overrides=overrides, region=region)
    key = resolve_model_credentials(config, environment, api_key=api_key)
    if trace is not None:
        trace.add_secrets(key)
    backend = default_registry().create(config.adapter, config=config, api_key=key, trace=trace)
    if trace is not None:
        trace.write_json("backend.json", {
            "backend": backend.name, "adapter": config.adapter, "model": config.model,
            "model_id": model, "selection_mode": "preset", "timeout": config.timeout,
            "read_timeout": config.read_timeout,
            "max_attempts": config.max_attempts, "api_key_configured": bool(key),
            "env_file_used": env_file_used, "structured_output": config.structured_output,
            "format_retries": config.format_retries,
            "generation": config.generation.model_dump(mode="json"),
            "output_token_parameter": config.output_token_parameter,
            "tls_mode": config.tls_mode,
        })
    return backend, config.generation


def configure_observation_task(task, *, row_subject=None, dataset_row_subject=None, row_relation_evidence=None,
                               observation_protocol=None, resume_from=None, replay=False):
    """Bind live prompts to the task before fingerprints, validation, or request creation."""
    if row_subject and task.input_materials:
        task = task.model_copy(update={"row_subject": row_subject})
    if row_relation_evidence and (not task.row_subject or task.input_materials is None):
        raise ConfigurationError("row_relation_evidence requires a field_list task with a table subject.")
    if observation_protocol not in (None, "legacy", "source-v1", "source-v2"):
        raise ConfigurationError("observation_protocol must be legacy, source-v1, or source-v2.")
    if task.input_materials is None:
        if observation_protocol in ("source-v1", "source-v2"):
            raise ConfigurationError("Source statements require a field_list task.")
        return task
    saved = None
    if resume_from:
        from .execution import _checkpoint_path
        previous = _checkpoint_path(resume_from).parent.parent / "task.json"
        if previous.is_file():
            saved = load_task(previous)
    return observation_protocol_task(
        task, dataset_row_subject=dataset_row_subject, observation_protocol=observation_protocol,
        row_relation_evidence=row_relation_evidence, replay=replay, resuming=bool(resume_from), saved=saved)


@parallel_inputs
def extract(
    text: str | Document | list[str | Document] | None = None,
    task: TaskSpec | dict[str, Any] | list[TaskSpec | dict[str, Any]] | None = None,
    *,
    input_path: str | Path | None = None,
    recursive: bool = False,
    mineru_executable: str | Path | None = None,
    pdf_backend: str = "pipeline",
    ocr_language: str = "ch",
    pdf_method: str = "auto",
    max_concurrency: int | None = None,
    prompt_description: str | None = None,
    field_list: dict[str, str] | None = None,
    columns: list[str] | dict[str, str] | None = None,
    row_definition: str | None = None,
    field_types: dict | None = None,
    examples: list[dict[str, Any]] | None = None,
    backend: ExtractionBackend | None = None,
    model: str | None = None,
    api_key: str | None = None,
    api_key_env: str | None = None,
    base_url: str | None = None,
    env_file: str | Path | None = None,
    region: str | None = None,
    model_options: Mapping[str, Any] | None = None,
    fallback: ModelConnection | None = None,
    source_name: str | None = None,
    max_chunk_chars: int = 6000,
    table_rows_per_chunk: int = 12,
    trace: RunTrace | None = None,
    output_dir: str | Path | None = None,
    progress: str | None = None,
    format_retries: int = 0,
    generation: GenerationOptions | None = None,
    execution: ExecutionOptions | None = None,
    resume_from: str | Path | None = None,
    recover_format_from: str | Path | None = None,
    backend_identity: str | None = None,
    context: ContextOptions | None = None,
    table_mode: str = "auto",
    retry_tables: bool = False,
    retry_unknown_chunk: str | None = None,
    split_unknown_table: str | None = None,
    retry_prose_syntax: bool = False,
    table_subject: str | None = None,
    row_relation_evidence: bool | None = None,
    observation_protocol: str | None = None,
    prepare_field_types: bool | None = None,
    max_analysis_calls: int = 12,
    recovery_call_limit: int | None = None,
    analysis_max_steps: int = 4,
    analysis_input_budget: int = 48000,
    analysis_resume_from: str | Path | None = None,
    retry_analysis_jobs: list[str] | None = None,
    dataset_options: dict | None = None,
) -> ExtractionResult | list[ExtractionJobResult]:
    """Extract candidates. Matching evidence does not establish factual validity.

    Lists run each document/task combination and return job results in input order.
    input_path accepts one PDF, Markdown, UTF-8 text file or directory.
    Folders return ordered job results. Set recursive=True to include subdirectories.
    max_concurrency limits all simultaneous model calls in this invocation.

    Supply either ``task`` or ``prompt_description`` and a complete ``field_list``
    mapping target names to definitions. Optional annotated ``examples`` guide
    the model without changing the target list. Simple tasks compile offline
    to observations with entity, value, unit and conditions; only value is
    business-required. Validation runs before credentials or backend setup.

    An unsplittable source-v2 prose chunk with two confirmed JSON syntax failures
    is recorded in ``result.prose_gaps``. Other chunks continue, and an incomplete
    result carries a format error status. Requested document analysis waits until
    these gaps have been filled. Backends receive source text.
    ``output_dir`` saves result.json, report.md and diagnostics in a new or
    empty run directory. It owns progress and trace lifecycle, including failure
    checkpoints. It cannot be combined with a caller-owned ``trace``. Without
    output_dir, an optional caller trace keeps its existing lifecycle: its owner
    calls ``finish`` after saving the result. ``progress`` accepts normal, quiet
    or verbose; output_dir defaults to normal, other calls remain silent.
    ``format_retries=1`` permits one additional generation for a locally invalid
    response per prose chunk and per bounded verification job. Each generation
    uses its stage's cumulative budget; the default is zero. Previously failed
    verification jobs require explicit ``retry_analysis_jobs=["verify-0021"]``
    when resuming, and only eligible tail failures can be selected.

    Pass either an existing ``backend`` or ``model="provider:model-id"``. The
    latter resolves service presets and credentials, optionally from an explicit
    ``env_file``. ``model_options`` supplies advanced configuration overrides;
    explicit ``generation`` controls override only their non-None values. The
    Model-selected calls use the CLI execution defaults, including a bounded
    call ledger. Backend injection retains its existing defaults unless output_dir
    is supplied, and does not read credentials.
    Recognized tables use route A and are delivered in ``table_results`` without
    prose deduplication. ``table_mode="text"`` explicitly uses the older prose
    protocol for tables, including replay of old prose-protocol responses.

    ``table_subject`` enables an additional document-level model analysis that
    binds unchanged observations to source-supported objects. Describe what one
    table row represents. Its separate cumulative ``max_analysis_calls`` budget
    includes decisions and model-requested search/read steps; no hidden HTTP retries.
    On a fresh run, an explicit ``recovery_call_limit`` pools the initial
    extraction and analysis allocations and any additional reread allowance.
    Truncation splits and format regenerations can displace unread primary
    work into the pool. The combined limit must cover
    both initial allocations and preserves up to one full verification job.
    ``analysis_max_steps`` limits each verification job. ``analysis_input_budget``
    bounds serialized model-request UTF-8 bytes, not tokens; source passages are
    read on demand instead of repeatedly sending the whole document.
    Live field_list extraction requests source-reported versus inferred meaning and
    use. A row subject also requests the direct owner's links to that row. Raw
    ReplayBackend answers default to the legacy protocol unless a versioned task
    or observation_protocol="source-v2" selects the current format. source-v1
    reconstructs earlier source-statement requests. Explicit
    row_relation_evidence=True selects the earlier evidence-v1 relation format.
    ``result.analysis`` and saved analysis tables are model proposals, not expert
    acceptance. Simple tasks are required. Original extraction JSON and checkpoint
    formats are unchanged; historical analysis checkpoints keep their old policy.
    On resume, retry_unknown_chunk authorizes at most one potentially duplicate
    charge for the named lost response. Other uncached work remains pending.
    Alternatively, split_unknown_table authorizes smaller table requests
    within the explicit remaining limit, without resending the parent.
    The resulting frozen observations are also assembled offline in
    ``result.dataset``. ``dataset_options`` may specify identity_fields, subject_label_field,
    row_subject and field_policies. An output directory includes both CSV views
    and their JSON provenance under ``dataset/``.
    """
    if recover_format_from is not None and resume_from is not None:
        raise ConfigurationError("Choose either recover_format_from or resume_from.")
    prior = resume_from or recover_format_from
    targeted = retry_unknown_chunk is not None or split_unknown_table is not None
    if targeted and backend_identity is not None:
        raise ConfigurationError("Transport replacement requires automatic endpoint identity, without backend_identity.")
    if targeted and (resume_from is None or retry_tables or retry_prose_syntax or retry_analysis_jobs
                     or recovery_call_limit is not None or (retry_unknown_chunk is not None and split_unknown_table is not None)):
        raise ConfigurationError("A targeted transport replacement requires resume_from without other retries.")
    if prior is not None and trace is not None and trace.directory is not None:
        check_resume_paths(prior, [trace.directory])
    console = None
    directory = None
    owns_trace = False
    environment = None
    try:
        if trace is not None and backend is None and model is not None:
            environment = _model_environment(env_file, trace, api_key, api_key_env, model_options, fallback)
        if trace is not None and (output_dir is not None or progress is not None):
            raise ConfigurationError("Pass output_dir/progress or a caller-owned trace, not both.")
        if progress is not None and progress not in ("normal", "quiet", "verbose"):
            raise ConfigurationError("progress must be normal, quiet or verbose.")
        task = resolve_task(task, prompt_description=prompt_description,
                            field_list=field_list, examples=examples, field_types=field_types,
                            columns=columns, row_definition=row_definition)
        from .dataset_io import run_row_options
        dataset_options = run_row_options(task, dataset_options, table_subject, prior)
        if input_path is not None:
            from .input_paths import default_path_output, load_source
            from .run_output import prepare_run_directory
            path = Path(input_path)
            source_directory = None
            if path.suffix.lower() == ".pdf":
                if trace is None:
                    if output_dir is None:
                        naming_trace = RunTrace(None)
                        environment = _model_environment(env_file, naming_trace, api_key, api_key_env, model_options, fallback)
                        routes = backend.routes.values() if isinstance(backend, AutomaticBackend) else ()
                        naming_trace.add_secrets(getattr(backend, "_api_key", None),
                                                 *(getattr(route.backend, "_api_key", None) for route in routes))
                        output_dir = default_path_output(path, [naming_trace._mask_text(task.name)],
                                                         article=naming_trace._mask_text(path.stem))
                        output_dir.mkdir(parents=True, exist_ok=False)
                    directory = prepare_run_directory(output_dir, resume_from=prior)
                    source_directory = directory / "source"
                elif trace.directory is not None:
                    source_directory = trace.directory / "source"
                else:
                    raise ConfigurationError("PDF conversion with a caller-owned trace requires a trace directory.")
            text = load_source(path, source_directory, prior=prior, executable=mineru_executable,
                               backend=pdf_backend, language=ocr_language, method=pdf_method)
        from .field_planning import inherited_preparation, account_preparation, missing_types, prepare_types
        preparation_receipt = None
        if resume_from is not None:
            task, preparation_receipt = inherited_preparation(task, resume_from)
        task = configure_observation_task(task, row_subject=table_subject, row_relation_evidence=row_relation_evidence,
                                          dataset_row_subject=(dataset_options or {}).get("row_subject"),
                                          observation_protocol=observation_protocol, resume_from=resume_from,
                                          replay=getattr(backend, "mode", None) == "replay")
        if table_subject is not None:
            validate_analysis_request(text, task, table_subject, max_analysis_calls,
                                      max_steps=analysis_max_steps, input_budget=analysis_input_budget)
        elif analysis_resume_from is not None:
            raise ConfigurationError("analysis_resume_from requires table_subject.")
        if analysis_resume_from is not None and resume_from is None:
            raise ConfigurationError("analysis_resume_from requires the matching extraction resume_from checkpoint.")
        if retry_analysis_jobs is not None and (
                not isinstance(retry_analysis_jobs, list)
                or any(not isinstance(key, str) or not re.fullmatch(r"verify-[0-9]{4,}", key)
                       for key in retry_analysis_jobs)
                or len(set(retry_analysis_jobs)) != len(retry_analysis_jobs)):
            raise ConfigurationError("retry_analysis_jobs must be a list of distinct verification job IDs.")
        if retry_analysis_jobs and (resume_from is None or table_subject is None):
            raise ConfigurationError("retry_analysis_jobs requires matching resume_from and table_subject.")
        if table_mode not in {"auto", "text"}:
            raise ConfigurationError("table_mode must be auto or text.")
        if type(retry_tables) is not bool:
            raise ConfigurationError("retry_tables must be a boolean.")
        if type(retry_prose_syntax) is not bool or retry_prose_syntax and resume_from is None:
            raise ConfigurationError("retry_prose_syntax requires an explicit boolean and a matching resume checkpoint.")
        if retry_tables and (resume_from is None or table_mode != "auto"):
            raise ConfigurationError("retry_tables requires resume_from and automatic table routing.")
        if any(type(value) is not int or value < 1 for value in (max_chunk_chars, table_rows_per_chunk)):
            raise ConfigurationError("Chunk character and table-row limits must be positive integers.")
        if context is not None and not isinstance(context, ContextOptions):
            raise ConfigurationError("context must be a ContextOptions instance.")
        from .contextual_chunking import extraction_context
        context = (ContextOptions.model_validate(context.model_dump()) if context is not None
                   else extraction_context(task, resume_from=resume_from))
        if execution is None and (prior is not None or model is not None or output_dir is not None):
            execution = ExecutionOptions()
        if execution is not None:
            if not isinstance(execution, ExecutionOptions):
                raise ConfigurationError("execution must be an ExecutionOptions instance.")
            execution = ExecutionOptions.model_validate(execution.model_dump())
        recovery_allowance = 0
        if recovery_call_limit is not None:
            if prior is not None or table_subject is None or execution is None or execution.max_model_calls is None:
                raise ConfigurationError("recovery_call_limit requires a fresh run with table_subject and explicit max_model_calls.")
            if type(recovery_call_limit) is not int or recovery_call_limit < execution.max_model_calls + max_analysis_calls:
                raise ConfigurationError("recovery_call_limit must cover both initial generation budgets.")
            recovery_allowance = recovery_call_limit - execution.max_model_calls - min(max_analysis_calls, analysis_max_steps)
        if prior is not None and output_dir is None and (trace is None or trace.directory is None):
            raise ConfigurationError("Resuming extraction needs a new output_dir or persistent RunTrace directory.")
        if type(format_retries) is not int or format_retries not in (0, 1):
            raise ConfigurationError("format_retries must be 0 or 1.")
        if generation is not None and not isinstance(generation, GenerationOptions):
            raise ConfigurationError("generation must be a GenerationOptions instance or None.")
        try:
            options = GenerationOptions.model_validate(generation.model_dump()) if generation is not None else GenerationOptions()
        except ValidationError:
            raise ConfigurationError("generation contains invalid controls.") from None
        selection = (model, api_key, api_key_env, base_url, env_file, region, model_options, fallback)
        if backend is not None:
            if any(value is not None for value in selection):
                raise ConfigurationError("Pass either backend= or model= with its configuration, not both.")
        elif model is None:
            raise ConfigurationError("Provide backend= or a provider:model identifier in model=.")
        if output_dir is not None or progress is not None:
            from .progress import ConsoleProgress
            from .run_output import prepare_run_directory

            if output_dir is not None and directory is None:
                directory = prepare_run_directory(output_dir, resume_from=prior)
            console = ConsoleProgress(progress or "normal")
            trace = RunTrace(directory / "diagnostics" if directory is not None else None,
                             secrets=[api_key] if api_key else [], on_event=console)
            owns_trace = True
        if trace is not None and (dataset_options or {}).get("row_policy") in ("formal", "research"):
            protocol = dataset_options["row_policy"] + "-v1"
            trace.write_json("row-contract.json", {"protocol": protocol, "options": dataset_options,
                                                   "analysis_requested": table_subject is not None}, atomic=True)
        if backend is None:
            if environment is None:
                environment = _model_environment(env_file, trace, api_key, api_key_env, model_options, fallback)
            backend, options = _selected_backend(
                model, environment=environment, env_file_used=env_file is not None, api_key=api_key, api_key_env=api_key_env,
                base_url=base_url, region=region, model_options=model_options,
                generation=options if generation is not None else None,
                format_retries=format_retries, trace=trace, fallback=fallback,
            )
        infer_types = model is not None if prepare_field_types is None else prepare_field_types
        should_prepare = bool(infer_types and prior is None and task.statement_protocol == "source-v2"
                              and missing_types(task))
        if should_prepare:
            account_preparation(execution, 1)
        elif preparation_receipt:
            execution = account_preparation(execution, preparation_receipt["calls_reserved"])
        resume_analysis = False
        if table_subject is not None:
            routes = [route.backend for route in backend.routes.values()] if isinstance(backend, AutomaticBackend) else [backend]
            if any(getattr(route, "max_attempts", 1) != 1 for route in routes):
                raise ConfigurationError("Document analysis requires max_attempts=1; each request has one budget reservation.")
            resume_analysis = check_analysis_resume(
                text.text if isinstance(text, Document) else text, task,
                backend=backend, generation=options, table_subject=table_subject,
                max_calls=max_analysis_calls, resume_from=resume_from,
                label_field=(dataset_options or {}).get("subject_label_field"),
                analysis_resume_from=analysis_resume_from, backend_identity=backend_identity,
                max_steps=analysis_max_steps, input_budget=analysis_input_budget,
                format_retries=format_retries, retry_failed_jobs=retry_analysis_jobs,
                replay_only=targeted,
            ) is not None
        if preparation_receipt is not None and trace is not None:
            trace.write_json("field-preparation.json", preparation_receipt, atomic=True)
        if should_prepare:
            preparation_receipt = {}
            limit = execution.max_model_calls - 1 if execution and execution.max_model_calls else None
            task = prepare_types(task, backend, generation=options, trace=trace, receipt=preparation_receipt, limit=limit)
            execution = account_preparation(execution, preparation_receipt["calls_reserved"])
        execution_summary = {}
        result = _extract(
            text, task, backend=backend, source_name=source_name,
            max_chunk_chars=max_chunk_chars, table_rows_per_chunk=table_rows_per_chunk,
            trace=trace, format_retries=format_retries, generation=options,
            execution=execution, resume_from=resume_from, backend_identity=backend_identity, context=context,
            table_mode=table_mode, retry_tables=retry_tables, retry_prose_syntax=retry_prose_syntax, execution_summary=execution_summary,
            recovery_allowance=recovery_allowance, retry_unknown_chunk=retry_unknown_chunk,
            split_unknown_table=split_unknown_table,
            resume_analysis=resume_analysis, recover_format_from=recover_format_from,
            keep_completed=table_subject is not None,
        )
        can_verify = (not result.prose_gaps and not result.chunk_failures
                      or only_table_fallback_failures(result.format_status, result.chunk_failures, result.prose_gaps)
                      or bool(result.candidates) or any(t.candidates for t in result.table_results))
        if table_subject is not None and can_verify:
            from .analysis import build_analysis

            # Preserve successful extraction even if analysis is interrupted.
            if trace is not None:
                trace.write_json("extraction-result.json", result.model_dump(mode="json"))
            prior_analysis = analysis_resume_from
            if prior_analysis is None and resume_from is not None:
                from .execution import _checkpoint_path
                prior = _checkpoint_path(resume_from).parent.parent / "analysis/checkpoint.json"
                if prior.is_file():
                    prior_analysis = prior
            recovery = None
            if recovery_call_limit is not None:
                prepared = preparation_receipt["calls_reserved"] if preparation_receipt else 0
                charged = execution_summary["calls_reserved"]
                recovery = {"combined_limit": recovery_call_limit, "preparation_reserved": prepared,
                            "extraction_borrowed": max(0, charged - execution.max_model_calls)}
                max_analysis_calls = min(max_analysis_calls, recovery_call_limit - prepared - charged)
            result.analysis = build_analysis(
                text.text if isinstance(text, Document) else text, result,
                table_subject=table_subject, backend=backend, generation=options,
                trace=trace, max_calls=max_analysis_calls, resume_from=prior_analysis,
                label_field=(dataset_options or {}).get("subject_label_field"),
                backend_identity=backend_identity,
                extraction_reserved=execution_summary.get("calls_reserved"),
                **({"recovery": recovery} if recovery is not None else {}),
                **({"replay_only": True} if targeted else {}),
                max_steps=analysis_max_steps, input_budget=analysis_input_budget,
                format_retries=format_retries, retry_failed_jobs=retry_analysis_jobs,
            )
        have_observations = result.analysis is not None and "observations" in result.analysis
        if have_observations or dataset_options is not None or (table_subject is not None and (result.prose_gaps or result.chunk_failures)):
            from .dataset import assemble_dataset
            source = text.text if isinstance(text, Document) else text
            result.dataset = assemble_dataset(source, result.model_dump(mode="json"),
                                              result.analysis, **(dataset_options or {}))
        if directory is not None:
            from .run_output import save_run_result

            save_run_result(result, directory, trace)
        elif owns_trace:
            trace.finish(result.model_dump(mode="json"), analysis=result.analysis)
        return result
    except (Exception, KeyboardInterrupt) as exc:
        if trace is not None:
            trace.fail(exc)
        raise
    finally:
        if console is not None:
            console.close()
            if console.mode != "quiet" and directory is not None and trace is not None:
                console._write(trace._mask_text(f"Run output: {directory}"))
                checkpoint = directory / "diagnostics/execution/checkpoint.json"
                if checkpoint.is_file():
                    console._write(trace._mask_text(f"Resume checkpoint: {checkpoint}"))
                    console._write("To resume in Python, keep the same inputs and model, set resume_from to this "
                                   "checkpoint and output_dir to a new directory; additional model calls may occur.")


def validate_analysis_request(text: str | Document, task: TaskSpec,
                              table_subject: str, max_calls: int, *,
                              max_steps: int = 4, input_budget: int = 48000) -> None:
    """Fail before extraction/network use for unsupported analysis inputs."""
    from .analysis import validate_analysis_options
    validate_analysis_options(text.text if isinstance(text, Document) else text, task, table_subject, max_calls,
                              max_steps=max_steps, input_budget=input_budget)


def check_analysis_resume(text, task, *, backend, generation, table_subject, max_calls,
                          resume_from=None, analysis_resume_from=None,
                          backend_identity=None, extraction_reserved=None,
                          max_steps=4, input_budget=48000, format_retries=0, retry_failed_jobs=None,
                          label_field=None, replay_only=False):
    """Check the analysis cache alongside an already validated extraction resume."""
    from .analysis import build_analysis
    from .execution import _checkpoint_path
    if resume_from is None:
        if retry_failed_jobs:
            raise ConfigurationError("Retrying verification jobs requires an extraction resume checkpoint.")
        return None
    root = _checkpoint_path(resume_from).parent.parent
    prior = Path(analysis_resume_from) if analysis_resume_from is not None else root / "analysis/checkpoint.json"
    if not prior.exists() and analysis_resume_from is None:
        if retry_failed_jobs:
            raise ConfigurationError("Retrying verification jobs requires a saved analysis checkpoint.")
        return None
    try:
        payload = _load_json((root / "extraction-result.json").read_text(encoding="utf-8"))
        saved = ExtractionResult.model_validate(payload)
    except (OSError, ValueError, TypeError):
        raise ConfigurationError("Analysis resume needs the original extraction-result.json snapshot.") from None
    if saved.task.model_dump(mode="json") != task.model_dump(mode="json"):
        raise ConfigurationError("Analysis resume task differs from the extraction snapshot.")
    return build_analysis(text, saved, table_subject=table_subject, backend=backend,
                          generation=generation, max_calls=max_calls, resume_from=prior,
                          backend_identity=backend_identity, check_only=True, replay_only=replay_only,
                          label_field=label_field,
                          extraction_reserved=extraction_reserved,
                          max_steps=max_steps, input_budget=input_budget,
                          format_retries=format_retries, retry_failed_jobs=retry_failed_jobs)


def _extract(
    text: str | Document,
    task: TaskSpec | dict[str, Any],
    *,
    backend: ExtractionBackend,
    source_name: str | None,
    max_chunk_chars: int,
    table_rows_per_chunk: int,
    trace: RunTrace | None,
    format_retries: int,
    generation: GenerationOptions,
    execution: ExecutionOptions | None = None,
    resume_from: str | Path | None = None,
    recover_format_from: str | Path | None = None,
    backend_identity: str | None = None,
    context: ContextOptions | None = None,
    table_mode: str = "auto",
    retry_tables: bool = False,
    retry_prose_syntax: bool = False,
    resume_analysis: bool = False,
    keep_completed: bool = False,
    execution_summary: dict | None = None,
    recovery_allowance: int = 0,
    retry_unknown_chunk: str | None = None,
    split_unknown_table: str | None = None,
) -> ExtractionResult:
    run = ExtractionRun(text, task, backend, trace, source_name=source_name, table_mode=table_mode)
    text, source_name, spec = run.document.text, run.document.source_name, run.task
    context = context or ContextOptions()
    chunk_structure = run.structure if run.document.structure or context.mode != "none" or run.routed_tables else None
    if trace is not None:
        trace.event("chunking", "started", max_chunk_chars=max_chunk_chars, table_rows_per_chunk=table_rows_per_chunk)
    session = None
    automatic = isinstance(backend, AutomaticBackend)
    if execution is None and (automatic or run.routed_tables or spec.statement_protocol == "source-v2" and format_retries):
        execution = ExecutionOptions()
    if execution is not None:
        prepare = prepare_execution
        if automatic:
            if retry_prose_syntax:
                raise ConfigurationError("Prose syntax recovery requires the original single backend.")
            if recover_format_from is not None:
                raise ConfigurationError("Format recovery requires a single named backend.")
            from .automatic_execution import prepare_automatic_execution
            prepare = prepare_automatic_execution
        session = prepare(text, spec, backend, generation, execution, max_chars=max_chunk_chars,
                                    table_rows_per_chunk=table_rows_per_chunk, format_retries=format_retries,
                                    source_name=source_name, backend_identity=backend_identity, trace=trace,
                                    resume_from=resume_from, context=context, structure=chunk_structure,
                                    table_mode=table_mode, retry_tables=retry_tables,
                                    **({"retry_prose_syntax": True} if retry_prose_syntax else {}),
                                    **({"recover_format_from": recover_format_from} if recover_format_from is not None else {}))
        session.recovery_allowance = recovery_allowance
        chunks = [session.chunks[key] for key in session.state.roots]
    else:
        chunks = chunk_document(text, max_chars=max_chunk_chars, table_rows_per_chunk=table_rows_per_chunk,
                                context=context, structure=chunk_structure)
    run.route_tables(session.chunks.values() if session is not None else chunks)
    table_inputs = run.table_inputs
    if retry_unknown_chunk is not None or split_unknown_table is not None:
        from .transport_recovery import plan_retry
        session.transport_retry = plan_retry(session, retry_unknown_chunk or split_unknown_table, backend,
                                             generation, table_inputs, split=split_unknown_table is not None)
    run.validate_plan(chunks, context, max_chunk_chars, leaf_count=len(session.leaves()) if session else None)
    coverage_checks = {}
    chunk_failures = run.chunk_failures
    processed = _responses_for_chunks(
        spec, chunks, backend, trace, format_retries, generation, session, table_inputs=table_inputs,
        coverage_checks=coverage_checks, chunk_failures=chunk_failures, call_counts=None if session else run.counts,
        resume_analysis=resume_analysis, keep_completed=keep_completed)
    if current_run() is not None or session is not None and session.processing_order() != session.leaves():
        # Retries are requested last. Keep candidate IDs and deduplication in source
        # order, including on the next resume when every response may be cached.
        completed = list(processed)
        keys = session.leaves() if session is not None else [chunk.chunk_id for chunk in chunks]
        order = {key: index for index, key in enumerate(keys)}
        processed = sorted(completed, key=lambda item: order.get(item[0].chunk_id, len(order)))
        chunk_failures.sort(key=lambda item: order.get(item["chunk_id"], len(order)))
    for chunk, raw, responses in processed:
        for earlier in responses[:-1]:
            run.model = earlier.model or run.model
        run.add(chunk, raw, responses[-1])
    for table_result in run.table_results:
        if table_result.chunk_id in coverage_checks:
            table_result.evidence["coverage_reread"] = coverage_checks[table_result.chunk_id]
    chunk_count = len(chunks) - len(chunk_failures)
    prose_gaps = session.summary().get("prose_gaps", []) if session is not None else []
    if session is not None:
        final_chunks = [session.chunks[key] for key in session.leaves()]
        final_coverage = coverage_report(text, final_chunks, max_chars=max_chunk_chars)
        if trace is not None:
            if prose_gaps or chunk_failures:
                from .contextual_chunking import merge_spans
                processed_spans = merge_spans([span for chunk in final_chunks if chunk.chunk_id in session.cached
                                               for span in (chunk.body_segments or chunk.segments)])
                final_coverage["processed_body_characters"] = sum(s.end - s.start for s in processed_spans)
                final_coverage["prose_gaps"] = prose_gaps
                if chunk_failures:
                    final_coverage["chunk_failures"] = chunk_failures
            trace.write_json("coverage.json", {"stage": "final", **final_coverage})
        chunk_count = len(session.cached)
        run.counts.update(attempts=session.state.request_attempts, responses=session.state.response_count,
                          usage=session.state.usage)
        run.model = session.state.model or run.model
    if execution_summary is not None:
        execution_summary["calls_reserved"] = session.state.calls_used if session is not None else run.counts["attempts"]
    return run.finish(chunk_count, prose_gaps=prose_gaps, provenance=session.provenance_dump() if automatic else None)
