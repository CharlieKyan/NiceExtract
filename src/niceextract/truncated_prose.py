"""Inspect complete items before a prose cutoff, without completing or accepting the reply."""

import json
import re

from .document_routing import fallback_table_id
from .errors import InvalidResponseError
from .evidence import ground_quote, is_missing, rule_matches
from .json_validation import load_json
from .models import FieldValue
from .value_location import conflicting_coded_owner, value_occurrences


def _objects(text):
    """Only walk the first top-level records array. Never scan past a damaged separator."""
    opening = re.match(r'[ \r\n\t]*\{[ \r\n\t]*"records"[ \r\n\t]*:[ \r\n\t]*\[', text)
    if not opening:
        return
    pos = opening.end()
    decoder = json.JSONDecoder()
    whitespace = re.compile(r"[ \r\n\t]*")
    while True:
        pos = whitespace.match(text, pos).end()
        if not text.startswith("{", pos):
            return
        try:
            _, end = decoder.raw_decode(text, pos)
        except (ValueError, RecursionError):
            return
        after = whitespace.match(text, end).end()
        if after < len(text) and text[after] not in ",]":
            return
        yield text[pos:end]
        if not text.startswith(",", after):
            return
        pos = after + 1


def _located_record(fragment, source, task, chunk, protocol):
    from .pipeline import _check_task_records, _parse_response

    # The exact item goes through both existing validators. No closing brace,
    # missing field, quote or value is supplied to an incomplete item.
    parsed = _parse_response('{"records":[' + fragment + ']}', output_protocol=protocol,
                             row_relation_protocol=task.row_relation_protocol)
    _check_task_records(parsed, task, trace=None, chunk_id=chunk.chunk_id, output_protocol=protocol)
    record, = parsed.records
    spec = task.record_types[record.record_type]
    fields = {}
    for name, field in record.fields.items():
        if is_missing(field.value):
            continue
        evidence = ground_quote(source, chunk, field.quote)
        if evidence.status != "matched":
            return None
        fields[name] = FieldValue(value=field.value, evidence=evidence)
    required = set(spec.identity_fields) | set(spec.condition_fields)
    required.update(k for k, f in spec.fields.items() if f.required or rule_matches(f.required_when, fields))
    if not fields or not required.issubset(fields):
        return None
    # A value mentioned only in a neighboring passage cannot rescue this body.
    body = chunk.body_segments or chunk.segments
    if task.statement_protocol and conflicting_coded_owner(source, fields, chunk):
        return None
    anchors = ["value"] if task.statement_protocol else fields
    for name in anchors:
        field = fields.get(name)
        if field is None:
            return None
        positions = value_occurrences(source, field.value, field.evidence.start, field.evidence.end)
        if task.statement_protocol:
            from .dataset_citation import _unit_follows
            owner, unit = fields.get("entity"), fields.get("unit")
            if owner and str(owner.value) not in owner.evidence.quote:
                return None
            if unit:
                positions = [m for m in positions if str(unit.value) in unit.evidence.quote
                             and _unit_follows(source, m, str(unit.value), max(field.evidence.end, unit.evidence.end))]
        if not any(span.start <= match["start"] and match["end"] <= span.end for match in positions for span in body):
            return None
    return {"record_type": record.record_type,
            "fields": {k: {"value": f.value, "quote_span": [f.evidence.start, f.evidence.end]}
                       for k, f in fields.items()}}


def _inspect(text, source, task, chunk, protocol):
    unique, retained, sequence = {}, [], []
    for index, fragment in enumerate(_objects(text)):
        try:
            # Strict decoding rejects repeated keys, non-finite numbers and unsafe nesting.
            key = json.dumps(load_json(fragment), sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
            if key not in unique:
                unique[key] = index
                item = _located_record(fragment, source, task, chunk, protocol)
                if item is not None:
                    retained.append({"record_index": index, **item})
            sequence.append(unique[key])
        except (InvalidResponseError, ValueError, RecursionError):
            # An invalid record never lends evidence to its neighbors.
            sequence.append(index)
    # Repetition is a diagnostic, not a proof that the other source text was read.
    period = next((n for n in range(1, min(32, len(sequence) // 3) + 1)
                   if sequence[n] == sequence[0] and sequence[n:] == sequence[:-n]), None)
    return {"complete_records": len(sequence), "distinct_records": len(set(sequence)),
            "repetition": {"period": period, "cycles": len(sequence) // period} if period else None,
            "review_only": retained}


def inspect_prefix(trace, session, task, chunk, stem, protocol):
    """Write a review-only index into the already redacted reply, separate from completed leaves."""
    if trace is None or trace.directory is None or session is None or fallback_table_id(chunk.chunk_id):
        return
    source = getattr(session, "session", session).text
    artifact = f"responses/{stem}.txt"
    path = (trace.directory / artifact).resolve()
    if not path.is_relative_to(trace.directory) or not path.is_file():
        return
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        trace.event("model_response", "prefix_unavailable", chunk_id=chunk.chunk_id)
        return
    receipt = _inspect(text, source, task, chunk, protocol)
    receipt.update(chunk_id=chunk.chunk_id, response=artifact, status="truncated_response",
                   notice="Review only. Located quotes do not establish ownership, conditions or field fit.")
    target = f"recovery/{stem}.json"
    trace.write_json(target, receipt)
    trace.describe_artifact(target, "truncated_prose_review_only")
    trace.event("model_response", "truncated_prose", chunk_id=chunk.chunk_id,
                complete_records=receipt["complete_records"], distinct_records=receipt["distinct_records"],
                repetition=receipt["repetition"], review_count=len(receipt["review_only"]), artifact=target)
