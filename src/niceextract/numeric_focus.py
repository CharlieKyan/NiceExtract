"""Plan an optional numeric second look using only the initial direct read."""

from collections import Counter, defaultdict
import hashlib
import re

from .dataset_statistics import _BOUND
from .errors import ConfigurationError
from .execution import digest
from .first_read_audit import _cells, _coverage
from .measurement_syntax import _NUMBER, _SEPARATOR
from .structure import build_structure
from .table_notation import _UNIT


_DIGITS = re.compile(_NUMBER + r"|\d+")
_UNIT_AFTER = re.compile(rf"[\s$]*(?:\\[,;! ]\s*)?(?:\\(?:mathrm|text|unit)\s*{{)?"
                         rf"(?:{_UNIT}|％|\\%|℃|℉)(?![a-zA-Z])")
_INTERVAL = re.compile(rf"{_NUMBER}\s*(?:{_UNIT})?\s*(?:{_SEPARATOR}|～|\bto\b|±|\\pm|\+/-)\s*{_NUMBER}", re.I)
_LIMIT = re.compile(rf"(?:{_BOUND.pattern}|\\(?:leq?|geq?)|≈)\s*{_NUMBER}|\d\s*(?:以上|以下)", re.I)
_SCALE = re.compile(r"\s*(?:×|\\times)\s*10")
_STATUSES = {"observed", "check_empty", "partial_format_error", "failed", "not_sent", "context_overflow",
             "header_only"}
_WEAK = {"empty_numeric_body", "dense_uncovered_numbers", "uncovered_decimal_or_scale", "range_or_bound"}


def _validate(text, plan, audit):
    if (plan["protocol"] != "first-read-v1" or plan["view"] != "direct" or audit["view"] != "direct"
            or audit["stage"] != "initial" or audit["semantic_verification"] != "not_run"):
        raise ConfigurationError("Numeric focus requires a direct initial read.")
    if (not text.strip() or hashlib.sha256(text.encode("utf-8")).hexdigest() != plan["source_sha256"]
            or not re.fullmatch(r"[a-f0-9]{64}", plan["task_sha256"])
            or any(plan[key] != audit[key] for key in ("source_sha256", "task_sha256", "strategy"))
            or plan.get("table_policy", "native") != audit.get("table_policy", "native")
            or plan.get("table_data_rows") != audit.get("table_data_rows")
            or ("plan_sha256" in audit and digest(plan) != audit["plan_sha256"])):
        raise ConfigurationError("Numeric focus source, task or plan mismatch.")

    jobs, receipts = plan["jobs"], audit["jobs"]
    if ("evidence_sha256" in audit
            and audit["evidence_sha256"] != digest([receipts, audit["records"], audit["cells"]])):
        raise ConfigurationError("Numeric focus initial evidence mismatch.")
    origins = {key for record in audit["records"] for key in record["origin"]}
    if any(r["status"] == "observed" and r["chunk_id"] not in origins for r in receipts):
        raise ConfigurationError("Numeric focus requires intact observation records.")
    ids = [job["chunk_id"] for job in jobs]
    if (not ids or len(set(ids)) != len(ids) or ids != [r["chunk_id"] for r in receipts]
            or any(r["stage"] != "initial" or r["status"] not in _STATUSES for r in receipts)
            or audit["job_statuses"] != dict(Counter(r["status"] for r in receipts))):
        raise ConfigurationError("Numeric focus needs one initial receipt per planned job.")

    # Field batches may share a body. Check each field separately, never sum
    # overlapping bodies as evidence that every field saw the whole document.
    columns = plan["columns"]
    if not columns or len(set(columns)) != len(columns):
        raise ConfigurationError("Invalid numeric focus fields.")
    spans = {name: [] for name in columns}
    total = 0
    for job, receipt in zip(jobs, receipts, strict=True):
        header_only = job.get("table_scope", {}).get("data_rows") == []
        if (job["status"] == "header_only") != header_only or (receipt["status"] == "header_only") != header_only:
            raise ConfigurationError("Numeric focus header-only status disagrees with the assigned rows or receipt.")
        if not job["columns"] or not job["body"]:
            raise ConfigurationError("Empty numeric focus assignment.")
        for span in job["body"]:
            start, end = span["start"], span["end"]
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
                raise ConfigurationError("Invalid numeric focus body span.")
            total += end - start
            for name in job["columns"]:
                spans[name].append((start, end))
    for intervals in spans.values():
        cursor = 0
        for start, end in sorted(intervals):
            if start != cursor:
                raise ConfigurationError("Numeric focus field coverage overlaps or has gaps.")
            cursor = end
        if cursor != len(text):
            raise ConfigurationError("Incomplete numeric focus field coverage.")
    coverage = plan["coverage"]
    if (coverage["source_characters"] != len(text) or coverage["covered_characters"] != len(text)
            or coverage["uncovered"] or coverage["repeated_body_characters"] != total - len(text)
            or audit["coverage"] != _coverage(text, plan, receipts)
            or audit["cells"] != list(_cells(text, build_structure(text), audit["records"], plan, receipts))):
        raise ConfigurationError("Numeric focus initial coverage mismatch.")


def _table_risks(text, plan, cells):
    risks = defaultdict(set)
    for cell in cells:
        if cell["status"] not in {"needs_check", "incomplete", "damaged_grid"}:
            continue
        start, end = cell["span"]["start"], cell["span"]["end"]
        if not _DIGITS.search(text, start, end):
            continue
        # A damaged grid has no cell owners. A split cell can also straddle jobs.
        owners = cell.get("jobs") or [
            job["chunk_id"] for job in plan["jobs"]
            if any(s["start"] < end and start < s["end"] for s in job["body"])]
        for key in owners:
            risks[key].add("uncovered_numeric_cell" if cell.get("jobs") else "incomplete_table")
    return risks


def _signals(text, job, receipt, records, risks):
    if receipt["status"] == "header_only":
        return []
    if receipt["status"] not in {"observed", "check_empty"}:
        risks.add(receipt["status"])
    located = [r for r in records if r["value_span"]]
    fields = {r["type"] for r in located}
    anchors = [r["value_span"] for r in located]
    for span in job["body"]:
        base = span["start"]
        # Mask HTML metadata for detection only. Keep source offsets intact.
        body = re.sub(r"<[A-Za-z/][^<>]*>", lambda m: " " * len(m.group()), text[base:span["end"]])
        if not _DIGITS.search(body):
            continue
        if receipt["status"] == "check_empty":
            risks.add("empty_numeric_body")
        if receipt.get("deferred"):
            risks.add("deferred_records")
        if any(r["review"] for r in records):
            risks.add("review_needed")
        if any(name not in fields and name.casefold() in body.casefold() for name in job["columns"]):
            risks.add("missing_literal_field")
        limit = _LIMIT.search(body)
        if _INTERVAL.search(body) or limit:
            risks.add("range_or_bound")
        if limit or re.search(r"±|\\pm|\+/-", body):
            risks.add("bound_or_uncertainty")
        missing = []
        for match in _DIGITS.finditer(body):
            if any(a["start"] <= base + match.start() and base + match.end() <= a["end"] for a in anchors):
                continue
            missing.append(match.start())
            if _UNIT_AFTER.match(body, match.end()):
                risks.add("uncovered_unit")
            if re.search(r"[.eE]", match.group()) or _SCALE.match(body, match.end()):
                risks.add("uncovered_decimal_or_scale")
            if len(missing) >= 3 and missing[-1] - missing[-3] < 160:
                risks.add("dense_uncovered_numbers")
    # Empty, number-heavy sections often contain page ranges, dates and IDs.
    # For these weak cues, require independent relevance from the direct pass.
    return sorted(risks) if records or risks - _WEAK else []


def numeric_focus(text, plan, audit):
    """Select *additional* facts-view jobs without reading any facts-view response."""
    try:
        _validate(text, plan, audit)
        by_job = defaultdict(list)
        ids = {job["chunk_id"] for job in plan["jobs"]}
        for record in audit["records"]:
            span = record["value_span"]
            if (not record["origin"] or not set(record["origin"]) <= ids or record["type"] not in plan["columns"]
                    or (span is not None and not 0 <= span["start"] < span["end"] <= len(text))):
                raise ConfigurationError("Numeric focus record does not match the direct read.")
            for key in record["origin"]:
                by_job[key].append(record)
        risks = _table_risks(text, plan, audit["cells"])
        reasons = {}
        for job, receipt in zip(plan["jobs"], audit["jobs"]):
            key = job["chunk_id"]
            reasons[key] = _signals(text, job, receipt, by_job[key], risks[key])
    except (TypeError, KeyError, AttributeError, ValueError) as exc:
        raise ConfigurationError("Malformed numeric focus input. Supply the original direct plan and audit.") from exc
    return {"protocol": "numeric-focus-v2", "strategy": plan["strategy"], "source_sha256": plan["source_sha256"],
            "task_sha256": plan["task_sha256"], "selected": [key for key in reasons if reasons[key]],
            "skipped": [key for key in reasons if not reasons[key]], "reasons": reasons,
            "reason_counts": dict(Counter(reason for values in reasons.values() for reason in values))}


def apply_numeric_focus(text, plan, focus_from):
    """Match the fresh facts plan before changing its dispatch budget."""
    if plan["view"] != "facts" or not isinstance(focus_from, dict) or not {"plan", "audit"} <= focus_from.keys():
        raise ConfigurationError("Numeric focus requires view='facts' and a direct report with plan and audit.")
    direct = focus_from["plan"]
    focus = numeric_focus(text, direct, focus_from["audit"])
    keys = ("chunk_id", "input_sha256", "columns", "body", "status", "table_scope")
    if (any(direct.get(k) != plan[k] for k in ("strategy", "source_sha256", "task_sha256", "columns"))
            or direct.get("table_policy", "native") != plan["table_policy"]
            or direct.get("table_data_rows") != plan.get("table_data_rows")
            or len(direct["jobs"]) != len(plan["jobs"])
            or any(old.get(k) != new.get(k) for old, new in zip(direct["jobs"], plan["jobs"]) for k in keys)):
        raise ConfigurationError("Numeric focus requires the same source, task, table policy and assignments.")
    plan["numeric_focus"] = focus
    plan["unfocused_planned_calls"] = plan["planned_calls"]
    skipped = set(focus["skipped"])
    for job in plan["jobs"]:
        if job["chunk_id"] in skipped and job["status"] != "header_only":
            job["original_status"] = job["status"]
            job["status"] = "skipped_by_focus"
    plan["planned_calls"] = sum(j["status"] == "ready" for j in plan["jobs"])
