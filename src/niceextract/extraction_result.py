"""Ground validated responses in their original document and assemble one extraction result."""

from __future__ import annotations

import hashlib
import json
import time

from pydantic import ValidationError

from .contextual_chunking import coverage_report
from .document_routing import fallback_table_id, table_fallbacks, table_input_for_chunk
from .documents import Document
from .errors import ConfigurationError, TaskValidationError
from .evidence import check_measurement, ground_quote, is_missing, link_candidates, rule_matches
from .identity import can_ground_fields, grounded_candidate_id
from .models import (
    Candidate, CheckResult, ContextPassage, ExtractionResult, FieldValue, ReviewItem, RunInfo,
    SourceInfo, TableExtractionResult, TaskSpec,
)
from .output_protocol import output_protocol_for_backend
from .row_relations import locate_relation
from .structure import build_structure
from .task_input import task_summary


def _value_body_location(text, value_field, chunk):
    """Classify the cited value's original occurrence, independently of the owner, unit and condition."""
    from .value_location import value_occurrences
    if value_field is None:
        return "unverified"
    evidence = value_field.evidence
    spans = [*evidence.matches, *(item.span for item in evidence.source_matches)]
    positions = {(item["start"], item["end"]) for span in spans
                 for item in value_occurrences(text, value_field.value, span.start, span.end)}
    if any(body.start <= left and right <= body.end for left, right in positions for body in chunk.body_segments):
        return "body"
    if positions and all(any(part.span.start <= left and right <= part.span.end for part in chunk.context_segments)
                         for left, right in positions):
        return "context"
    return "unverified"


def _ground_fields(text, structure, chunk, ordinal, record, record_spec, trace, checks, pending):
    fields: dict[str, FieldValue] = {}
    for name, raw_field in record.fields.items():
        if trace is not None:
            trace.event("validation", "field_started", chunk_id=chunk.chunk_id, ordinal=ordinal, field=name)
        evidence = ground_quote(text, chunk, raw_field.quote, normalize=True, structure=structure)
        if trace is not None:
            trace.event("grounding", "field_checked", chunk_id=chunk.chunk_id, ordinal=ordinal,
                        field=name, status=evidence.status, matches=len(evidence.matches))
        fields[name] = FieldValue(value=raw_field.value, evidence=evidence)
        if not is_missing(raw_field.value):
            checks.append(CheckResult(code="evidence_matched", passed=evidence.status == "matched", field=name))
        if not is_missing(raw_field.value) and evidence.status != "matched":
            pending.append((
                f"evidence_{evidence.status}", name,
                "Evidence could not be located uniquely in this chunk's original source segments.", "review",
            ))
    expected = {
        name for name, field in record_spec.fields.items() if field.required
    } | set(record_spec.identity_fields) | set(record_spec.condition_fields)
    expected.update(name for name, field in record_spec.fields.items() if rule_matches(field.required_when, fields))
    field_status = {}
    for name, field_spec in record_spec.fields.items():
        empty = name not in fields or is_missing(fields[name].value)
        inapplicable = rule_matches(field_spec.not_applicable_when, fields)
        if not empty:
            field_status[name] = "reported"
        elif name in expected:
            field_status[name] = "required_missing"
            checks.append(CheckResult(code="required_field_present", passed=False, field=name))
            pending.append(("missing_required_field", name, "A required identity, condition, or task field is missing.", "review"))
        elif inapplicable:
            field_status[name] = "not_applicable"
        else:
            field_status[name] = "not_reported"
            pending.append(("missing_value", name, "The model did not report this optional field; this does not establish absence in the source.", "info"))
    measurements = {}
    for name, measurement_spec in record_spec.measurement_groups.items():
        if name not in record.measurements:
            pending.append(("measurement_missing", measurement_spec.value_field,
                            "The configured measurement group was not supplied; no token positions were inferred.", "review"))
            continue
        measurement = check_measurement(text, chunk, record.measurements[name], measurement_spec, fields,
                                        schema_version="0.4", normalize=True, structure=structure)
        measurements[name] = measurement
        for code in measurement.issues:
            pending.append((code, measurement_spec.value_field,
                            f"Measurement group {name} failed a mechanical check; inspect its context and token evidence.", "review"))
    if not any(not is_missing(field.value) for field in fields.values()):
        pending.append(("empty_record", None, "The record contains no extracted fields.", "review"))
    return fields, field_status, measurements


def _check_body_anchor(text, spec, chunk, record_spec, fields, measurements, checks, pending):
    if spec.statement_protocol == "source-v2":
        from .value_location import conflicting_coded_owner
        rival = conflicting_coded_owner(text, fields, chunk)
        if rival:
            checks.append(CheckResult(code="value_owner_conflict", field="entity", passed=False))
            pending.append(("value_owner_conflict", "entity",
                            f"The cited value statement names {rival} as a competing owner; verify direct ownership.", "review"))
    body_anchor = True
    if chunk.context_policy is not None and chunk.context_policy.mode != "none":
        if spec.statement_protocol == "source-v2":
            location = _value_body_location(text, fields.get("value"), chunk)
            body_anchor = location == "body"
            if location == "context":
                checks.append(CheckResult(code="value_only_in_context", field="value", passed=False))
            if not body_anchor:
                message = ("The cited value occurs only in auxiliary source ranges." if location == "context"
                           else "The cited value could not be located in the owned body.")
                pending.append(("value_only_in_context" if location == "context" else "value_body_location_unverified",
                                "value", message, "review"))
        else:
            eligible = set(fields) - set(record_spec.identity_fields) - set(record_spec.condition_fields)
            eligible = eligible or set(fields)
            body_anchor = any(
                not is_missing(fields[name].value) and any(
                    body.start <= span.start and span.end <= body.end
                    for span in [*fields[name].evidence.matches, *(item.span for item in fields[name].evidence.source_matches)]
                    for body in chunk.body_segments)
                for name in eligible)
        if measurements:
            body_anchor = body_anchor and all(any(
                body.start <= span.start and span.end <= body.end
                for span in measurement.value.matches for body in chunk.body_segments)
                for measurement in measurements.values())
        checks.append(CheckResult(code="body_evidence", passed=body_anchor))
        if not body_anchor and spec.statement_protocol != "source-v2":
            pending.append(("context_only_candidate", None,
                            "No observation evidence anchors this candidate in the owned body; auxiliary context is not an extraction target.", "review"))
    return body_anchor


def _candidate_id(source_hash, record_type, fields, measurements, chunk_id, ordinal):
    # Only merge readings when all reported values have exact original spans.
    if can_ground_fields(fields):
        return grounded_candidate_id(source_hash, record_type, fields, measurements), True
    identity = {
        "source": source_hash, "record_type": record_type,
        "fields": {name: value.model_dump() for name, value in sorted(fields.items())},
        "chunk_id": chunk_id, "ordinal": ordinal,
    }
    if measurements:
        identity["measurements"] = {name: group.model_dump() for name, group in sorted(measurements.items())}
    encoded = json.dumps(identity, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return "candidate-" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24], False


def _merge_candidate(prior, record, receipts, chunk, text, body_anchor, review):
    identifier = prior.candidate_id
    if prior.statement_basis != record.statement_basis:
        prior.statement_basis = "unknown"
    if prior.reported_use != record.reported_use:
        prior.reported_use = "unspecified"
    if prior.source_property != record.source_property:
        prior.source_property = None
    if record.value_role is not None and prior.value_role != record.value_role:
        prior.value_role = "unknown" if prior.value_role is not None else record.value_role
    if record.property_scope is not None and prior.property_scope != record.property_scope:
        prior.property_scope = "unknown" if prior.property_scope is not None else record.property_scope
    prior.row_relations.extend(r for r in receipts if r not in prior.row_relations)
    prior.row_relation_issues.extend(r for r in record._relation_issues if r not in prior.row_relation_issues)
    if prior.name_handling != record.name_handling and record.name_handling is not None:
        prior.name_handling = "uncertain" if prior.name_handling else record.name_handling
    for item in chunk.context_segments:
        passage = ContextPassage(role=item.role, span=item.span, quote=text[item.span.start:item.span.end])
        if passage not in prior.source_context:
            prior.source_context.append(passage)
    if body_anchor and any(check.code == "body_evidence" and not check.passed for check in prior.checks):
        prior.checks = [check for check in prior.checks if check.code not in {"body_evidence", "value_only_in_context"}]
        prior.checks.append(CheckResult(code="body_evidence", passed=True))
        cleared = {"context_only_candidate", "value_only_in_context", "value_body_location_unverified"}
        review[:] = [item for item in review if not (item.candidate_id == identifier and item.code in cleared)]
        prior.needs_review = any(item.candidate_id == identifier and item.severity == "review" for item in review)
    if chunk.chunk_id not in prior.chunk_ids:
        prior.chunk_ids.append(chunk.chunk_id)


class ExtractionRun:
    """One document's validated inputs, counters and grounded results. No backend calls or retries."""

    def __init__(self, text, task, backend, trace, *, source_name, table_mode, structure=None):
        self.started = time.perf_counter()
        output_protocol = output_protocol_for_backend(backend)
        if trace is not None:
            trace.write_json("output-protocol.json", {"output_protocol": output_protocol,
                             "legacy_offline_replay": output_protocol == "native-v1"})
        mode = getattr(backend, "mode", "replay" if backend.name == "replay" else "live")
        if mode not in ("live", "replay"):
            raise ConfigurationError("Backend mode must be 'live' or 'replay'.")
        if trace is not None:
            trace.event("document", "started")
        if isinstance(text, Document):
            document = Document.model_validate(text.model_dump())
            if source_name is not None and source_name != document.source_name:
                raise ValueError("source_name must agree with the supplied Document")
            text = document.text
        elif isinstance(text, str):
            document = Document.from_text(
                text, source_name=source_name,
                representation="text/markdown" if source_name and source_name.lower().endswith(".md") else "text/plain",
            )
        else:
            raise TypeError("text must be a string or Document")
        structure = document.structure or structure or build_structure(text)
        fallback_metadata = table_fallbacks(structure, table_mode)
        if trace is not None and fallback_metadata:
            trace.record_table_fallbacks(fallback_metadata)
        self.fallback_tables = {item["table_id"]: dict(item, candidates=[]) for item in fallback_metadata}
        if trace is not None:
            trace.write_json("document.json", document.model_dump(mode="json"))
            trace.event("document", "completed", character_count=len(text), document_id=document.document_id)
            trace.event("configuration", "task_validation_started")
        try:
            spec = task if isinstance(task, TaskSpec) else TaskSpec.model_validate(task)
        except (ValidationError, TypeError) as exc:
            raise TaskValidationError("Task does not match the task specification contract") from exc
        if trace is not None:
            trace.write_json("task.json", spec.model_dump(mode="json"))
            trace.event("configuration", "task_ready", **task_summary(spec))
        self.task = spec
        self.document = document
        self.structure = structure
        self.trace = trace
        self.mode = mode
        self.backend_name = backend.name
        self.output_protocol = output_protocol
        self.routed_tables = table_mode == "auto" and bool(structure.tables)
        self.table_inputs = {}
        self.candidates: list[Candidate] = []
        self.table_results: list[TableExtractionResult] = []
        self.review: list[ReviewItem] = []
        self.dedup: dict[str, Candidate] = {}
        self.chunk_failures = []
        self.model = None
        self.counts = {"attempts": 0, "responses": 0, "usage": {}}

    def route_tables(self, chunks):
        if not self.routed_tables:
            return
        trace = self.trace
        text = self.document.text
        self.table_inputs = {
            chunk.chunk_id: value for chunk in chunks
            if (value := table_input_for_chunk(text, chunk, self.structure)) is not None
        }
        if trace is not None:
            trace.write_json("table-routing.json", {"mode": "auto", "route": "A",
                             "table_chunks": list(self.table_inputs), "processing_policy": "observe_only"})
            for key, value in self.table_inputs.items():
                trace.write_json(f"tables/{key}/input.json", value)

    def validate_plan(self, chunks, context, max_chunk_chars, *, leaf_count=None, coverage=None):
        """Validate reconstruction even without logging. A first-read plan already has coverage."""
        trace = self.trace
        if coverage is None:
            coverage = coverage_report(self.document.text, chunks, max_chars=max_chunk_chars)
        if trace is None:
            return
        trace.write_json("structure.json", self.structure.model_dump(mode="json"))
        trace.write_json("coverage.json", {"stage": "initial", **coverage})
        trace.write_json("context-policy.json", context.model_dump(mode="json"))
        trace.write_json("chunk_plan.json", {"chunks": [
            {"chunk_id": chunk.chunk_id, "character_count": len(chunk.text),
             "character_target_exceeded": len(chunk.text) > max_chunk_chars,
             "body_segments": [s.model_dump() for s in chunk.body_segments],
             "context_segments": [s.model_dump() for s in chunk.context_segments],
             "segments": [segment.model_dump() for segment in chunk.segments]}
            for chunk in chunks
        ]})
        trace.event("chunking", "completed", chunk_count=leaf_count if leaf_count is not None else len(chunks),
                    oversized_chunks=sum(len(chunk.text) > max_chunk_chars for chunk in chunks))

    def add(self, chunk, raw, response):
        """Preserve source order. Repeated assertions merge only after grounding."""
        self.model = response.model or self.model
        if chunk.chunk_id in self.table_inputs:
            self._add_table(chunk, raw, response)
            return
        fallback = self.fallback_tables.get(fallback_table_id(chunk.chunk_id))
        for ordinal, record in enumerate(raw.records):
            self._add_record(chunk, ordinal, record, fallback)
        if self.trace is not None:
            self._trace_candidates(chunk)

    def _add_table(self, chunk, raw, response):
        from .table_routes import evaluate_route
        trace = self.trace
        table_input = self.table_inputs[chunk.chunk_id]
        evaluation = evaluate_route("A", raw, table_input, self.task.model_dump(mode="json"))
        table_result = TableExtractionResult(
            table_id=table_input["table_id"], chunk_id=chunk.chunk_id, status=evaluation["status"],
            candidates=evaluation["candidates"], evidence=evaluation["evidence"], issues=evaluation["issues"],
            rejections=raw["rejections"], parsed=raw, response=response,
        )
        self.table_results.append(table_result)
        if trace is not None:
            trace.write_json(f"tables/{chunk.chunk_id}/results.json", table_result.model_dump(mode="json"))
            trace.event("table", "completed", chunk_id=chunk.chunk_id, status=table_result.status,
                        candidate_count=len(table_result.candidates), rejected_count=len(table_result.rejections))

    def _add_record(self, chunk, ordinal, record, fallback):
        trace = self.trace
        text = self.document.text
        if trace is not None:
            trace.event("validation", "record_started", chunk_id=chunk.chunk_id, ordinal=ordinal)
        record_spec = self.task.record_types[record.record_type]
        checks = [CheckResult(code="schema_passed", passed=True)]
        pending = []
        fields, field_status, measurements = _ground_fields(
            text, self.structure, chunk, ordinal, record, record_spec, trace, checks, pending)
        body_anchor = _check_body_anchor(
            text, self.task, chunk, record_spec, fields, measurements, checks, pending)
        identifier, can_dedup = _candidate_id(
            self.document.text_sha256, record.record_type, fields, measurements, chunk.chunk_id, ordinal)
        shown = chunk.segments
        if record._open_relation and chunk.context_policy and chunk.context_policy.mode != "none":
            shown = [*chunk.body_segments, *(item.span for item in chunk.context_segments)]
        receipts = locate_relation(record._open_relation or record.row_relation, (
            (None, segment.start, text[segment.start:segment.end]) for segment in shown))
        if fallback is None and can_dedup and identifier in self.dedup:
            _merge_candidate(self.dedup[identifier], record, receipts, chunk, text, body_anchor, self.review)
            if trace is not None:
                trace.event("deduplication", "merged", chunk_id=chunk.chunk_id, candidate_id=identifier)
            return
        candidate = Candidate(
            candidate_id=identifier, record_type=record.record_type, fields=fields,
            name_handling=record.name_handling if self.task.row_subject else None,
            row_relations=receipts, row_relation_issues=record._relation_issues,
            statement_basis=record.statement_basis, reported_use=record.reported_use, source_property=record.source_property,
            value_role=record.value_role, property_scope=record.property_scope,
            chunk_ids=[chunk.chunk_id], checks=checks, needs_review=any(item[3] == "review" for item in pending),
            field_status=field_status, measurements=measurements,
            source_context=[ContextPassage(role=item.role, span=item.span, quote=text[item.span.start:item.span.end])
                            for item in chunk.context_segments],
        )
        if fallback is not None:
            candidate.needs_review = True
            candidate.checks.append(CheckResult(code="valid_table_grid", passed=False))
            fallback["candidates"].append(candidate.model_dump(mode="json"))
            return
        self.candidates.append(candidate)
        if can_dedup:
            self.dedup[identifier] = candidate
        self.review.extend(ReviewItem(candidate_id=identifier, code=code, field=field, message=message, severity=severity)
                           for code, field, message, severity in pending)
        if trace is not None:
            trace.event("deduplication", "retained", chunk_id=chunk.chunk_id,
                        candidate_id=identifier, needs_review=candidate.needs_review, review_count=sum(item[3] == "review" for item in pending))

    def _trace_candidates(self, chunk):
        trace = self.trace
        chunk_candidates = [candidate for candidate in self.candidates if chunk.chunk_id in candidate.chunk_ids]
        chunk_ids = {candidate.candidate_id for candidate in chunk_candidates}
        chunk_reviews = [item for item in self.review if item.candidate_id in chunk_ids]
        trace.write_json(f"candidates/{chunk.chunk_id}.json", {
            "candidates": [candidate.model_dump(mode="json") for candidate in chunk_candidates],
            "review": [item.model_dump(mode="json") for item in chunk_reviews],
        })
        trace.event("chunk", "completed", chunk_id=chunk.chunk_id,
                    candidate_count=len(chunk_candidates), review_count=sum(item.severity == "review" for item in chunk_reviews),
                    info_count=sum(item.severity == "info" for item in chunk_reviews))

    def finish(self, chunk_count, *, prose_gaps=None, provenance=None):
        """Count completed chunks separately from transport responses, which may be invalid."""
        prose_gaps = prose_gaps or []
        table_errors = any(table.rejections for table in self.table_results)
        candidate_count = len(self.candidates) + sum(len(table.candidates) for table in self.table_results)
        if self.trace is not None:
            self.trace.event("extraction", "completed", candidate_count=candidate_count,
                             table_count=len(self.table_results),
                             review_count=sum(item.severity == "review" for item in self.review),
                             info_count=sum(item.severity == "info" for item in self.review))
        if self.chunk_failures:
            status = "partial_execution" if chunk_count and self.counts["responses"] else "failed_execution"
        elif table_errors:
            status = "partial_format_error" if candidate_count else "format_error"
        elif prose_gaps:
            status = "partial_format_error" if chunk_count else "format_error"
        else:
            status = "complete"
        automatic = provenance is not None
        source = SourceInfo(name=self.document.source_name, sha256=self.document.text_sha256,
                            character_count=self.document.character_count, document_id=self.document.document_id)
        run = RunInfo(
            backend=self.backend_name, mode=self.mode, output_protocol=self.output_protocol,
            chunk_count=chunk_count, candidate_count=candidate_count, response_count=self.counts["responses"],
            request_attempts=self.counts["attempts"], model=None if automatic else self.model,
            usage=self.counts["usage"], elapsed_seconds=time.perf_counter() - self.started, **(provenance or {}),
        )
        return ExtractionResult(
            schema_version="0.6" if self.table_results else "0.5" if automatic else "0.4", task=self.task,
            source=source, pdf_source=self.structure.pdf_source, candidates=self.candidates, review=self.review,
            links=link_candidates(self.candidates, self.task), table_results=self.table_results,
            table_fallbacks=list(self.fallback_tables.values()), format_status=status, prose_gaps=prose_gaps,
            chunk_failures=self.chunk_failures, run=run,
        )
