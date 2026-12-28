"""Build, log and validate one extraction request, independent of dispatch and retries."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import Field, PrivateAttr, StrictStr, ValidationError

from .backends import OpenAICompatibleBackend
from .diagnostics import RunTrace
from .errors import ConfigurationError, InvalidResponseError
from .json_validation import JSONValidationError, load_json as _load_json
from .models import (
    ContractModel, DocumentChunk, ExtractionRequest, GenerationOptions, MeasurementInput, ModelPropertyScope,
    ModelValueRole, NameHandling, OutputProtocol, ReportedUse, RowRelationProposal, Scalar, StatementBasis, TaskSpec,
)
from .prompting import build_messages, build_output_schema
from .responses_backend import DeepSeekResponsesBackend
from .row_relations import legacy_relation_mismatch, read_open_relation
from .schema_diagnostics import assess_schema_compliance
from .structure_diagnostics import diagnose_structure
from .validation import contract_details, details, issue


class _RawField(ContractModel):
    value: Scalar
    quote: StrictStr = ""


class _RawRecord(ContractModel):
    record_type: StrictStr
    name_handling: NameHandling | None = None
    row_relation: RowRelationProposal | None = None
    statement_basis: StatementBasis | None = None
    reported_use: ReportedUse | None = None
    source_property: str | None = Field(default=None, min_length=1)
    value_role: ModelValueRole | None = None
    property_scope: ModelPropertyScope | None = None
    fields: dict[str, _RawField]
    measurements: dict[str, MeasurementInput] = Field(default_factory=dict)
    _open_relation = PrivateAttr(default=None)
    _relation_issues = PrivateAttr(default_factory=list)


class _RawResponse(ContractModel):
    records: list[_RawRecord]


class _FlatRecord(ContractModel):
    record_type: StrictStr
    name_handling: NameHandling | None = None
    row_relation: RowRelationProposal | None = None
    statement_basis: StatementBasis | None = None
    reported_use: ReportedUse | None = None
    source_property: str | None = Field(default=None, min_length=1)
    value_role: ModelValueRole | None = None
    property_scope: ModelPropertyScope | None = None
    values: dict[str, Scalar]
    quotes: dict[str, StrictStr]
    measurements: dict[str, MeasurementInput] = Field(default_factory=dict)


class _FlatResponse(ContractModel):
    records: list[_FlatRecord]


def _response_error(
    message: str, diagnostic: dict[str, Any], *, trace: RunTrace | None,
    chunk_id: str | None, format_attempt: int = 1, artifact_stem: str | None = None,
) -> InvalidResponseError:
    first = diagnostic["errors"][0] if diagnostic["errors"] else None
    if first:
        if first["code"] == "invalid_json" and "line" in first:
            raw_line, raw_column = first["raw_line"], first["raw_column"]
            position = f"original response line {raw_line}, column {raw_column}"
            if (raw_line, raw_column) != (first["line"], first["column"]):
                position += f" (unfenced JSON line {first['line']}, column {first['column']})"
            message = (f"Model returned invalid JSON at {position}: "
                       f"{first['message']}. No response text was repaired.")
        else:
            message += (f" ({diagnostic['error_count']} error(s); first: {first['path']}; "
                        f"expected {first['expected']}, got {first['actual_type']}).")
    artifact = None
    if trace is not None and chunk_id is not None:
        stem = artifact_stem or (chunk_id if format_attempt == 1 else f"{chunk_id}.format-{format_attempt}")
        if trace.directory is not None:
            artifact = f"validation/{stem}.errors.json"
            trace.write_json(artifact, diagnostic)
            trace.describe_artifact(artifact, "validation_errors")
        trace.event("validation", "rejected", chunk_id=chunk_id, format_attempt=format_attempt,
                    phase=diagnostic["phase"], error_count=diagnostic["error_count"],
                    line=first.get("raw_line") if first else None, column=first.get("raw_column") if first else None,
                    structure=first.get("structure") if first else None,
                    path=first["path"] if first else "$", details=artifact)
    return InvalidResponseError(message, validation_details=diagnostic, validation_artifact=artifact)


def _parse_response(
    text: str, *, trace: RunTrace | None = None, chunk_id: str | None = None,
    format_attempt: int = 1, allowed_keys: set[str] | None = None,
    output_protocol: OutputProtocol = "flat-v1", artifact_stem: str | None = None,
    row_relation_protocol: str | None = None,
) -> _RawResponse:
    original_text = text
    if output_protocol not in ("flat-v1", "native-v1"):
        raise ConfigurationError("Unsupported extraction output protocol.")
    if allowed_keys is not None:
        allowed_keys = allowed_keys | {"values", "quotes", "name_handling", "statement_basis", "reported_use", "source_property", "value_role", "property_scope"}
    offset = len(text) - len(text.lstrip())
    text = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n([\s\S]*?)\n```", text, flags=re.IGNORECASE)
    if fence:
        offset += fence.start(1)
        text = fence.group(1)
    message = "Model output must match the requested JSON records contract"
    try:
        payload = _load_json(text, allowed_keys=allowed_keys)
    except json.JSONDecodeError as exc:
        position = offset + exc.pos
        # JSONDecodeError.msg is decoder-authored; never include its input document.
        diagnostic = details("json_syntax", [issue(
            (), "invalid_json", "valid JSON", text, exc.msg,
            line=exc.lineno, column=exc.colno, offset=exc.pos,
            raw_offset=position, raw_line=original_text.count("\n", 0, position) + 1,
            raw_column=position - original_text.rfind("\n", 0, position),
        )])
        diagnostic["position_basis"] = "line/column: stripped, unfenced JSON; raw_*: original response; offsets: zero-based Unicode"
        known_keys = {"records", "record_type", "fields", "values", "quotes", "value", "quote", "measurements",
                      "context_quote", "value_text", "unit_text", "unit_quote"}
        structure = diagnose_structure(text, exc.pos, allowed_keys=known_keys | (allowed_keys or set()))
        if structure is not None:
            diagnostic["errors"][0]["structure"] = structure
        raise _response_error(message, diagnostic, trace=trace, chunk_id=chunk_id,
                              format_attempt=format_attempt, artifact_stem=artifact_stem) from None
    except JSONValidationError as exc:
        raise _response_error(message, exc.diagnostic, trace=trace, chunk_id=chunk_id,
                              format_attempt=format_attempt, artifact_stem=artifact_stem) from None
    except (ValueError, TypeError):
        diagnostic = details("json_syntax", [issue(
            (), "invalid_json", "JSON without duplicate keys or non-finite numbers", text,
            "JSON contains a duplicate key, a non-finite number, or invalid structure.",
        )])
        raise _response_error(message, diagnostic, trace=trace, chunk_id=chunk_id,
                              format_attempt=format_attempt, artifact_stem=artifact_stem) from None
    open_relations = {}
    if row_relation_protocol == "explanation-v1" and isinstance(payload, dict) and isinstance(payload.get("records"), list):
        for index, entry in enumerate(payload["records"]):
            if isinstance(entry, dict) and "row_relation" in entry:
                open_relations[index] = read_open_relation(entry.pop("row_relation"))
    try:
        if output_protocol == "native-v1":
            raw = _RawResponse.model_validate(payload)
            for index, (relation, issues) in open_relations.items():
                raw.records[index]._open_relation = relation
                raw.records[index]._relation_issues = issues
            return raw
        flat = _FlatResponse.model_validate(payload)
    except ValidationError as exc:
        raise _response_error(message, contract_details(exc, payload, allowed_keys=allowed_keys), trace=trace, chunk_id=chunk_id,
                              format_attempt=format_attempt, artifact_stem=artifact_stem) from None
    records = []
    for index, record in enumerate(flat.records):
        orphaned = record.quotes.keys() - record.values.keys()
        if orphaned:
            errors = [issue(("records", index, "quotes", name if allowed_keys is None or name in allowed_keys else "<undeclared>"),
                            "orphan_quote", "a corresponding values key", record.quotes[name],
                            "A quote has no corresponding value field.") for name in sorted(orphaned)]
            raise _response_error(message, details("records_contract", errors), trace=trace,
                                  chunk_id=chunk_id, format_attempt=format_attempt, artifact_stem=artifact_stem)
        item = {"record_type": record.record_type, "fields": {
            name: {"value": value, "quote": record.quotes.get(name, "")}
            for name, value in record.values.items()}}
        # Absence is meaningful: an undeclared empty measurements object is invalid.
        if "measurements" in record.model_fields_set:
            item["measurements"] = record.measurements
        if record.name_handling is not None:
            item["name_handling"] = record.name_handling
        if "row_relation" in record.model_fields_set:
            item["row_relation"] = record.row_relation
        for key in ("statement_basis", "reported_use", "source_property", "value_role", "property_scope"):
            if key in record.model_fields_set:
                item[key] = getattr(record, key)
        parsed = _RawRecord.model_validate(item)
        if index in open_relations:
            parsed._open_relation, parsed._relation_issues = open_relations[index]
        records.append(parsed)
    return _RawResponse(records=records)


def _request(task: TaskSpec, chunk: DocumentChunk, generation: GenerationOptions,
             output_protocol: OutputProtocol = "flat-v1") -> ExtractionRequest:
    return ExtractionRequest(chunk_id=chunk.chunk_id, output_protocol=output_protocol,
                             messages=build_messages(task, chunk, output_protocol=output_protocol),
                             output_schema=build_output_schema(task, output_protocol=output_protocol),
                             generation=generation.model_copy(deep=True))


def _check_task_records(raw: _RawResponse, task: TaskSpec, *, trace: RunTrace | None,
                        chunk_id: str, format_attempt: int = 1, output_protocol: OutputProtocol = "flat-v1",
                        artifact_stem: str | None = None) -> None:
    errors = []
    for index, record in enumerate(raw.records):
        if not task.statement_protocol and "value_role" in record.model_fields_set:
            errors.append(issue(("records", index, "value_role"), "statement_contract",
                                "a source observation", record.value_role, "value_role requires source observations."))
        if not task.subject_layout and "property_scope" in record.model_fields_set:
            errors.append(issue(("records", index, "property_scope"), "statement_contract",
                                "concrete subject rows", record.property_scope, "property_scope requires concrete subject rows."))
        if not task.statement_protocol and "source_property" in record.model_fields_set:
            errors.append(issue(("records", index, "source_property"), "statement_contract",
                                "source-v1", record.source_property, "source_property requires source-v1."))
        for key, missing in (("statement_basis", "unknown"), ("reported_use", "unspecified")):
            if task.statement_protocol and key not in record.model_fields_set:
                # A provider omitting a classification has given no opinion. Keep the reading.
                setattr(record, key, missing)
            elif ((task.statement_protocol and getattr(record, key) is None)
                  or (not task.statement_protocol and key in record.model_fields_set)):
                errors.append(issue(("records", index, key), "statement_contract",
                                    "a source-v1 classification", getattr(record, key),
                                    f"{key} must follow the selected observation protocol."))
        if not task.statement_protocol and legacy_relation_mismatch(record.row_relation):
            errors.append(issue(("records", index, "row_relation"), "row_relation_contract",
                                "a cited legacy relation", None,
                                "The original evidence-v1 contract requires citations and has no target_basis."))
        if task.statement_protocol and task.row_relation_protocol and "name_handling" not in record.model_fields_set:
            record.name_handling = "uncertain"
        if task.row_relation_protocol and record.name_handling is None:
            errors.append(issue(("records", index, "name_handling"), "missing_name_handling",
                                "a declared name handling option", None,
                                "Choose name handling for the observation under evidence-v1."))
        if (bool(task.row_relation_protocol) != ("row_relation" in record.model_fields_set)
                and not (task.statement_protocol and task.row_relation_protocol)):
            errors.append(issue(("records", index, "row_relation"), "row_relation_contract",
                                "a row_relation key only in evidence-v1", record.row_relation,
                                "row_relation must follow the selected extraction protocol."))
        if record.record_type not in task.record_types:
            errors.append(issue(("records", index, "record_type"), "undeclared_record_type",
                                "declared record type", record.record_type, "Model returned an undeclared record type."))
            continue
        spec = task.record_types[record.record_type]
        if (record.measurements.keys() - spec.measurement_groups.keys()
                or ("measurements" in record.model_fields_set and not spec.measurement_groups)):
            errors.append(issue(("records", index, "measurements"), "undeclared_measurement",
                                "declared measurement groups", record.measurements,
                                "Model returned an undeclared measurement group."))
        for name, field in record.fields.items():
            container = "values" if output_protocol == "flat-v1" else "fields"
            location = ("records", index, container, name)
            if name not in spec.fields:
                errors.append(issue(("records", index, container, "<undeclared>"), "undeclared_field", "declared field", field.model_dump(),
                                    "Model returned an undeclared field."))
            elif not task.accepts_value(record.record_type, name, field.value):
                errors.append(issue(location if output_protocol == "flat-v1" else (*location, "value"), "incorrect_field_type",
                                    spec.fields[name].type + " or null", field.value,
                                    "Model returned a value with an incorrect task field type."))
    if errors:
        diagnostic = details("task_schema", errors)
        raise _response_error(errors[0]["message"], diagnostic, trace=trace, chunk_id=chunk_id,
                              format_attempt=format_attempt, artifact_stem=artifact_stem)


def observation_protocol_task(task, *, dataset_row_subject=None, observation_protocol=None,
                              row_relation_evidence=None, replay=False, resuming=False, saved=None):
    """Bind the prompt protocol after the caller resolves row options and any checkpoint."""
    if observation_protocol is None and row_relation_evidence is None:
        if task.statement_protocol and (task.row_subject or dataset_row_subject):
            return task.model_copy(update={"row_subject": task.row_subject or dataset_row_subject,
                                           "row_relation_protocol": ("explanation-v1" if task.statement_protocol == "source-v2"
                                                                     else "evidence-v1")})
        if task.statement_protocol or task.row_relation_protocol:
            return task
        if resuming:
            if saved is not None:
                if saved.statement_protocol and not task.row_subject and dataset_row_subject:
                    task = task.model_copy(update={"row_subject": dataset_row_subject})
                return task.model_copy(update={"statement_protocol": saved.statement_protocol, "subject_layout": saved.subject_layout,
                                               "row_relation_protocol": saved.row_relation_protocol})
            return task
    modern = observation_protocol in ("source-v1", "source-v2") or (
        observation_protocol is None and row_relation_evidence is None and not replay)
    if modern and not task.row_subject and dataset_row_subject:
        task = task.model_copy(update={"row_subject": dataset_row_subject})
    relations = bool(row_relation_evidence) or (modern and task.row_subject is not None)
    statement_protocol = (observation_protocol or "source-v2") if modern else None
    relation_protocol = "explanation-v1" if statement_protocol == "source-v2" else "evidence-v1"
    layout = "concrete-v1" if statement_protocol == "source-v2" else None
    if saved is not None and saved.statement_protocol == statement_protocol and task.subject_layout is None:
        layout = saved.subject_layout
    return task.model_copy(update={"statement_protocol": statement_protocol,
                                   "subject_layout": layout,
                                   "row_relation_protocol": relation_protocol if relations else None})


def chunk_request(task, chunk, generation, output_protocol, table_input):
    if table_input is None:
        return _request(task, chunk, generation, output_protocol)
    from .table_routes import build_route_request
    request = build_route_request("A", task.model_dump(mode="json"), table_input, chunk_id=chunk.chunk_id)
    return request.model_copy(update={"generation": generation})


def parse_table_response(text: str, *, task, trace=None, chunk_id=None, artifact_stem=None) -> dict:
    from .table_routes import parse_route_response_partial
    try:
        return parse_route_response_partial("A", text, row_relations=task.row_relation_protocol,
                                            source_statements=bool(task.statement_protocol), subject_layout=task.subject_layout)
    except ValueError as exc:
        artifact = f"validation/{artifact_stem or chunk_id}.errors.json" if trace is not None else None
        if trace is not None:
            trace.write_json(artifact, {"phase": "table_parse", "message": str(exc)})
        raise InvalidResponseError("Table response is not a complete valid JSON envelope; no records were salvaged.",
                                   validation_artifact=artifact) from exc


def prepare_call(trace, task, chunk, backend, request):
    """Keep protocol and artifact identifiers independent of changes made by an adapter."""
    request = request.model_copy()
    if trace is None:
        return request
    stem = request.artifact_stem
    format_attempt = request.format_attempt
    trace.event("model_request", "started", chunk_id=chunk.chunk_id, format_attempt=format_attempt)
    prepare = getattr(backend, "prepare_payload", None)
    request_kind = "http_json_body" if callable(prepare) else "extraction_request"
    payload = prepare(request) if callable(prepare) else request.model_dump(mode="json")
    request_path = f"requests/{stem}.request.json"
    trace.write_json(request_path, payload)
    trace.describe_artifact(request_path, request_kind)
    trace.event("model_request", "prepared", chunk_id=chunk.chunk_id, format_attempt=format_attempt,
                kind=request_kind, artifact=request_path)
    trace.write_text(f"prompts/{stem}.system.txt", request.messages[0]["content"])
    trace.write_json(f"prompts/{stem}.task.json", task.model_dump(mode="json"))
    trace.write_text(f"prompts/{stem}.source.txt", chunk.text)
    for suffix, role in (("system.txt", "system_prompt"), ("task.json", "task_specification"),
                         ("source.txt", "source_chunk")):
        trace.describe_artifact(f"prompts/{stem}.{suffix}", role)
    return request


def record_request_error(exc, backend, trace, request, call_counts):
    """An error can include a billed response. Preserve both counts without adding a retry."""
    stem = request.artifact_stem
    if (type(backend) in (OpenAICompatibleBackend, DeepSeekResponsesBackend)
            and trace is not None and trace.directory is not None and exc.http_diagnostics
            and exc.http_details is None and exc.http_diagnostics.get("request_outcome") == "unknown"
            and exc.http_diagnostics.get("model_post_attempts") == 1):
        # A caller-supplied HTTP adapter may not own the pipeline's trace.
        trace.write_json(f"http/{stem}.attempt-1.transport.json", exc.http_diagnostics)
    if call_counts is not None:
        call_counts["attempts"] += exc.attempts
        metadata = getattr(exc, "response_metadata", None)
        if metadata is not None:
            call_counts["responses"] += 1
            for name, count in (metadata.get("usage") or {}).items():
                call_counts["usage"][name] = call_counts["usage"].get(name, 0) + count


def record_response(response, backend, trace, request, call_counts):
    """Record transport success even when parsing or completion checks will reject the text."""
    stem = request.artifact_stem
    chunk_id = request.chunk_id
    format_attempt = request.format_attempt
    if call_counts is not None:
        call_counts["attempts"] += response.attempts
        call_counts["responses"] += 1
        for name, count in response.usage.items():
            call_counts["usage"][name] = call_counts["usage"].get(name, 0) + count
    if trace is not None:
        trace.write_text(f"responses/{stem}.txt", response.text)
        trace.write_json(f"responses/{stem}.meta.json", {
            "model": response.model, "attempts": response.attempts,
            "usage": response.usage, "elapsed_seconds": response.elapsed_seconds,
            "format_attempt": format_attempt,
            "finish_reason": response.finish_reason, "request_id": response.request_id,
            "reported_model": response.reported_model,
        })
        trace.describe_artifact(f"responses/{stem}.meta.json", "response_metadata")
        trace.describe_artifact(f"responses/{stem}.txt", "model_output_text")
        compliance_path = f"schema/{stem}.compliance.json"
        if trace.directory is None or not (trace.directory / compliance_path).exists():
            trace.write_json(compliance_path, assess_schema_compliance(
                response.text, request.output_schema, getattr(backend, "structured_output", "off")))
            trace.describe_artifact(compliance_path, "requested_schema_compliance")
        trace.event("model_response", "completed", chunk_id=chunk_id,
                    format_attempt=format_attempt, attempts=response.attempts,
                    usage=response.usage, elapsed_seconds=response.elapsed_seconds)
        trace.event("validation", "started", chunk_id=chunk_id, format_attempt=format_attempt)


def check_completion(response, trace):
    """A partial completion can never become an observation or a reusable cache entry."""
    if response.finish_reason not in (None, "stop"):
        if trace is not None:
            trace.stage = "model_response"
        raise InvalidResponseError("The model completion did not finish normally.",
                                   attempts=response.attempts,
                                   response_metadata={"finish_reason": response.finish_reason},
                                   code="truncated_response" if response.finish_reason == "length" else "invalid_response")


def parse_chunk_response(response, request, task, chunk, trace, table_input):
    """Decode only complete responses. Table record errors stay separate from the prose contract."""
    stem = request.artifact_stem
    format_attempt = request.format_attempt
    output_protocol = request.output_protocol
    if table_input is not None:
        raw = parse_table_response(response.text, task=task, trace=trace, chunk_id=chunk.chunk_id, artifact_stem=stem)
        from .table_windows import filter_window_records
        raw = filter_window_records(raw, table_input, task)
        if trace is not None:
            trace.write_json(f"tables/{chunk.chunk_id}/parsed.json", raw)
            table_status = ("partial_format_error" if raw["records"] else "format_error") if raw["rejections"] else "passed"
            trace.event("validation", table_status,
                        chunk_id=chunk.chunk_id, record_count=len(raw["records"]),
                        rejected_count=len(raw["rejections"]))
        return raw
    allowed_keys = {name for record in task.record_types.values() for name in (*record.fields, *record.measurement_groups)}
    allowed_keys.update({"values", "quotes", "measurements", "context_quote", "value_text", "unit_text", "unit_quote"})
    raw = _parse_response(response.text, trace=trace, chunk_id=chunk.chunk_id,
                          format_attempt=format_attempt, allowed_keys=allowed_keys, output_protocol=output_protocol,
                          artifact_stem=stem, row_relation_protocol=task.row_relation_protocol)
    if trace is not None:
        trace.event("validation", "json_parsed", chunk_id=chunk.chunk_id,
                    format_attempt=format_attempt, record_count=len(raw.records))
    _check_task_records(raw, task, trace=trace, chunk_id=chunk.chunk_id,
                        format_attempt=format_attempt, output_protocol=output_protocol, artifact_stem=stem)
    if trace is not None:
        trace.write_json(f"normalized/{stem}.json", {
            "output_protocol": output_protocol, "kind": "decoded_internal_records",
            "response": raw.model_dump(mode="json", exclude_unset=True),
        })
        trace.describe_artifact(f"normalized/{stem}.json", "decoded_internal_records")
        trace.event("validation", "passed", chunk_id=chunk.chunk_id, format_attempt=format_attempt)
        if format_attempt > 1:
            trace.event("format_retry", "succeeded", chunk_id=chunk.chunk_id, format_attempt=format_attempt)
    return raw
