"""Project one joint reading collection twice, without fabricating legacy evidence."""

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import re

from .dataset import project_rows
from .dataset_annotations import finalize_annotations
from .dataset_citation import check_reading
from .dataset_identity import literal_name
from .dataset_subject_identity import _spans
from .evidence import is_missing
from .execution import digest
from .joint_evidence import Source, denied, named, purpose_evidence
from .joint_export import grade_existing
from .joint_scope import without_enumeration
from .value_location import locate_value


_USES = {"model": "model_input", "simulated": "model_output", "setting": "process_setting", "description": "description",
         "measured": "measured", "unknown": "unspecified"}


def _dataset(source, result, table):
    return {"dataset_version": "1", "source_sha256": sha256(source.encode()).hexdigest(),
            "schema": list(table["fields"]), "field_definitions": table["fields"],
            "field_types": table.get("field_types", {}), "row_subject": table["instructions"],
            "subject_label_field": table["subject"], "identity_fields": [table["subject"]],
            "status_column": "交付状态", "row_identity_location": "schema_columns",
            "unread_ranges": result.get("unread_ranges", []), "context_columns": {},
            "coverage_gaps": [g for g in result.get("gaps", []) if g.get("table") in ("", table["id"])],
            "extraction_status": "partial" if result.get("partial") else "complete",
            "lineage": {"rows": [], "objects": [], "evidence": [], "relations": []},
            "field_policies": {}, "rows": [], "observations": []}


def _observation(item, proof):
    name, key = item["subject"], item["id"]
    direct = {"label": name or None, "scope": item["point"] or None,
              "id": "obj-" + digest([name, item["experiment"], item["point"]])[:16] if name else None,
              "basis": "model_proposed", "status": "supported" if name and any(
                  named(name, r["quote"]) for r in proof.refs) else "unknown", "evidence": proof.refs}
    status = "contradicted" if item["review"] == "rejected" or item["fit"] == "rejected" else item["fit"]
    refs = []
    for ref in [*proof.refs, *proof.value_refs]:
        fields = []
        if ref in proof.value_refs:
            fields.append("value")
        if named(name, ref["quote"]):
            fields.append("entity")
        if item["unit"] and item["unit"] in ref["quote"]:
            fields.append("unit")
        entry = {"fields": fields, "span": ref, "quote": ref["quote"]}
        if fields and entry not in refs:
            refs.append(entry)
    obs = {"observation_id": key, "entity": name or None, "direct": direct, "target": direct.copy(),
           "subject_id": direct["id"], "field": item["field"], "value": item["value"],
           "unit": item["unit"] or None, "conditions": item["conditions"] or None,
           "statement_basis": "reported", "source_record": key, "source_evidence": refs,
           "source_kind": "table" if proof.table else "prose", "citation_evidence": proof.refs,
           "citation_status": "located" if not proof.reason else "unverified", "citation_reason": proof.reason,
           "value_located": bool(proof.value_refs), "target_match": "unsupported" if status == "contradicted" else status,
           "fit": {"status": status, "basis": "extraction_field_selection"}, "row_ids": [], "delivery": "detail",
           "purpose": "unspecified", "measurement_use": _USES[item["use"]], "joint_reading": item,
           "binding_status": direct["status"], "statistic": None, "evidence": proof.refs,
           "evidence_ids": [], "fit_blockers": [], "blockers": [], "field_type_status": "compatible"}
    if proof.table:
        obs.update(table_context=proof.path, table_id=proof.table)
    if item.get("conflict") or item["review"] == "uncertain":
        obs["direct_subject_status"] = "conflicting_evidence"
    return obs


def _local_pair(source, item, ref):
    """Tie each qualifier to the reported quantity, not another value in the same sentence."""
    hit = locate_value(source, item["value"], ref["start"], ref["end"])
    if not hit:
        return False
    before, after = source[ref["start"]:hit["start"]], source[hit["end"]:ref["end"]]
    if re.search(r"\d", item["value"]) and (
            re.search(r"\d\s*(?:[–—~±-]|to|至)\s*$", before)
            or re.match(r"\s*(?:[–—~±-]|to|至)\s*\d", after)):
        return False
    unit = item["unit"]
    if unit and unit not in item["value"]:
        # A unit separated by another number (or the next clause) cannot qualify the reading.
        pattern = r"\\?%" if unit == "%" else re.escape(unit)
        if not re.match(r"\s*(?:\\,|\$|\(|\{|\[)*\s*" + pattern + r"(?![a-zA-Z])", after):
            return False
    boundary = r"[;；，。\n]|\b(?:and|whereas|while|but|versus)\b|以及|而|分别|、|,(?!\d)"
    if item["kind"] == "shared":
        before = without_enumeration(before)
    left = re.split(boundary, before, flags=re.I)[-1]
    right = re.split(boundary, after, maxsplit=1, flags=re.I)[0]
    local = left + source[hit["start"]:hit["end"]] + right
    if item["partner"] and not named(item["partner"], local):
        return False
    if item["point"] and item["point"] not in local:
        return False
    return True


def _grade(source, table, item, proof):
    field = item["field"]
    if field == table["subject"] or field in table["partners"].values():
        return "C", "身份或伴随信息须与具体读数一起展示"
    if is_missing(item["value"]) or proof.reason:
        return "C", proof.reason or "原文没有有效值"
    if item.get("conflict") or item["review"] in {"uncertain", "rejected"} or item["fit"] in {"rejected", "uncertain"}:
        return "C", "存在冲突或复核未能确认对应关系"
    if item["fit"] != "supported" and item["review"] != "supported":
        return "C", "字段含义尚未证实"
    quotes = [r["quote"] for r in proof.refs]
    text = "\n".join(quotes)
    purpose_refs = purpose_evidence(source.text, item, proof)
    if any(re.search(pattern, r["quote"]) for pattern in table["excluded_uses"].get(field, [])
           for r in purpose_refs):
        return "C", "原文用途与该字段要求不一致"
    allowed = table["permitted_uses"].get(field)
    if allowed and item["use"] not in allowed:
        return "C", "无法确认该读数适用于所请求的用途"
    if item["use"] == "measured" and any(re.search(
            r"模拟输入|模拟结果|模型设定|simulation (?:input|output)|model parameter|\bsimulated\b",
            r["quote"], re.I) for r in purpose_refs):
        return "C", "模拟数据不能标注成实测"
    if item["kind"] in {"experiment", "shared"} and any(
            denied(r["quote"], item["value"]) for r in proof.value_refs):
        return "C", "原文包含否定，无法确认该设定适用"
    if item["kind"] in {"direct", "shared"} and any(
            re.search(r"\b(?:group mean|group average|pooled|averaged (?:across|over)|mean of all)\b|组平均|全组均值|整体平均",
                      r["quote"], re.I) for r in purpose_refs):
        return "C", "整组统计量不能当作单个对象的读数"
    typed = table.get("field_types", {}).get(field, {})
    if typed.get("kind") == "numeric" and not re.search(r"\d", item["value"]):
        return "C", "该字段要求数值"
    if not proof.path and not any(_local_pair(source.text, item, r) for r in proof.value_refs):
        return "C", "单位、伴随对象或测点与该读数无法一一对应"
    if item["unit"] and not any(item["unit"] in s for s in quotes):
        return "C", "所填单位在引用中无法核对"
    if item["partner"] and (field not in table["partners"] or not any(named(item["partner"], s) for s in quotes)):
        return "C", "缺少伴随对象的直接依据"
    if item["point"] and not any(item["point"] in s for s in quotes):
        return "C", "测点与原文不能对应"
    if field in table["comparisons"] and not all(
            item.get(k) and item[k] in text for k in ("comparison", "metric", "direction")):
        return "C", "最优或比较结论缺少比较范围、指标或方向"
    if item["kind"] in {"direct", "group"} and not source.direct(item, proof):
        return "C", "无法确定直接对象与读数的对应关系"
    if item["kind"] == "group":
        return "B", "只表示整组，不能分给个人或单个样品"
    if item["kind"] == "experiment":
        if item["use"] != "setting":
            return "C", "未明确样品的读数不能作为实验设定"
        return "B", "仅确认实验条件，未分配给样品"
    if item["kind"] == "shared" and field not in table["shared"]:
        return "C", "该字段没有共用依据"
    missing = []
    if field in table["units"] and not item["unit"]:
        missing.append("单位未核实")
    if field in table["partners"] and not item["partner"]:
        missing.append("未明确伴随对象，不归到具体物种")
    if item["unmatched_quotes"]:
        missing.append("部分引文未定位")
    if item["conditions"] and not any(item["conditions"] in s for s in quotes):
        missing.append("条件说明未逐字定位，详见原文")
    if item["experiment"] and not source.occasion(item, proof):
        missing.append("实验关联尚未核实")
    if item["use"] == "unknown":
        missing.append("用途尚未核实")
    if item["fit"] != "supported":
        missing.append("仅复核支持")
    if missing:
        return "B", "，".join(missing)
    return "A", "已核对原文、对象、字段和必要限定"


def _place(source, table, item, proof, obs):
    grade, reason = _grade(source, table, item, proof)
    obs["grade_reason"] = reason
    if grade == "C":
        return []
    occasion = source.occasion(item, proof)
    owners = {item["subject"]: []}
    level = "subject"
    if item["kind"] == "shared":
        owners = source.membership(item, proof)
        if owners:
            reason += "，按明确共用依据关联"
        elif item["use"] == "setting":
            owners, grade, level, reason = {"": []}, "B", "experiment", "只确认实验设定，成员范围不明"
        else:
            obs["grade_reason"] = "没有明确适用于各成员的依据"
            return []
    elif item["kind"] == "experiment":
        owners, level = {"": []}, "experiment"
    elif item["kind"] == "group":
        level = "group"
    if item["kind"] == "shared" and owners and level == "subject":
        occasion = source.experiments.get(item["experiment"])
    result = []
    for label, refs in owners.items():
        expanded = refs and not any(named(label, r["quote"]) for r in refs)
        why = reason + "，名称按原文明列的变量逐项展开，待核" if expanded else reason
        result.append({"subject": label, "level": level, "grade": "B" if expanded else grade, "reason": why,
                       "occasion": occasion, "refs": _spans(source.text, [*proof.refs, *refs]),
                       "obs": obs, "item": item})
    return result


def _resolve(placements):
    buckets = defaultdict(list)
    for p in placements:
        r = p["item"]
        occasion = (p["occasion"] or {}).get("id")
        # A broken experiment link must not silently join unrelated tests.
        scope = occasion or (r["id"] if r["experiment"] or not p["subject"] else r["conditions"])
        key = (p["subject"], p["level"], scope, r["point"], r["field"], r["partner"], r["use"])
        buckets[key].append(p)
    for bucket in buckets.values():
        own = [p for p in bucket if p["item"]["kind"] == "direct"]
        if own and len(own) < len(bucket):
            for p in bucket:
                if p not in own:
                    p["obs"].setdefault("exceptions", []).append(p["subject"])
            bucket = own
        if len({(p["item"]["value"], p["item"]["unit"]) for p in bucket}) > 1:
            for p in bucket:
                p["obs"]["grade_reason"] = "同一对象和测点的读数冲突，待核"
            continue
        first = min(bucket, key=lambda p: p["grade"])
        first["copies"] = [p for p in bucket if p is not first]
        yield first


def _companion(obs, oid, field, item):
    """Keep the metric path for context, but point the companion at its own words."""
    partner = item["partner"]
    path = obs.get("table_context") or {}
    refs = (path.get("partner_cells") or [*path.get("headers", []), *path.get("condition_context", [])]
            or obs["citation_evidence"])
    hits = []
    for ref in refs:
        for match in re.finditer(literal_name(partner), ref["quote"]):
            start = ref["start"] + match.start()
            hits.append({"fields": ["value"], "span": {"start": start, "end": start + len(partner)},
                         "quote": partner})
    paired = {**obs, "field": field, "observation_id": oid, "value": partner, "unit": None,
              "derived_from": item["id"], "source_evidence": hits, "value_located": bool(hits)}
    paired.pop("companion_id")
    if "table_context" in paired:
        paired["metric_table_context"] = paired.pop("table_context")
    return paired


def _publish(data, table, placements):
    rows = {}
    label_field = table["subject"]
    for p in _resolve(placements):
        obs, item = p["obs"], p["item"]
        exp, label = p["occasion"], p["subject"]
        key = (label, p["level"], exp["id"] if exp else None, item["point"], item["use"])
        if not exp and (item["experiment"] or not label or item["conditions"]):
            key += (item["id"],)
        field = item["field"]
        if field in table["partners"]:
            key += (field, item["partner"])
        if key not in rows:
            row_id = "row-" + digest([data["source_sha256"], table["id"], key])[:24]
            row = dict.fromkeys(data["schema"])
            row[label_field] = label or None
            proof = {"row_id": row_id, "subject_label": label or None, "record_level": p["level"],
                     "subject_id": obs["subject_id"] if label == item["subject"] else None,
                     "occasion": exp["id"] if exp else None, "occasion_label": exp["label"] if exp else None,
                     "point": item["point"], "cells": {}, "grades": {}, "reasons": {}, "observations": [],
                     "research_subjects": {}, "status": "已核对", "delivery": "confirmed", "context": []}
            data["rows"].append(row)
            data["lineage"]["rows"].append(proof)
            rows[key] = (row, proof)
        row, proof = rows[key]
        group = [p, *p["copies"]]
        ids = [v["obs"]["observation_id"] for v in group]
        row[field] = obs["value"]
        proof["cells"][field] = ids
        if label:
            proof["cells"].setdefault(label_field, []).extend(ids)
        proof["observations"].extend(ids)
        proof["grades"][field] = p["grade"]
        proof["reasons"][field] = p["reason"]
        if p["grade"] == "B":
            proof.update(status="含待核项", delivery="provisional")
        for placed in group:
            o = placed["obs"]
            o["row_ids"].append(proof["row_id"])
            o["delivery"] = "confirmed" if placed["grade"] == "A" else "provisional"
            o["research_status"] = "displayed"
            o["grade_reason"] = placed["reason"]
            proof["research_subjects"][o["observation_id"]] = {
                "id": proof["subject_id"] or proof["row_id"], "label": label or None,
                "direct_id": o["subject_id"], "direct_label": o["entity"], "route": "joint",
                "basis": "inferred" if item["kind"] == "shared" else "reported", "evidence": placed["refs"]}
        if field in table["partners"] and item["partner"]:
            companion = table["partners"][field]
            oid = item["id"] + "-partner"
            if not obs.get("companion_id"):
                obs["companion_id"] = oid
                paired = _companion(obs, oid, companion, item)
                data["observations"].append(paired)
            row[companion] = item["partner"]
            proof["cells"][companion] = [oid]
            proof["grades"][companion] = p["grade"]
            proof["reasons"][companion] = "与同一读数成对交付"
            proof["observations"].append(oid)
            proof["research_subjects"][oid] = proof["research_subjects"][item["id"]]
    data["research_projection"] = {"protocol": "joint-v1", "record_levels": True}
    for obs in data["observations"]:
        if not obs["row_ids"] and obs.get("grade_reason"):
            data["coverage_gaps"].append({"priority": 1, "reading_id": obs["observation_id"],
                "field": obs["field"], "subject": obs["entity"], "reason": obs["grade_reason"]})
    finalize_annotations(data)
    return data


def delivery_issues(source, snapshot, tables):
    """Check the very same evidence boundaries before spending a review request."""
    context = Source(source, snapshot)
    pending, placements = [], []
    for item in snapshot["readings"]:
        if item["review"] == "rejected" or item["fit"] == "rejected":
            continue
        table = tables[item["table"]]
        proof = context.check(item, table)
        obs = _observation(item, proof)
        placed = _place(context, table, item, proof, obs)
        placements.extend(placed)
        reason = None
        if not placed:
            reason = obs["grade_reason"]
        elif item["kind"] == "shared" and placed[0]["level"] == "experiment":
            reason = placed[0]["reason"]
        if reason:
            pending.append({"reading_id": item["id"], "priority": 1 if not placed else 2,
                            "subject": item["subject"], "table": item["table"],
                            "field": item["field"], "reason": reason})
    for table_id in tables:
        group = [p for p in placements if p["item"]["table"] == table_id]
        list(_resolve(group))
        for p in group:
            item = p["item"]
            if p["obs"]["grade_reason"] == "同一对象和测点的读数冲突，待核":
                pending.append({"reading_id": item["id"], "priority": 1, "subject": p["subject"],
                                "table": table_id, "field": item["field"], "reason": p["obs"]["grade_reason"]})
    return pending


def deliver(source, result, table):
    """C uses the actual observation-first row projector. D uses the joint relationships."""
    context = Source(source, result)
    data = _dataset(source, result, table)
    context.catalogue(data, result)
    placements, unmapped = [], []
    invalid = [item for item in result["readings"] if item.get("conflict")
               or item["review"] in {"uncertain", "rejected"} or item["fit"] == "rejected"]
    for item in result["readings"]:
        if item["table"] != table["id"]:
            continue
        proof = context.check(item, table)
        if any(all(old[k] == item[k] for k in ("table", "field", "subject", "value"))
               and any(a["start"] < b["end"] and b["start"] < a["end"] for a in old["spans"] for b in proof.value_refs)
               for old in invalid):
            item = {**item, "conflict": True}
        obs = _observation(item, proof)
        data["observations"].append(obs)
        placements.extend(_place(context, table, item, proof, obs))
        if item["partner"] or item["kind"] != "direct" or (proof.table and not proof.path):
            unmapped.append({"id": item["id"], "kind": item["kind"], "partner": item["partner"],
                             "reason": "原流程没有等价的关系证据，未补造旧版归属或伴随字段"})
    control = deepcopy(data)
    control["lineage"].update(objects=[], relations=[])
    control["lineage"].pop("experiments")
    for o in control["observations"]:
        reading = o["joint_reading"]
        verified = check_reading(source, o, allow_search=False)
        o.update(verified)
        if (reading["kind"] != "direct" or o.get("table_id") and not o["table_context"]
                or verified["citation_status"] != "located" or reading["point"] and not any(
                    reading["point"] in r["quote"] for r in o["evidence"])
                or reading["conditions"] and not any(reading["conditions"] in r["quote"] for r in o["evidence"])):
            o["filing_suppressed"] = True
            if not any(m["id"] == reading["id"] for m in unmapped):
                unmapped.append({"id": reading["id"], "reason": "旧流程无法核对相同的读数或限定条件"})
        o.pop("joint_reading")
        o.pop("grade_reason", None)
    legacy = project_rows(control, source, row_policy="research", subject_label_field=table["subject"])
    legacy["not_comparable"] = unmapped
    for obs in data["observations"]:
        conditions = obs["conditions"]
        if conditions and not any(conditions in r["quote"] for r in obs["citation_evidence"]):
            obs["model_conditions"], obs["conditions"] = conditions, None
    return grade_existing(legacy), _publish(data, table, placements)
