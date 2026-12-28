"""Freeze only returned, located evidence. Full text is for integrity checks, never inference."""
import re

from .candidate_validation import _validate_candidate
from .chunk_response import parse_table_response
from .contextual_chunking import enrich_chunk, extraction_context
from .document_routing import table_input_for_chunk
from .documents import Document
from .errors import ConfigurationError, NiceExtractError
from .evidence import is_missing
from .first_read import _task
from .first_read_audit import audit_pass, supports_candidate_digests
from .identity import can_ground_fields
from .json_validation import digest
from .models import ContextOptions, DocumentChunk, ExtractionResult, SourceSpan
from .observation_ledger import first_observations, table_record_id
from .structure import build_structure
from .table_attribution import supports_attribution
from .table_routes import evaluate_route
from .table_windows import defer_header_values, filter_window_records


_FINISHED = {"observed", "check_empty", "partial_format_error"}


def _check_report(document, task, reading):
    plan, audit = reading["plan"], reading["audit"]
    result = ExtractionResult.model_validate(reading["result"])
    if (plan["protocol"] != "first-read-v1" or plan["view"] != "direct" or plan["strategy"] != "original"
            or plan.get("table_policy") == "inline" or "table_retry" in plan
            or plan["source_sha256"] != document.text_sha256 or result.source.sha256 != document.text_sha256
            or result.source.character_count != len(document.text) or result.task != task
            or plan["columns"] != list(task.record_types)
            or plan["task_sha256"] != digest([task.model_dump(mode="json"), list(task.record_types)])):
        raise ValueError
    expected = audit_pass(document.text, document.structure, result, plan, audit["jobs"])
    # The original dev9 reports predate all three attributes. Do not allow
    # current reports to disable consistency checks by deleting their digests.
    if result.package_version == "0.1.0a6.dev9" and "table_policy" not in plan:
        for key in ("plan_sha256", "evidence_sha256", "table_policy"):
            expected.pop(key)
    records_by_id = {item["id"]: item for item in audit["records"]}
    if (digest(expected) != digest(audit) or len(audit["records"]) != result.run.candidate_count
            or len(records_by_id) != len(audit["records"])):
        raise ValueError
    jobs = {}
    failures = []
    origins = {key for record in audit["records"] for key in record["origin"]}
    for job, receipt in zip(plan["jobs"], audit["jobs"], strict=True):
        key, status = job["chunk_id"], receipt["status"]
        body = [SourceSpan.model_validate(s) for s in job["body"]]
        if (key != receipt["chunk_id"] or key in jobs or receipt["stage"] != "initial"
                or not re.fullmatch(r"(?:chapter|chunk|prose|table|fallback)-[0-9]+(?:\.[0-9]+)*", key)
                or not body or any(not s.start < s.end <= len(document.text) for s in body)):
            raise ValueError
        if status in _FINISHED:
            if (job["status"] != "ready" or "code" in receipt or (status == "check_empty" and receipt["recorded"])
                    or (status == "partial_format_error") != bool(receipt["rejected"])
                    or (status == "observed" and (not receipt["recorded"] or
                        (key not in origins and not key.startswith("fallback-"))))):
                raise ValueError
        elif status in {"failed", "not_sent", "context_overflow"}:
            if job["status"] != ("context_overflow" if status == "context_overflow" else "ready"):
                raise ValueError
            failures.append((key, receipt["code"], job["body"]))
        elif status not in {"header_only", "skipped_by_focus"} or job["status"] != status:
            raise ValueError
        jobs[key] = job, receipt
    if (not jobs or sum(r["status"] in _FINISHED for _, r in jobs.values()) != result.run.chunk_count
            or bool(failures) != (result.format_status in {"partial_execution", "failed_execution"})
            or failures != [(r["chunk_id"], r["code"], r["body_segments"]) for r in result.chunk_failures]):
        raise ValueError
    return result, jobs, records_by_id


def _check_table(document, task, table, job, receipt, *, attribution):
    """Replay from the saved model reply; table dictionaries lack content IDs."""
    spans = [SourceSpan.model_validate(s) for s in job["body"]]
    text = document.text
    base = DocumentChunk(chunk_id=table.chunk_id, text="".join(text[s.start:s.end] for s in spans),
                         segments=spans, body_segments=spans)
    policy = extraction_context(task) if task.statement_protocol == "source-v2" else ContextOptions(mode="structure")
    chunk = enrich_chunk(text, base, document.structure, policy)
    source = table_input_for_chunk(text, chunk, document.structure)
    if (not source or table.table_id != source["table_id"] or table.response.finish_reason not in (None, "stop")
            or receipt["status"] not in _FINISHED):
        raise ValueError
    if source["entries"] != table.evidence["table_input"]["entries"]:
        raise ValueError
    parsed = filter_window_records(parse_table_response(table.response.text, task=task), source, task)
    scope = job.get("table_scope")
    held = defer_header_values(parsed, source, scope, pair_labels=attribution) if scope else []
    checked = evaluate_route("A", parsed, source, task.model_dump(mode="json"))
    if (table.parsed != parsed or table.rejections != parsed["rejections"] or receipt["deferred"] != held
            or len(table.rejections) != receipt["rejected"] or len(table.candidates) != receipt["recorded"]
            or len(table.candidates) != len(checked["candidates"])):
        raise ValueError

    # Recompute all flags. A prior release may have missed a panel conflict.
    for saved, replay in zip(table.candidates, checked["candidates"], strict=True):
        if attribution and any(saved.get(k) != replay.get(k) for k in ("issues", "value_role", "scope", "fields")):
            raise ValueError
        for key in ("original_records", "resolved_fields", "resolved_anchors", "values", "record_type",
                    "resolved_scope_sources"):
            if saved.get(key) != replay.get(key):
                raise ValueError
    return checked["candidates"]


def _prose_bindings(candidate, cite, *, pinned, pending):
    grounded = can_ground_fields(candidate.fields)
    if not pinned and not grounded:
        # Incomplete legacy readings lack a stable content ID. Retain their values without citations.
        return {}, {"source_review"}
    fields = {}
    for key, value in candidate.fields.items():
        evidence = value.evidence
        if evidence.status == "matched":
            fields[key] = [cite(evidence.start, evidence.end, evidence.quote)]
    if pinned:
        fields["context"] = [cite(p.span.start, p.span.end, p.quote) for p in candidate.source_context]
    risk = (candidate.needs_review or not grounded or candidate.candidate_id in pending or
            candidate.row_relation_issues or any(not check.passed for check in candidate.checks))
    return fields, {"source_review"} if risk else set()


def _table_bindings(candidate, source, table_id, cite):
    fields = {}
    panels = source.get("panels", {})
    selections = {**candidate["resolved_fields"], "scope": candidate["resolved_scope_sources"]}
    for field, parts in selections.items():
        fields[field] = []
        for s in parts:
            meta = {k: s[k] for k in ("ref", "kind", "row", "column", "rowspan", "colspan") if k in s}
            if s["ref"] in panels:
                meta.update(panel=panels[s["ref"]], whole_cell=s["quote"].strip() == s["selected_quote"].strip())
            fields[field].append(cite(s["selected_start"], s["selected_end"], s["selected_quote"],
                                      table=table_id, **meta))
    issues = {i["code"] for i in candidate["issues"]}
    if "split_note" in source:
        left, gap, right = source["split_note"]
        fields["conditions"].extend(cite(table=table_id, **part) for part in (left, right))
        fields["intervening_context"] = [cite(table=table_id, **gap)]
        issues.remove("source_quote_missing")
    for role, entries in source.get("table_context", {}).items():
        fields[role] = [cite(table=table_id, **s) for s in entries]
    return fields, issues


def _freeze(document, task, prior, *, restore=False):
    # Emit facts in the original candidate order. Consume each audit ID exactly once.
    result, jobs, records_by_id = _check_report(document, task, prior)
    audit = prior["audit"]
    refs, positions, facts = {}, {}, []

    def cite(start, end, quote, **metadata):
        left, right = start, end
        if not 0 <= left < right <= len(document.text) or document.text[left:right] != quote:
            raise ValueError
        ref = positions.setdefault((left, right, digest(metadata)), f"e{len(refs) + 1}")
        refs[ref] = {"start": left, "end": right, "quote": quote, **metadata}
        return ref

    def add_fact(source, values, fields, issues, *, table="", scope=""):
        location = source["value_span"] or {}
        if not location:
            issues.add("unlocated_value")
        names = {"entity": "subject", "conditions": "conditions", "value": "value", "unit": "unit"}
        fact = {v: "" if is_missing(values.get(k)) else str(values[k]) for k, v in names.items()}
        fact.update(id=f"f{len(facts) + 1}", origin=source["id"], field=source["type"],
                    start=location.get("start"), end=location.get("end"), table=table, scope=scope,
                    refs=list(dict.fromkeys(r for group in fields.values() for r in group)),
                    bindings=fields, issues=sorted(issues))
        facts.append(fact)
        return fact

    prose = result.model_copy(update={"schema_version": "0.4"})
    pinned = supports_candidate_digests(result.package_version)
    pending = {r.candidate_id for r in result.review if r.severity == "review"}
    for candidate in result.candidates:
        if not candidate.chunk_ids or any(jobs[k][1]["status"] != "observed" for k in candidate.chunk_ids):
            raise ValueError
        _validate_candidate(document, prose, candidate)
        source = records_by_id.pop(candidate.candidate_id)
        if source["type"] != candidate.record_type or source["origin"] != candidate.chunk_ids:
            raise ValueError
        if pinned and source["candidate_sha256"] != digest(candidate.model_dump(mode="json")):
            raise ValueError
        values = {k: v.value for k, v in candidate.fields.items()}
        fields, issues = _prose_bindings(candidate, cite, pinned=pinned, pending=pending)
        add_fact(source, values, fields, issues)

    if restore and pinned:
        from .prose_location import restore_prose
        restore_prose(document.text, result, jobs, facts, cite)

    expected = [key for key, (_, r) in jobs.items() if key.startswith("table-") and r["status"] in _FINISHED]
    if expected != [t.chunk_id for t in result.table_results]:
        raise ValueError
    attribution = supports_attribution(result.package_version)
    for table in result.table_results:
        checked = _check_table(document, task, table, *jobs[table.chunk_id], attribution=attribution)
        for ordinal, candidate in enumerate(checked):
            source = records_by_id.pop(table_record_id(table.chunk_id, ordinal))
            if (source["type"] != candidate["record_type"] or source["origin"] != [table.chunk_id]
                    or source["table_record_hash"] != digest(candidate["original_records"])):
                raise ValueError
            fields, issues = _table_bindings(candidate, source, table.table_id, cite)
            fact = add_fact(source, candidate["values"], fields, issues, table=table.table_id, scope=candidate["scope"])
            if "paired_reading" in source:
                fact["paired_reading"] = source["paired_reading"]
            if candidate["issues"] and "split_note" not in source:
                fact["issue_fields"] = sorted({i.get("field") or "" for i in candidate["issues"]})
    if records_by_id:
        raise ValueError
    return {"evidence": refs, "facts": facts,
            **({"observations": first_observations(result, audit)} if restore else {}),
            "task": {"description": task.description, "fields": {k: r.description for k, r in task.record_types.items()}},
            "source_sha256": document.text_sha256, "task_sha256": audit["task_sha256"],
            "package_version": result.package_version, "protocol": "frozen-direct-v1",
            "coverage": {"jobs": audit["job_statuses"], "cells": audit["cell_statuses"],
                         "unresolved": audit["coverage"]["unresolved"], "fallbacks": audit["table_fallbacks"],
                         "deferred": audit["deferred_count"]}}


def freeze_reading(text, task, prior, *, restore=False):
    """Validate a trusted first-read run, retaining only its explicitly selected passages and cells."""
    try:
        document = Document.from_text(text, structure=build_structure(text))
        frozen = _freeze(document, _task(task), prior, restore=restore)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, StopIteration, RecursionError, NiceExtractError):
        raise ConfigurationError("Supply an intact original/direct first read with its matching source and task.") from None
    return {**frozen, "sha256": digest(frozen)}
