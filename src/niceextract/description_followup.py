"""Recheck original evidence and request one further opinion only where it adds information."""
from collections import Counter
import json
import re

from .description_review import (
    _COMMON, _Fact, _Vote, _claim, _context, _decide, _decode, _locations, _origin, _targets,
)
from .errors import ConfigurationError, InvalidResponseError
from .execution import digest
from .models import ContractModel, ExtractionRequest


class _Opinion(ContractModel):
    id: str
    decision: str
    property: str
    field: str | None
    reason: str
    passages: list[int]


class _Opinions(ContractModel):
    answers: list[_Opinion]


_INSTRUCTIONS = _COMMON + """
Independently check each assertion against the numbered source passages. First check
subject, property, value, unit, conditions, direction and all parties at the indicated
occurrence. Then choose a field by its definition. Candidate fields were intentionally
hidden. Both mixed and text fields may allow descriptions. Never put a qualitative
comparison in a numeric-only field. Check for an applicable description field instead.
A true fact lacking a matching field is supported with field null, NOT unsupported.
Use unsupported for contradicted or wrong claims, uncertain for missing evidence.
Do not turn a trend into a number or an effect into a condition. Never infer details.
Return exactly one answer per id. Instead of copying quotes, cite the integer numbers
of only the passages showing all parts, including conditions. They will be quoted
verbatim. Hints only locate the possible occurrence, they do not establish support.
For every supported assertion copy the shortest exact source phrase naming the
property, even with field null. Use "" only when no property is stated.
Use a short reason. Return only JSON of this form:
{"answers":[{"id":"...", "decision":"supported", "property":"...", "field":null,
"reason":"...", "passages":[1]}]}."""


def _selected(row, fields):
    vote = row.get("review")
    if not vote:
        return "failed_reply"
    if vote["decision"] != "supported":
        return "uncertain_or_disputed"
    if row["field"] != vote["field"]:
        return "field_disagreement"
    if row["field"] is None:
        if row["comparison"] or row["comparators"] or row["direction"]:
            return "unassigned_comparison"
        if row["status"] == "needs_review":
            return "missing_reference"
        return None
    if "numeric_only_field" in row["issues"] and "numeric_only_review_field" in vote["issues"]:
        # A description may have been forced into a related quantitative field twice.
        if (row["comparison"] or not re.search(r"\d", row["value"])) and any(
                v["kind"] != "numeric" for v in fields.values()):
            return "qualitative_in_numeric"
        return None
    if row["status"] == "needs_review":
        return "evidence_gap"
    return None


def _restore(context, text, old, legacy):
    # The saved digest protects the pending assertion, not a model's subsequent decision.
    plain = {k: v for k, v in old.items() if k not in ("proof_sha256", "review", "error", "status")}
    if digest({**plain, "status": "pending"}) != old["proof_sha256"]:
        raise ValueError
    fact = _Fact.model_validate({k: old[k] for k in _Fact.model_fields})
    if legacy is None:
        pending = _claim(context, fact, old["id"], _origin(text, context))
    else:
        pending = legacy[old["id"]]
        immutable = {"legacy_needs_review", "legacy_failed_check", "legacy_evidence_invalid",
                     "legacy_table_evidence", "legacy_unknown_component"}
        if (pending["value_positions"] != old["value_positions"] or pending["spans"] != old["spans"]
                or immutable.intersection(pending["issues"]) != immutable.intersection(old["issues"])):
            raise ValueError
    for key in ("id", "legacy", "source_sha256", "scope_sha256", "unit", *_Fact.model_fields):
        if pending[key] != old[key]:
            raise ValueError
    if "review" in old:
        answer = _Vote.model_validate({k: old["review"][k] for k in _Vote.model_fields})
        if answer.id != old["id"] or "error" in old:
            raise ValueError
        row = _decide(context, pending, answer)
    else:
        if not isinstance(old["error"], str) or not old["error"]:
            raise ValueError
        row = {**pending, "status": "needs_review", "error": old["error"]}
    row["previous_status"] = old["status"]
    row["previous_issues"] = {"claim": old["issues"], "review": old.get("review", {}).get("issues", [])}
    return pending, row


def _ids(report, intervals, previous):
    jobs = {r["id"]: r for r in report["jobs"]}
    width = report["plan"]["batch_size"]
    if type(width) is not int or width < 1:
        raise ValueError
    expected_jobs = ({f"discover-{i+1:04d}" for i in range(len(intervals))}
                     if previous is None else set())
    if (len(jobs) != len(report["jobs"])
            or {k for k in jobs if k.startswith("discover-")} != expected_jobs):
        raise ValueError
    expected = {}
    for i in range(len(intervals)):
        key = f"discover-{i+1:04d}"
        if previous is not None:
            n = len(previous)
            expected = {p["id"]: 0 for p in previous}
        else:
            receipt = jobs[key]
            if "error" in receipt:
                if "count" in receipt or not receipt["error"]:
                    raise ValueError
                continue
            n = receipt["count"]
            if type(n) is not int or not 0 <= n <= len(report["claims"]):
                raise ValueError
            for j in range(n):
                expected[f"{key}.{j+1}"] = i
        for offset in range(0, n, width):
            job = f"verify-{i+1:04d}-{offset // width + 1:04d}"
            expected_jobs.add(job)
            receipt = jobs[job]
            if receipt.get("error"):
                if "count" in receipt:
                    raise ValueError
            elif type(receipt["count"]) is not int or receipt["count"] != min(width, n-offset):
                raise ValueError
    if expected_jobs != jobs.keys():
        raise ValueError
    return expected


def prepare_followup(text, task, plan, previous, report):
    """Validate all prior source, claim and interval identities before any dispatch."""
    try:
        source = report["plan"]
        if (source["protocol"] != "description-review-v1"
                or any(source[k] != plan[k] for k in ("source_sha256", "task_sha256", "intervals", "mode"))
                or Counter(r["status"] for r in report["claims"]) != report["counts"]):
            raise ValueError
        intervals = plan["intervals"]
        ids = _ids(report, intervals, previous)
        if list(ids) != [r["id"] for r in report["claims"]]:
            raise ValueError
        rows, contexts, selected = [], {}, {}
        legacy = None if previous is None else {c["id"]: c for c in previous}
        for old in report["claims"]:
            index = ids[old["id"]]
            if index not in contexts:
                s = intervals[index]
                contexts[index] = _context(text, task, s["start"], s["end"])
            pending, row = _restore(contexts[index], text, old, legacy)
            reason = _selected(row, contexts[index]["fields"])
            row["followup_reason"] = reason
            if reason:
                selected.setdefault(index, []).append(pending)
            rows.append(row)
        plan["discovery_failures"] = [r["id"] for r in report["jobs"]
                                      if r["id"].startswith("discover-") and "error" in r]
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        raise ConfigurationError("Supply the intact matching description review and original task.") from None
    width = plan["batch_size"]
    batches = [(i, group[offset:offset + width]) for i, group in selected.items()
               for offset in range(0, len(group), width)]
    count = sum(len(group) for _, group in batches)
    plan.update(protocol="description-followup-v1", discovery_calls=0, review_calls=len(batches),
                max_review_calls=len(batches) + sum(len(g) for _, g in batches if len(g) > 1),
                original_claims=len(rows), review_items=count, not_resent=len(rows)-count,
                reasons=dict(Counter(row["followup_reason"] for row in rows if row["followup_reason"])))
    return rows, contexts, batches


def _passages(context):
    """Index continuous original clauses. No rewritten or inferred quotes."""
    source = context["source"]
    start = 0
    for boundary in re.finditer(r"[。！？!?；;]|\.(?=\s)|\r?\n", source):
        end = boundary.end()
        if source[start:end].strip():
            yield start + context["start"], source[start:end]
            start = end
    if start < len(source):
        yield start + context["start"], source[start:]


def _opinion_request(text, context, group, key, generation):
    passages = list(_passages(context))
    payload = {k: context[k] for k in ("task", "fields")}
    payload["source"] = {str(i): quote for i, (_, quote) in enumerate(passages, 1)}
    targets = _targets(text, context, group)
    for target, claim in zip(targets, group, strict=True):
        target["hints"] = [i for i, (start, part) in enumerate(passages, 1)
                           if any(start < s["end"] and s["start"] < start + len(part)
                                  for s in claim["spans"])]
    payload["candidates"] = targets
    return ExtractionRequest(chunk_id=key, generation=generation, output_schema=_Opinions.model_json_schema(),
                             messages=[{"role": "system", "content": _INSTRUCTIONS},
                                       {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])


def _parse_answers(response, request, text, context, group):
    if response.finish_reason in {"content_filter", "refusal"}:
        raise InvalidResponseError("Description opinion withheld.", code="refusal")
    expected = _opinion_request(text, context, group, request.chunk_id, request.generation)
    reply = _decode(response, request, expected, _Opinions)
    passages = list(_passages(context))
    by_id = {}
    try:
        for answer in reply.answers:
            if answer.id in by_id or any(not 1 <= i <= len(passages) for i in answer.passages):
                raise ValueError
            quotes = [passages[i-1][1] for i in dict.fromkeys(answer.passages)]
            by_id[answer.id] = _Vote(**answer.model_dump(exclude={"passages"}), quotes=quotes)
        if by_id.keys() != {c["id"] for c in group}:
            raise ValueError
    except ValueError:
        raise InvalidResponseError("Expected one valid cited opinion per id.") from None
    return [_decide(context, claim, by_id[claim["id"]]) for claim in group]


def _resolve(context, row, opinion):
    """A second opinion cannot override a disagreement by counting votes."""
    vote = row["resolution"] = opinion["review"]
    old = row.get("review")
    row["status"] = "needs_review"
    if not old:
        row["previous_error"] = row.pop("error")
    if vote["decision"] != "supported" or vote["issues"]:
        return
    if old:
        if old["spans"] and vote["field"] and opinion["status"] == "verified":
            positions = (set(row["value_positions"]) if row["legacy"]
                         else _locations(context, row["spans"], row["value"]))
            for review in (old, vote):
                positions &= _locations(context, review["spans"], row["value"])
            if len(positions) != 1:
                vote["issues"].append("conflicting_review_occurrence")
                return
        conflict = {"property_disagreement", "different_source_occurrence", "different_condition_occurrence"}
        if (old["decision"] != "supported" or old["field"] != vote["field"]
                or (old["property"].strip() and old["property"].strip() != vote["property"].strip())
                or conflict.intersection(old["issues"])):
            return
    if opinion["status"] in {"verified", "unassigned", "reclassify"}:
        row["status"] = opinion["status"]


def followup(text, prepared, generation, backend, trace, context_tokens):
    from .qualitative import _call

    rows, contexts, batches = prepared
    by_id = {row["id"]: row for row in rows}
    receipts = []
    def check_group(key, context, group):
        request = _opinion_request(text, context, group, key, generation)
        replies = _call(backend, request, receipts, context_tokens,
                        lambda answer: _parse_answers(answer, request, text, context, group))
        receipts[-1]["items"] = len(group)
        if (replies is None and len(group) > 1
                and receipts[-1]["error"] in {"invalid_response", "truncated_response"}):
            # Keep the failed batch. Only its members get one isolated attempt.
            failed = receipts[-1]
            failed["isolated"] = []
            for i, claim in enumerate(group, 1):
                child = f"{key}-item-{i:04d}"
                failed["isolated"].append(child)
                check_group(child, context, [claim])
            failed["recovered"] = all("error" not in by_id[c["id"]]["resolution"] for c in group)
            return
        if replies is None:
            for claim in group:
                row = by_id[claim["id"]]
                row["resolution"] = {"error": receipts[-1]["error"]}
                row["status"] = "needs_review"
        else:
            for opinion in replies:
                _resolve(context, by_id[opinion["id"]], opinion)
        trace.write_json(f"decisions/{key}.json", [by_id[c["id"]] for c in group])

    for serial, (index, group) in enumerate(batches, 1):
        check_group(f"opinion-{serial:04d}", contexts[index], group)
    return rows, receipts


def _question(row):
    if row.get("resolution", {}).get("error") or row.get("error"):
        return "failed_reply"
    votes = [row[k] for k in ("review", "resolution") if k in row]
    if any(v["decision"] != "supported" for v in votes):
        return "disputed_fact"
    if any(v["field"] != row["field"] for v in votes):
        return "field_disagreement"
    if "numeric_only_field" in row["issues"]:
        return "numeric_field"
    if row["field"] is None:
        return "no_matching_field"
    if "conditions_not_cited" in row["issues"]:
        return "condition_evidence"
    return "other_evidence"


def review_groups(text, rows):
    """Share a reading context, never a decision. Keep every candidate addressable."""
    groups = []
    def position(row):
        return min((s["start"] for s in row["spans"]), default=len(text))

    for row in sorted(rows, key=position):
        if row["status"] not in {"needs_review", "reclassify"}:
            continue
        item = {"id": row["id"], "question": _question(row)}
        left = position(row)
        end = max((s["end"] for s in row["spans"]), default=left)
        if not row["spans"] or set(row["issues"]) & {"ambiguous_quote", "unmatched_quote"}:
            groups.append({"items": [item], "span": None})
            continue
        prev = groups[-1] if groups else None
        span = prev["span"] if prev else None
        if span and left <= span["end"] + 50 and len(prev["items"]) < 5:
            right = max(span["end"], end)
            if right - span["start"] <= 500 and not re.search(r"\r?\n[ \t]*\r?\n", text[span["start"]:right]):
                span["end"] = right
                prev["items"].append(item)
                continue
        groups.append({"items": [item], "span": {"start": left, "end": end}})
    return groups
