"""One source-grounded catalogue and reading pass for one or more requested tables."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from .errors import ConfigurationError, InvalidResponseError
from .joint_reader_protocol import make_prompt, parse_reply
from .joint_reader_source import SourceView, read_plan, review_windows, windows
from .models import SourceSpan


__all__ = ["read_document", "read_plan"]


def _entry(item, view):
    return {**item.model_dump(exclude={"refs", "quotes"}), **view.proof(item)}


def _valid(entry):
    return bool(entry["spans"]) and not entry["unmatched_quotes"]


def _cites(entry, text):
    return bool(text.strip()) and any(text in span["quote"] for span in entry["spans"])


def _merge_proof(record, extra):
    for key in ("spans", "quotes", "unmatched_quotes"):
        for value in extra[key]:
            if value not in record[key]:
                record[key].append(value)


def _register(catalogue, reply, view):
    for item in [*reply.subjects, *reply.experiments]:
        entry = _entry(item, view)
        if hasattr(item, "role"):
            if entry not in catalogue["subjects"]:
                catalogue["subjects"].append(entry)
            continue
        existing = next((e for e in catalogue["experiments"] if e["id"] == entry["id"]), None)
        if not existing:
            catalogue["experiments"].append(entry)
        elif entry != existing:
            # Reusing a local ID is not evidence of equal scope. Never merge
            # disjoint participant lists silently, even when their labels match.
            if any(set(entry[k]) != set(existing[k]) for k in ("members", "exceptions")) or (
                    existing["label"] != entry["label"]):
                existing["conflict"] = True
                existing.setdefault("alternatives", []).append(entry)
            elif _valid(entry):
                _merge_proof(existing, entry)


def _apply_reviews(reply, readings, view):
    for decision in reply.reviews:
        item = readings[decision.id]
        vote = _entry(decision, view)
        item["verification"] = vote
        if not _valid(vote) or decision.status == "supported" and not _cites(vote, item["value"]):
            item["review"] = "uncertain"
            continue
        item["review"] = decision.status
        if decision.status == "supported":
            _merge_proof(item, vote)


def _record(item, readings, revisions, view, stage, serial):
    entry = _entry(item, view)
    old_id = entry.pop("replaces")
    # A second look at the same cited reading cannot undo an earlier rejection.
    for existing in readings.values():
        if all(existing[key] == value for key, value in entry.items()):
            return
    new_id = f"r{serial}"
    entry.update(id=new_id, stage=stage, review="unknown")
    if old_id:
        old = readings[old_id]
        revision = {"old": deepcopy(old), "new_id": new_id, "applied": False}
        revisions.append(revision)
        core = ("table", "field", "subject", "experiment", "point", "value", "unit",
                "partner", "conditions", "use", "kind", "comparison", "metric", "direction")
        changed = any(old[k] not in ("", "unknown") and old[k] != entry[k] for k in core)
        added = [entry[k] for k in ("subject", "partner", "unit", "point") if entry[k] and not old[k]]
        if (not _valid(entry) or not _cites(entry, entry["value"])
                or any(not _cites(entry, extra) for extra in added)):
            revision["proposed"] = entry
            return
        if changed or old["review"] == "rejected" or old["fit"] == "rejected" or old.get("conflict"):
            old["review"] = old["review"] if old["review"] == "rejected" else "uncertain"
            entry["review"] = "uncertain"
            entry["conflict"] = old["conflict"] = True
        else:
            revision["applied"] = True
            del readings[old_id]
    readings[new_id] = entry


def _issue(priority, reason, table="", field="", subject="", reading_id=""):
    return {"priority": priority, "reason": reason, "reading_id": reading_id, "subject": subject,
            "table": table, "field": field}


def _gaps(catalogue, readings, tables, structure):
    experiments = {e["id"]: e for e in catalogue["experiments"]}
    subjects = list(dict.fromkeys(s["label"] for s in catalogue["subjects"] if _valid(s)))
    seen, issues = set(), []
    for item in readings.values():
        target = (item["table"], item["field"], item["subject"], item["id"])
        table, field = tables[item["table"]], item["field"]
        if item["review"] == "rejected" or item["fit"] == "rejected":
            continue
        if not _valid(item) or not _cites(item, item["value"]):
            issues.append(_issue(1, "读数缺少可定位的原文", *target))
        elif item.get("conflict") or item["review"] == "uncertain" or item["fit"] != "supported":
            issues.append(_issue(1, "读数的用途、归属或字段含义需核对", *target))
        else:
            seen.add(target[:3])
        experiment = experiments.get(item["experiment"])
        members_known = bool(experiment and _valid(experiment) and not experiment.get("conflict")
                             and experiment["members"] and all(_cites(experiment, member)
                                                               for member in experiment["members"]))
        if ((item["experiment"] and not experiment)
                or item["kind"] in ("shared", "experiment") and not members_known
                or item["kind"] == "direct" and not _cites(item, item["subject"])):
            issues.append(_issue(2, "需确认参与对象与共用条件的适用范围", *target))
        if (item["kind"] == "shared" and members_known and field in table.get("shared", ())
                and target[:3] in seen):
            seen.update((table["id"], field, name) for name in experiment["members"]
                        if name not in experiment["exceptions"])
        if field in table.get("partners", {}) and not _cites(item, item["partner"]):
            issues.append(_issue(3, "缺少配套字段的明确对象", *target))
        if field in table.get("units", ()) and not _cites(item, item["unit"]):
            issues.append(_issue(3, "需核对原文单位或表头", *target))
        if field in table.get("comparisons", ()) and not all(
                item[k] for k in ("metric", "comparison", "direction")):
            issues.append(_issue(3, "比较范围、指标或方向不完整", *target))
    for table in tables.values():
        for subject in subjects:
            for field in table.get("required", ()):
                if (table["id"], field, subject) not in seen:
                    issues.append(_issue(4, "研究对象缺少核心字段", table["id"], field, subject))
        for field in table["fields"]:
            if field == table["subject"] or field in table.get("partners", {}).values():
                continue
            if not any(t == table["id"] and f == field for t, f, _ in seen):
                issues.append(_issue(5, "尚未找到这一字段的可靠记录", table["id"], field))
    # Once a table supplied relevant readings, a completely untouched data row
    # is a retrieval lead. It is never itself evidence for a missing value.
    for grid in structure.tables:
        if not grid.cells:
            continue
        covered = {i for i, row in enumerate(grid.rows) if i not in grid.header_rows
                   and any(s["start"] < row.end and row.start < s["end"]
                           for item in readings.values() for s in item["spans"])}
        if not covered:
            continue
        for i, row in enumerate(grid.rows):
            if i not in covered and i not in grid.header_rows:
                issues.append({**_issue(4, "相关表格中有整行没有对应读数"), "start": row.start, "end": row.end,
                               "row_ref": f"{grid.table_id}:row{i}"})
    return sorted(issues, key=lambda x: x["priority"])


def _known(catalogue):
    # Model-written summaries are never passed as source evidence. The actual
    # cited substrings are sent separately, with their original coordinates.
    return {key: [{k: v for k, v in item.items() if k not in
                   ("spans", "quotes", "unmatched_quotes", "alternatives")}
                  for item in entries if _valid(item) and not item.get("conflict")]
            for key, entries in catalogue.items()}


def _targets(issues, readings):
    result = {}
    for issue in issues:
        key = issue["reading_id"]
        if key in readings:
            result[key] = {k: value for k, value in readings[key].items()
                           if k not in ("verification", "spans", "unmatched_quotes", "stage")}
    return result


def read_document(source: str, tables: list[dict], ask, *, max_model_calls: int,
                  max_analysis_calls: int, pass_calls: int, inspect_delivery=None) -> dict:
    """Read each body once, then verify existing claims and look for omissions once.

    The caller persists raw replies and owns the network ledger. No transport or
    account error is retried here. An invalid reply leaves the whole body unread.
    """
    if any(type(n) is not int or n < 0 for n in (max_analysis_calls, pass_calls)):
        raise ConfigurationError("Review and reread budgets must be nonnegative integers.")
    by_table = {t["id"]: t for t in tables}
    if not tables or len(by_table) != len(tables):
        raise ConfigurationError("Joint reading needs distinct table ids.")
    structure, roster, blocks, skipped = windows(source, max_model_calls)
    catalogue = {"subjects": [], "experiments": []}
    readings, revisions, errors, checks = {}, [], [], []
    counts = Counter()
    serial = 0

    def request(stage, body, issues=()):
        nonlocal serial
        targets = _targets(issues, readings)
        extra = [SourceSpan(start=s["start"], end=s["end"])
                 for records in catalogue.values() for item in records if _valid(item)
                 for s in item["spans"]]
        view = SourceView(source, structure, body, extra)
        prompt = make_prompt(stage, tables, _known(catalogue), view, issues, list(targets.values()))
        counts[stage] += 1
        try:
            reply = parse_reply(ask(stage, prompt), stage, by_table, targets)
        except InvalidResponseError:
            errors.append({"stage": stage, "call": counts[stage], "reason": "返回格式不完整或不符合约定"})
            return False
        _register(catalogue, reply, view)
        _apply_reviews(reply, readings, view)
        for item in reply.readings:
            serial += 1
            _record(item, readings, revisions, view, stage, serial)
        if issues:
            checks.append({"stage": stage, "issues": issues, "outcome": reply.outcome,
                           "reviewed": [r.id for r in reply.reviews]})
        return True

    for window in roster:
        request("roster", [window])
    completed = []
    for window in blocks:
        if request("read", [window]):
            completed.append(window)
        else:
            skipped.append(window)

    def issues():
        found = _gaps(catalogue, readings, by_table, structure)
        if not inspect_delivery:
            return found
        snapshot = {**catalogue, "readings": list(readings.values()),
                    "unread_ranges": [{"start": w.start, "end": w.end} for w in skipped]}
        local = inspect_delivery(source, snapshot, by_table)
        keys = {issue["reading_id"] for issue in local}
        return sorted([*local, *(g for g in found if g["reading_id"] not in keys)], key=lambda g: g["priority"])

    # Several missing attributes can belong to the same reading. Ask the
    # reviewer once for that reading, with original companion evidence.
    review = {}
    for gap in issues():
        if gap["reading_id"]:
            review.setdefault(gap["reading_id"], gap)
    for key, item in readings.items():
        review.setdefault(key, _issue(6, "独立核对对象、属性和读数", item["table"], item["field"],
                                      item["subject"], key))
    ordered = sorted(review.values(), key=lambda g: g["priority"])
    for pos in range(0, min(len(ordered), max_analysis_calls * 8), 8):
        group = ordered[pos:pos + 8]
        request("review", review_windows(source, group, readings, completed, by_table), group)

    # Freeze the list before the single optional pass. A missed field never
    # causes an unbounded "try again until filled" loop.
    gaps = issues()
    if completed:
        for pos in range(0, min(len(gaps), pass_calls * 5), 5):
            group = gaps[pos:pos + 5]
            request("reread", review_windows(source, group, readings, completed, by_table), group)
    return {**catalogue, "readings": list(readings.values()), "revisions": revisions,
            "gaps": issues(), "checks": checks, "errors": errors,
            "unreviewed_ids": [key for key, value in readings.items() if "verification" not in value],
            "calls": dict(counts), "partial": bool(skipped or errors),
            "unread_ranges": [{"start": w.start, "end": w.end} for w in sorted(skipped, key=lambda w: w.start)]}
