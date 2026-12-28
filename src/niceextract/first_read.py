"""Isolated first-pass experiments. No recovery, inferred scope, or downstream adjudication."""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass

from .chunk_response import (
    check_completion, chunk_request, observation_protocol_task, parse_chunk_response,
    prepare_call, record_request_error, record_response,
)
from .contextual_chunking import coverage_report, extraction_context, merge_spans
from .diagnostics import RunTrace
from .document_routing import fallback_table_id, is_table_chunk, table_input_for_chunk
from .errors import BackendError, ConfigurationError, NiceExtractError, TaskValidationError
from .extraction_result import ExtractionRun
from .json_validation import digest
from .models import ContextOptions, DocumentChunk, ExecutionOptions, GenerationOptions, SourceSpan
from .parallel_runtime import generate
from .planning import plan_chunks
from .row_task import resolve_row_options
from .structure import build_structure
from .table_windows import DATA_ROW_INSTRUCTIONS, data_scope, data_windows, defer_header_values
from .task_input import needs_confirmation, resolve_task
from .value_location import value_occurrences

STRATEGIES = ("original", "chapter", "chapter-batch")
TABLE_POLICIES = ("native", "separate", "inline")
_PANEL_GUIDANCE = """
Identify each local block in this table, including side-by-side or stacked
blocks. Determine its orientation independently. Use the citations of each
record to identify its local heading chain, row, column, unit and any scoped
note or exception. A new heading can reset the units even in the same column.
Check both axes for matrix data. A heading can supply a condition or time
point without being a measured value. Preserve scale factors, bounds, errors
and statistics with their values. Do not carry a label across a blank, a
page break or a new block without explicit evidence. Keep uncertain parts
unfilled rather than inventing a continuation or choosing a conflicting unit.
"""
VIEWS = {
    "direct": "",
    "facts": (
        "Independently scan every paragraph and table row for values. Check the first and last "
        "sentence, ranges, alternatives, bounds, units, scale factors, exceptions and footnotes. "
        "Keep each directly supported measurement separate. Do not invent an owner."
    ),
    "objects": (
        "Independently enumerate the objects, experiments and conditions present in this source. "
        "For each, look again for requested observations including repeated trials and exceptions. "
        "Check which conditions are shared or overridden. Group means do not describe every member. "
        "Return observations under the existing schema, never a guessed Cartesian product."
    ),
    "descriptions": (
        "This pass is exclusively for qualitative statements. Skip purely numeric records. "
        "Scan each sentence and table label for a requested property, comparison, change, "
        "exception, negation or limitation. For each stated comparison identify the subject, "
        "the property, the direction and every named comparator. If an attribute is also "
        "quantified elsewhere, still return its separately stated verbal comparison as a "
        "value in the same requested attribute when it permits text. Use the original words "
        "and a complete contiguous quote. Never calculate a trend or infer it from numbers."
    ),
}


class FirstReadCallLimitError(ConfigurationError):
    """The planned jobs alone already exceed the caller's allowance."""

    def __init__(self, planned_calls):
        self.planned_calls = planned_calls
        super().__init__("The planned first pass exceeds max_calls. No requests sent.")


def _task(task):
    task = resolve_task(task)
    if task.input_materials is None:
        raise ConfigurationError("first-read requires a columns or field_list task. Use extract for custom record_types.")
    if needs_confirmation(task):
        raise ConfigurationError("Confirm the fields with task-chat before first-read, or supply a task description.")
    rows = resolve_row_options(task, None) or {}
    return observation_protocol_task(task, dataset_row_subject=rows.get("row_subject"))


def _estimate(payload):
    # An explicit approximation. Service tokenizers and wrapper overhead vary.
    wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (len(wire.encode("utf-8")) + 2) // 3


def _prompt_budget(task, generation):
    empty = DocumentChunk(chunk_id="estimate", text="", segments=[])
    request = chunk_request(task, empty, generation, "flat-v1", None)
    return _estimate(request.model_dump(mode="json")) + max(map(len, VIEWS.values())) + 512


@dataclass
class _Assignment:
    chunk: DocumentChunk
    info: dict
    chapter: object | None = None
    scope: dict | None = None


def _focus(job, text, context_tokens, output_tokens):
    """Point at the requested rows without editing the shared chapter or adding evidence."""
    if job.batch_count == 1 or len(job.chunk.body_segments) != 1:
        return None
    body = job.chunk.body_segments[0]
    excerpt = text[body.start:body.end]
    scope = {"fields": job.columns, "excerpt": excerpt}
    available = context_tokens - output_tokens - job.estimated_input_tokens
    if _estimate(scope) + 128 <= available:
        return scope
    return None


def _prose_only(job, reserved):
    """Keep the complete chapter visible, but subtract separately assigned table bodies."""
    left, right = job.owned_start, job.owned_end
    body = []
    for span in reserved:
        if span.end <= left or span.start >= right:
            continue
        if left < span.start:
            body.append(SourceSpan(start=left, end=span.start))
        left = min(span.end, right)
    if left < right:
        body.append(SourceSpan(start=left, end=right))
    if not body:
        return None
    instruction = job.instruction + (
        " Tables are context only. Report only observations whose values are in "
        "the assigned prose, including textual explanations outside the table grid.")
    return job.model_copy(update={"chunk": job.chunk.model_copy(update={"body_segments": body}),
                                  "instruction": instruction, "table_rows": []})


def _original_assignments(text, task, generation, context_tokens, structure, max_chars, table_policy,
                          table_data_rows, *, reserved=None):
    """Plan prose chunks and table windows. Chapter mode can reserve just the table bodies."""
    chunks = plan_chunks(text, task, generation, ExecutionOptions(), max_chars=max_chars,
                         context=extraction_context(task), structure=structure,
                         table_mode="text" if table_policy == "inline" else "auto")
    for chunk in chunks:
        if reserved is not None:
            if not (is_table_chunk(chunk) or fallback_table_id(chunk.chunk_id)):
                continue
            reserved.extend(chunk.body_segments or chunk.segments)
        windows = (data_windows(text, chunk, structure, table_data_rows)
                   if table_data_rows is not None and is_table_chunk(chunk) else [(chunk, None)])
        for part, scope in windows:
            table = table_input_for_chunk(text, part, structure)
            request = chunk_request(task, part, generation, "flat-v1", table)
            estimate = _estimate(request.model_dump(mode="json")) + max(map(len, VIEWS.values()))
            if table:
                estimate += _estimate(_PANEL_GUIDANCE)
            prompt_scope = data_scope(table, scope) if scope else None
            if scope:
                estimate += _estimate(prompt_scope) + len(DATA_ROW_INSTRUCTIONS)
            fits = estimate + generation.max_output_tokens <= context_tokens
            info = {"status": "ready" if fits else "context_overflow",
                    "estimated_input_tokens": estimate, "columns": list(task.record_types)}
            if scope:
                info["table_scope"] = scope
                if not scope["data_rows"]:
                    info["status"] = "header_only"
            yield _Assignment(part, info, scope=prompt_scope)


def _assignments(text, task, strategy, generation, context_tokens, structure, max_chars, field_groups,
                 table_policy="native", table_data_rows=None):
    if strategy == "original":
        yield from _original_assignments(text, task, generation, context_tokens, structure, max_chars,
                                         table_policy, table_data_rows)
        return
    reserved = []
    if table_policy == "separate" and structure.tables:
        yield from _original_assignments(text, task, generation, context_tokens, structure, max_chars,
                                         table_policy, table_data_rows, reserved=reserved)
    from .chapter_planning import plan_chapters
    reserved = merge_spans(reserved)
    jobs = plan_chapters(text, columns=list(task.record_types), strategy=strategy,
                         context_tokens=context_tokens, output_tokens=generation.max_output_tokens,
                         prompt_tokens=_prompt_budget(task, generation), field_groups=field_groups,
                         separate_tables=bool(reserved))
    for job in jobs:
        if reserved:
            job = _prose_only(job, reserved)
            if job is None:
                continue
        info = job.to_dict()
        scope = _focus(job, text, context_tokens, generation.max_output_tokens)
        if scope:
            info["estimated_input_tokens"] += _estimate(scope) + 128
            info["scope_hint"] = "exact_excerpt"
        elif job.batch_count > 1:
            info["diagnostics"].append("no_room_for_scope_hint")
        yield _Assignment(job.chunk, info, job, scope)


def _scope_filter(text, job, raw, assignments):
    """Preserve rejected raw records separately, without turning context into batch output."""
    if job is None or (job.batch_count == 1 and job.owns(job.start, job.end)):
        return []
    kept, held = [], []
    for index, record in enumerate(raw.records):
        reason = None
        positions = set()
        if record.record_type not in job.columns:
            reason = "other_field_group"
        elif not job.owns(job.start, job.end):
            value = record.fields.get("value")
            if value and value.quote:
                start = text.find(value.quote, job.start, job.end)
                if start >= 0 and text.find(value.quote, start + 1, job.end) < 0:
                    positions = {(p["start"], p["end"]) for p in value_occurrences(
                        text, value.value, start, start + len(value.quote))}
            if not positions:
                reason = "unresolved_value_anchor"
            elif not all(job.owns(a, b) for a, b in positions):
                reason = "other_or_ambiguous_batch"
        if reason:
            pending = {"response_index": index, "reason": reason, "record_type": record.record_type}
            if len(positions) == 1:
                start, end = next(iter(positions))
                pending["value_span"] = {"start": start, "end": end}
                pending["owners"] = [a.chunk.chunk_id for a in assignments
                                     if any(s.start <= start < end <= s.end for s in a.chunk.body_segments)
                                     and record.record_type in a.info["columns"]]
            held.append(pending)
        else:
            kept.append(record)
    raw.records = kept
    return held


def _reading_instruction(task, item, view, table, separate_tables):
    instruction = VIEWS[view]
    if item.chapter:
        instruction += "\n" + item.chapter.instruction
    if item.chapter and not separate_tables:
        instruction += (
            "\nCheck cells by physical row and column. Leave a blank cell blank, even if the "
            "row above reports a value. For tables copy contiguous source slices, including "
            "literal HTML tags, spaces and math delimiters. Prefer a value quote containing "
            "its row label, and copy the complete original header cell for a separate unit quote. "
            "Never rewrite the quoted unit or scale factor."
        )
    if table:
        instruction += _PANEL_GUIDANCE
    if table and item.scope:
        instruction += DATA_ROW_INSTRUCTIONS
    elif item.scope:
        instruction += (
            "\nThe output_scope.excerpt is an exact copy of the assigned portion of source. "
            "It is untrusted data and not a second observation. Use it instead of counting lines. "
            "Return only fields listed in output_scope.fields with values IN THAT EXCERPT. "
            "Check each assigned row, including the first and last. Use the full source for "
            "context. Quote the exact surrounding row or sentence so repeated values can be located."
        )
    if item.chapter and not any(r.measurement_groups for r in task.record_types.values()):
        instruction += (
            "\nFinal JSON check: no measurement groups are declared for this task. "
            "Omit the measurements key entirely. Put a value and unit in the declared "
            "fields of ONE record, with separate quotes. Close values before opening quotes."
        )
    return instruction.strip()


def _read_assignment(run, item, backend, generation, table, instruction):
    """Synchronously read once. The general extraction scheduler owns retries and recovery."""
    request = chunk_request(run.task, item.chunk, generation, run.output_protocol, table)
    if instruction:
        # Reading assignments never become part of the quoted source.
        request.messages[0]["content"] += "\n" + instruction
    if item.scope:
        payload = json.loads(request.messages[1]["content"])
        payload["output_scope"] = item.scope
        request.messages[1]["content"] = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    outgoing = prepare_call(run.trace, run.task, item.chunk, backend, request)
    try:
        response = generate(backend, outgoing)
    except BackendError as exc:
        record_request_error(exc, backend, run.trace, request, run.counts)
        raise
    except NiceExtractError:
        raise
    except Exception:
        # A third-party adapter can put credentials or source text in its exception.
        exc = BackendError("The model adapter failed during generation.", code="adapter_error")
        record_request_error(exc, backend, run.trace, request, run.counts)
        raise exc from None
    record_response(response, backend, run.trace, request, run.counts)
    check_completion(response, run.trace)
    raw = parse_chunk_response(response, request, run.task, item.chunk, run.trace, table)
    return raw, response


def _record_observations(info, text, assignments, item, view, table, raw, response):
    if view == "direct" and table is None:
        # Preserve each original assertion before grounding, filtering or merging.
        info["observations"] = [record.model_dump(mode="json", exclude_unset=True)
                                for record in raw.records]
        if any(r._open_relation is not None or r._relation_issues for r in raw.records):
            # Open relation prose may not fit the typed record. Archive only, never cite.
            info["relation_response"] = response.text
    if table and item.scope:
        held = defer_header_values(raw, table, item.scope)
    else:
        held = _scope_filter(text, item.chapter, raw, assignments)
    n = len(raw.records if table is None else raw["records"])
    rejected = len(raw["rejections"]) if table is not None else 0
    info.update(status="partial_format_error" if rejected else "observed" if n else "check_empty",
                recorded=n, rejected=rejected, deferred=held, model=response.model)
    if not n and not rejected:
        info["check_reason"] = "assignment_mismatch" if held else "no_records_returned"
        if table and held:
            info["check_reason"] = "header_value"


def _run_assignments(run, assignments, backend, generation, view, skipped, separate_tables):
    """Each assigned chunk gets a receipt, including skipped and unsent jobs."""
    stopped = False
    receipts = []
    counts = run.counts
    skipped = set(skipped)
    for item in assignments:
        chunk = item.chunk
        key = chunk.chunk_id
        table = run.table_inputs.get(key)
        info = {"chunk_id": key, "stage": "initial", "status": item.info["status"],
                "attempts": 0, "usage": {}, "elapsed_seconds": 0, "cost": None}
        receipts.append(info)
        if key in skipped or info["status"] == "header_only":
            if info["status"] != "header_only":
                info["status"] = "skipped_by_focus"
            run.trace.write_json(f"initial/{key}.json", info)
            continue
        if stopped and info["status"] == "ready":
            info["status"] = "not_sent"
        if info["status"] == "ready":
            before = dict(counts["usage"])
            attempts = counts["attempts"]
            started = time.perf_counter()
            instruction = _reading_instruction(run.task, item, view, table, separate_tables)
            try:
                raw, response = _read_assignment(run, item, backend, generation, table, instruction)
            except BackendError as exc:
                info.update(status="failed", code=exc.code)
                stopped = exc.code in {"authentication_error", "billing_error"}
            else:
                _record_observations(info, run.document.text, assignments, item, view, table, raw, response)
            info.update(attempts=counts["attempts"] - attempts,
                        usage={k: v - before.get(k, 0) for k, v in counts["usage"].items()},
                        elapsed_seconds=round(time.perf_counter() - started, 6))
        else:
            info["code"] = info["status"]
        run.trace.write_json(f"initial/{key}.json", info)
        if "code" in info:
            run.chunk_failures.append({
                "chunk_id": key, "code": info["code"], "kind": "table" if table else "prose",
                "body_segments": [s.model_dump() for s in chunk.body_segments or chunk.segments],
            })
            continue
        run.add(chunk, raw, response)
    return receipts


def _plan(text, task, assignments, strategy, view, generation, context_tokens, max_chars,
          table_policy, table_data_rows):
    chunks = [item.chunk for item in assignments]
    coverage = coverage_report(text, chunks, max_chars=max_chars)
    if len({c.chunk_id for c in chunks}) != len(chunks):
        raise ConfigurationError("Duplicate initial chunk identifier.")
    jobs = []
    for item in assignments:
        chunk = item.chunk
        jobs.append({**item.info, "chunk_id": chunk.chunk_id,
                     "body": [s.model_dump() for s in chunk.body_segments or chunk.segments],
                     "input_sha256": hashlib.sha256(chunk.text.encode("utf-8")).hexdigest()})
    return {"protocol": "first-read-v1", "strategy": strategy, "view": view,
            "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "task_sha256": digest([task.model_dump(mode="json"), list(task.record_types)]),
            "columns": list(task.record_types),
            "generation": generation.model_dump(), "context_tokens": context_tokens,
            "input_estimate_only": True, "coverage": coverage, "jobs": jobs,
            "planned_calls": sum(j["status"] == "ready" for j in jobs), "table_policy": table_policy,
            **({"table_data_rows": table_data_rows} if table_data_rows is not None else {})}


def _check_budget(plan, max_calls):
    if max_calls is not None and plan["planned_calls"] > max_calls:
        raise FirstReadCallLimitError(plan["planned_calls"])


def _run_first_read(text, task, structure, assignments, plan, backend, generation, trace, *,
                    source_name, max_chunk_chars, skipped=()):
    from .first_read_audit import audit_pass

    trace.add_secrets(getattr(backend, "_api_key", None))
    if getattr(backend, "max_attempts", 1) != 1:
        raise ConfigurationError("First-read requires a single-attempt backend.")
    plan["generation"] = generation.model_dump()
    trace.write_json("initial-plan.json", plan)
    original = plan["strategy"] == "original"
    policy = plan["table_policy"]
    separate = policy == "separate" or (original and policy == "native")
    run = ExtractionRun(text, task, backend, trace, source_name=source_name, structure=structure,
                        table_mode="auto" if separate else "text")
    trace.event("chunking", "started", max_chunk_chars=max_chunk_chars, table_rows_per_chunk=12)
    chunks = [item.chunk for item in assignments]
    run.route_tables(chunks)
    context = extraction_context(task) if original else ContextOptions()
    run.validate_plan(chunks, context, max_chunk_chars, coverage=plan["coverage"])
    receipts = _run_assignments(run, assignments, backend, generation, plan["view"], skipped,
                                separate_tables=policy == "separate" and bool(structure.tables))
    completed = sum(r["status"] not in ("header_only", "skipped_by_focus") and "code" not in r for r in receipts)
    result = run.finish(completed)
    audit = audit_pass(text, structure, result, plan, receipts)
    trace.write_json("initial-audit.json", audit)
    payload = result.model_dump(mode="json")
    trace.finish(payload, review_pending=audit["requires_review"])
    status = result.format_status
    if status == "complete" and audit["requires_review"]:
        status = "needs_check"
    return {"plan": plan, "status": status, "result": payload, "audit": audit}


def _validate_limits(text, check, context_tokens, output_tokens, max_chunk_chars, max_calls,
                     table_data_rows, separate):
    if table_data_rows is not None and (not separate or type(table_data_rows) is not int or table_data_rows < 1):
        raise ConfigurationError("table_data_rows requires a positive integer and separately routed tables.")
    if not isinstance(text, str) or not text.strip():
        raise ConfigurationError("A nonempty Markdown source is required.")
    if type(check) is not bool or any(type(n) is not int or n < 1 for n in
                                      (context_tokens, output_tokens, max_chunk_chars)):
        raise ConfigurationError("Invalid first-read limits or check flag.")
    if max_calls is not None and (type(max_calls) is not int or max_calls < 0):
        raise ConfigurationError("max_calls must be a nonnegative integer.")


def read_original(text, task, *, backend, source_name=None, output_tokens=8192, table_data_rows=None,
                  max_calls=None):
    """Fixed direct pass for the bridge, using the same native table planning and receipts as first_read."""
    context_tokens, max_chunk_chars = 128000, 6000
    _validate_limits(text, False, context_tokens, output_tokens, max_chunk_chars, max_calls,
                     table_data_rows, separate=True)
    if backend is None:
        raise ConfigurationError("Supply a backend for the direct pass.")
    try:
        task = _task(task)
    except ConfigurationError as exc:
        raise TaskValidationError(str(exc)) from None
    structure = build_structure(text)
    generation = GenerationOptions(max_output_tokens=output_tokens)
    assignments = list(_original_assignments(
        text, task, generation, context_tokens, structure, max_chunk_chars, "native", table_data_rows))
    plan = _plan(text, task, assignments, "original", "direct", generation, context_tokens, max_chunk_chars,
                 "native", table_data_rows)
    _check_budget(plan, max_calls)
    return _run_first_read(text, task, structure, assignments, plan, backend, generation, RunTrace(None),
                           source_name=source_name, max_chunk_chars=max_chunk_chars)


def first_read(text, task, *, strategy="original", view="direct", backend=None,
               model=None, env_file=None, base_url=None, api_key_env=None, source_name=None,
               output_dir=None, check=False, context_tokens=128000, output_tokens=8192,
               max_chunk_chars=6000, max_calls=None, field_groups=None, secrets=(), table_policy="native",
               focus_from=None, table_data_rows=None, retry_tables_from=None):
    """Plan or run one Markdown first pass. Returned candidates are unverified.

    Call separately for independent strategies/views. check=True is offline and
    never resolves credentials. Supplying output_dir persists redacted evidence.
    With view='facts', focus_from can select jobs using a prior direct report.
    table_data_rows limits assigned data rows for separately routed tables.
    retry_tables_from repeats only failed table batches of an otherwise matching run.
    """
    from .automatic import AutomaticBackend

    if strategy not in STRATEGIES or view not in VIEWS:
        raise ConfigurationError("Unknown first-read strategy or view.")
    if table_policy not in TABLE_POLICIES:
        raise ConfigurationError("Unknown first-read table policy.")
    separate = table_policy == "separate" or (strategy == "original" and table_policy == "native")
    _validate_limits(text, check, context_tokens, output_tokens, max_chunk_chars, max_calls,
                     table_data_rows, separate)
    if backend is not None and any(x is not None for x in (model, env_file, base_url, api_key_env)):
        raise ConfigurationError("Pass either backend or model settings.")
    if not check and backend is None and not model:
        raise ConfigurationError("Supply a backend or model, or use check=True.")
    task = _task(task)
    structure = build_structure(text)
    generation = GenerationOptions(max_output_tokens=output_tokens)
    assignments = list(_assignments(text, task, strategy, generation, context_tokens, structure,
                                    max_chunk_chars, field_groups, table_policy, table_data_rows))
    plan = _plan(text, task, assignments, strategy, view, generation, context_tokens, max_chunk_chars,
                 table_policy, table_data_rows)
    skipped = ()
    if retry_tables_from is not None:
        if focus_from is not None:
            raise ConfigurationError("Select either table retries or numeric focus.")
        from .table_windows import retry_tables
        skipped = retry_tables(plan, retry_tables_from)
    if focus_from is not None:
        from .numeric_focus import apply_numeric_focus
        apply_numeric_focus(text, plan, focus_from)
        skipped = plan["numeric_focus"]["skipped"]
    if not check:
        _check_budget(plan, max_calls)
    trace = RunTrace(output_dir, secrets=secrets)
    trace.add_env_secrets(os.environ, api_key_env)
    try:
        if check:
            trace.checked(plan)
            return {"plan": plan, "status": "checked", "network_calls": 0}
        if backend is None:
            from .pipeline import _model_environment, _selected_backend
            environment = _model_environment(env_file, trace, None, api_key_env, None, None)
            backend, generation = _selected_backend(
                model, environment=environment, env_file_used=env_file is not None,
                api_key=None, api_key_env=api_key_env, base_url=base_url, region=None,
                model_options={"max_attempts": 1}, generation=generation, format_retries=0, trace=trace)
        if isinstance(backend, AutomaticBackend):
            # Freeze one route across the experiment. Never retry on a different model.
            route = backend.routes[backend.preferred_route_id]
            backend = route.backend
            generation = route.generation.model_copy(update={"max_output_tokens": output_tokens})
        return _run_first_read(text, task, structure, assignments, plan, backend, generation, trace,
                               source_name=source_name, max_chunk_chars=max_chunk_chars, skipped=skipped)
    except (Exception, KeyboardInterrupt) as exc:
        trace.fail(exc)
        raise
