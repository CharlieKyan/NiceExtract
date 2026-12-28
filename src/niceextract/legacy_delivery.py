"""Re-grade a frozen research dataset offline. Keep every original observation and its prior placement."""

from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import re

from .dataset_citation import _unit_follows, reading_sentence
from .value_location import locate_value
from .dataset_research_table import ResearchTables
from .dataset_subject_identity import _span
from .evidence import is_missing
from .execution import digest
from .legacy_delivery_evidence import companion, complete_note, setting_sentence
from .verification_sources import evidence_exclusions, touches_unread


_REASONS = {
    "field_mismatch": "原始属性或用途与目标列不符",
    "value_evidence_missing": "原文读数、单位或适用条件尚未核实",
    "direct_owner_unresolved": "尚不能确定实际测量对象",
    "field_fit_unresolved": "尚不能确认该值是否适用于目标列",
    "conflicting_attribution": "多个归属相互冲突",
    "withheld": "原记录未能确认适用对象或存在明确排除",
    "incomplete_cell_path": "尚不能核实原表的行、列或脚注",
    "corroborating_mention": "同一事实的重复提及",
}


def _allowed_threshold(obs, rules, source):
    """Keep an existing, explicitly requested threshold in the research view only."""
    prop = obs.get("source_property")
    if (not prop or obs.get("research_status") != "displayed" or obs.get("delivery") != "provisional"
            or obs.get("measurement_use") != "classification_threshold" or obs.get("statement_basis") != "reported"
            or not any(_span(source, r) and prop in r["quote"] for r in obs.get("citation_evidence", ()))):
        return False
    definition = rules.get("fields", {}).get(obs["field"], "")
    return any(prop in clause and "classification_threshold" in clause
               and not re.search(r"排除|仅作备注|仅备注|不可|不得|\bexclude|\bnotes? only", clause, re.I)
               for clause in re.split(r"[。；;\n]", definition))


def _comparison(obs, source, blocked):
    for ref in obs.get("citation_evidence", ()):
        if not _span(source, ref) or touches_unread(ref, blocked):
            continue
        text = ref["quote"]
        if re.search(r"(?:所有|相比|系列中|各组中)[^。；]{1,80}(?:最高|最低|最大|最小|最优)", text):
            return ref
        direction = re.search(r"\b(?:highest|lowest|greatest|best|worst|smallest|largest)\s+(\S.+)", text, re.I)
        if not direction:
            continue
        if re.search(r"\b(?:among|of all|compared (?:to|with)|in the series|than those|similar to that of)\b",
                     text, re.I):
            return ref
        # A preceding comparison may name the set only when it repeats the
        # same metric verbatim in this paragraph, including its qualifier.
        metric = re.split(r"\s+(?:at|for|on|\$\\left)\b", direction[1], maxsplit=1)[0].strip(" .")
        previous = ref["start"] - 1
        while previous >= 0 and source[previous] in " \t":
            previous -= 1
        if previous < 0 or source[previous] in "\n\r":
            continue
        before = reading_sentence(source, {"start": previous, "end": previous + 1})
        if (before and before["end"] == ref["start"] and not touches_unread(before, blocked)
                and re.match(r"Compared (?:with|to)\b", before["quote"].strip(), re.I)
                and len(metric.split()) >= 2 and metric in before["quote"]):
            return before
    return None


def _unsafe(obs, rules, source, blocked):
    fit = obs.get("fit") or {}
    mismatch = obs.get("field_excluded") or obs.get("target_match") == "unsupported" or fit.get("status") == "contradicted"
    if (obs.get("field_type_status") == "excluded"
            or mismatch and not (fit.get("reason") == "legacy_field_mismatch" and _allowed_threshold(obs, rules, source))):
        return "字段含义、用途或数据类型不符"
    field = obs["field"]
    use = obs.get("measurement_use")
    allowed = rules.get("permitted_uses", {}).get(field)
    category = {"model_input": "model", "model_output": "simulated", "process_setting": "setting",
                "derived_setting": "setting", "measured": "measured", "description": "description"}.get(use)
    if allowed and category and category not in allowed:
        return "原文标明的测量用途不符合该列要求"
    labels = [obs.get("source_property"), use]
    for pattern in rules.get("excluded_uses", {}).get(field, ()):
        if any(label and re.search(pattern, label) for label in labels):
            return "原文属性的用途与目标列冲突"
    if field in rules.get("comparisons", ()) and not _comparison(obs, source, blocked):
        return "缺少明确的比较范围、指标或方向"
    if touches_unread(obs.get("citation_evidence", []), blocked):
        return "引用覆盖未读原文"
    return None


def _add_cell(row, proof, obs, evidence, route):
    field = obs["field"]
    oid = obs["observation_id"]
    row[field] = obs["value"]
    proof["cells"][field] = [oid]
    proof["observations"].append(oid)
    proof.setdefault("cell_routes", {})[field] = {"route": route, "observation_ids": [oid],
                                                  "evidence": evidence, "job_ids": []}
    proof.setdefault("cell_annotations", {})[field] = [
        {"observation_id": oid, "value": obs["value"], "evidence": evidence, "citation_status": "located"}]
    obs["row_ids"] = [proof["row_id"]]


def _new_row(data, items, level, label, route):
    subject = data["subject_label_field"]
    row = dict.fromkeys(data["schema"])
    row[subject] = label
    ids = [o["observation_id"] for o, _ in items]
    rid = "row-" + digest([data["source_sha256"], "legacy-grade-v1", ids])[:24]
    proof = {"row_id": rid, "record_level": level, "subject_label": label, "subject_id": None,
             "cells": {subject: ids} if label else {}, "observations": [], "context": [],
             "status": "研究表展示", "delivery": "provisional", "scope": None, "original_row_ids": []}
    if level == "experiment":
        proof["occasion"] = "occasion-" + digest([data["source_sha256"], items[0][1][0]["start"]])[:24]
    for obs, refs in items:
        _add_cell(row, proof, obs, refs, route)
        direct_id = (obs.get("direct") or {}).get("id")
        obs.update(delivery="provisional", research_status="displayed", research_reason=route,
                   research_subject={"id": direct_id or rid, "direct_id": direct_id,
                                     "label": label, "direct_label": label, "evidence": refs,
                                     "route": route, "basis": "reported", "record_level": level})
        if obs.get("conditions") and obs["conditions"] not in proof["context"]:
            proof["context"].append(obs["conditions"])
    if label:
        proof["subject_id"] = items[0][0]["direct"].get("id")
        proof["cell_routes"][subject] = {"route": route, "observation_ids": ids, "evidence": items[0][1],
                                         "job_ids": []}
    data["rows"].append(row)
    data["lineage"]["rows"].append(proof)


def _recover(data, source, rules, blocked):
    if len(data["identity_fields"]) != 1:
        return
    denied = {oid for d in (data.get("subject_organization") or {}).get("decisions", ())
              for oid in d.get("observation_ids", ())}
    denied.update(v["observation_id"] for v in (data.get("formal_projection") or {}).get("decisions", ())
                  if v.get("choice") in ("exclude", "outside", "uncertain"))
    grid = None
    groups = defaultdict(list)
    for obs in data["observations"]:
        if (obs.get("row_ids") or obs["observation_id"] in denied or obs["field"] in data["identity_fields"]
                or obs.get("blockers") or obs.get("fit_blockers") or obs.get("filing_disagreement")
                or obs.get("projection_reason") or obs.get("corroborates") or obs.get("formal_status") == "duplicate"
                or is_missing(obs.get("value")) or _unsafe(obs, rules, source, blocked)):
            continue
        if obs.get("source_kind") == "prose":
            clause = setting_sentence(obs, source, rules, blocked)
            if clause:
                groups[clause["start"]].append((obs, [clause]))
        elif (obs.get("table_context") or {}).get("qualifier_gap") == "qualifier_scope_unconfirmed":
            if grid is None:
                grid = ResearchTables(source).grid
            path = complete_note(grid, obs, blocked)
            if path:
                obs["original_table_context"] = obs["table_context"]
                obs["table_context"] = path
                refs = [path["owner"], path["value"], *path["headers"], *path["condition_context"]]
                _new_row(data, [(obs, refs)], "subject", obs["entity"], "linked_note")
    for items in groups.values():
        counts = Counter(o["field"] for o, _ in items)
        if all(n == 1 for n in counts.values()):
            _new_row(data, items, "experiment", None, "setting_only")


def _attach_partner(row, proof, field, obs, partner, source, rules, blocked):
    match = companion(obs, source, rules, blocked)
    if not match:
        return None
    value, ref = match
    oid = "companion-" + digest([obs["observation_id"], field, partner, value, proof["row_id"]])[:24]
    refs = [ref, *proof.get("cell_routes", {}).get(field, {}).get("evidence", [])]
    if touches_unread(refs, blocked):
        return None
    part = {"observation_id": oid, "derived_from": obs["observation_id"], "source_kind": obs["source_kind"],
            "entity": obs["entity"], "field": partner, "record_type": partner, "value": value, "unit": None,
            "conditions": obs.get("conditions"), "citation_evidence": refs, "citation_status": "located",
            "source_evidence": [{"fields": ["value"], "quote": value, "span": {"start": ref["start"], "end": ref["end"]}}],
            "statement_basis": "reported", "value_located": True, "delivery": obs["delivery"],
            "direct": obs.get("direct"), "target": obs.get("target"), "research_status": "displayed",
            "purpose": obs.get("purpose", "unspecified"), "research_subject": obs.get("research_subject")}
    _add_cell(row, proof, part, refs, "linked_companion")
    return part


def _reading_support(obs, source, refs):
    """Even an archived 'confirmed' flag cannot establish a missing reading."""
    value = str(obs["value"])
    if not re.match(r"^[+−-]?\d", value):
        return (obs.get("delivery") != "confirmed" or any(
            locate_value(source, value, r["start"], r["end"]) for r in refs))
    hits = [(r, locate_value(source, value, r["start"], r["end"])) for r in refs]
    if not any(hit for _, hit in hits):
        return False
    unit = obs.get("unit")
    if not unit:
        return True
    if obs.get("table_context"):
        # The bound physical header can contain unit scales or mathematical markup.
        return any(unit in r["quote"] for r in refs) or (
            obs.get("value_located") is True and obs.get("delivery") != "confirmed"
            and any(re.search(r"\\(?:times|mathrm|circ)|\^|×|⁻", r["quote"]) for r in refs))
    if any(hit and _unit_follows(source, hit, unit, r["end"]) for r, hit in hits):
        return True
    # In math typography the printed unit may itself be inside the quantity.
    return (obs.get("value_located") is True and obs.get("delivery") != "confirmed"
            and any(hit and (unit in r["quote"] or unit == "°C" and re.search(
                r"(?:\\circ|°|℃).{0,20}(?:C|℃)|℃", r["quote"])) for r, hit in hits))


def _grade_row(data, row, proof, by_id, source, rules, blocked):
    grades, reasons = {}, {}
    proof.update(grades=grades, reasons=reasons)
    original = {field for field in data["schema"] if not is_missing(row.get(field))}
    for field in data["schema"]:
        if field in data["identity_fields"] or is_missing(row.get(field)):
            continue
        readings = [by_id[i] for i in proof["cells"][field]]
        if not readings:
            raise ValueError("A displayed value requires a source observation.")
        reason = next((r for o in readings if (r := _unsafe(o, rules, source, blocked))), None)
        route = proof.get("cell_routes", {}).get(field, {})
        if not reason:
            for obs in readings:
                refs = obs.get("citation_evidence") or route.get("evidence")
                if (not refs or not all(_span(source, ref) for ref in refs) or touches_unread(refs, blocked)
                        or obs.get("value_located") is False or obs["field"] != field
                        or not _reading_support(obs, source, refs)
                        or len(readings) == 1 and str(obs["value"]) != str(row[field])):
                    reason = "原记录和此格读数或证据不一致"
                    break
        if reason:
            for obs in readings:
                obs["grade_reason"] = reason
            row[field] = None
            for key in ("cells", "cell_routes", "cell_annotations"):
                proof.get(key, {}).pop(field, None)
            continue
        notes = []
        if any(_allowed_threshold(o, rules, source) for o in readings):
            notes.append("按任务要求仅展示条件阈值，不能当作对象的实测属性")
        if field in rules.get("comparisons", ()):
            for obs in readings:
                ref = _comparison(obs, source, blocked)
                if ref and ref not in obs["citation_evidence"]:
                    notes.append("比较范围见上句，待核")
                    obs["comparison_context"] = ref
                    obs.setdefault("research_use_evidence", []).append(ref)
                    proof["cell_routes"][field]["evidence"].append(ref)
        if field in rules.get("permitted_uses", {}) and any(
                o.get("measurement_use") not in {"measured", "model_input", "model_output", "process_setting",
                                                  "derived_setting", "description"} for o in readings):
            notes.append("旧记录尚未确认用途")
        if field in rules.get("units", ()) and any(not o.get("unit") for o in readings):
            notes.append("未核实单位")
        if proof.get("record_level") == "experiment":
            notes.append("原文支持实验条件，未确认具体参与者")
        if any(o.get("research_reason") == "linked_note" for o in readings):
            notes.append("同一原表的数值、表头和标记脚注已关联，待复核")
        if not notes and any(o["delivery"] != "confirmed" for o in readings):
            notes.append("原流程研究展示，归属或适用条件待核")
        grades[field] = "B" if notes else "A"
        reasons[field] = "，".join(notes) or "原流程正式通过"
    for field, partner in rules.get("partners", {}).items():
        if field not in grades or not is_missing(row.get(partner)):
            continue
        ids = proof["cells"][field]
        single = sum(k in grades and p == partner for k, p in rules["partners"].items()) == 1
        part = (_attach_partner(row, proof, field, by_id[ids[0]], partner, source, rules, blocked)
                if single and len(ids) == 1 else None)
        if part:
            data["observations"].append(part)
            by_id[part["observation_id"]] = part
            grades[partner] = grades[field]
            reasons[partner] = "原文表头或脚注明确标识，随对应读数分级"
        else:
            grades[field] = "B"
            reasons[field] = "未核实配套字段 " + partner + "。" + reasons[field]
    for partner in set(rules.get("partners", {}).values()):
        if partner not in grades:
            continue
        metrics = [k for k, v in rules["partners"].items() if v == partner and k in original]
        paired = [k for k in metrics if k in grades]
        if metrics and not paired:
            for oid in proof["cells"][partner]:
                by_id[oid]["grade_reason"] = "对应读数已被排除，不能单独展示配套字段"
            row[partner] = None
            for key in ("cells", "cell_routes", "cell_annotations", "grades", "reasons"):
                proof.get(key, {}).pop(partner, None)
        elif paired and (len(paired) > 1 or any(grades[k] == "B" for k in [partner, *paired])):
            for key in [partner, *paired]:
                if grades[key] == "A":
                    grades[key] = "B"
                    reasons[key] = "与此读数配套的字段仍需核对"
    return bool(grades)


def regrade(data: dict, source: str, rules: dict) -> dict:
    """Project grades A/B for display, leaving C in detail; never change the frozen input."""
    if sha256(source.encode("utf-8")).hexdigest() != data.get("source_sha256"):
        raise ValueError("Source differs from the frozen dataset.")
    if rules.get("subject", data["subject_label_field"]) != data["subject_label_field"]:
        raise ValueError("The subject must match the frozen dataset.")
    if data.get("legacy_regraded"):
        raise ValueError("Regrade the original dataset, not a previous projection.")
    result = deepcopy(data)
    by_id = {obs["observation_id"]: obs for obs in result["observations"]}
    if len(by_id) != len(result["observations"]):
        raise ValueError("Duplicate observation IDs in frozen dataset.")
    for obs in by_id.values():
        obs["prior_placement"] = {"row_ids": obs.get("row_ids", []), "delivery": obs["delivery"]}
    blocked = evidence_exclusions(result, source=source)
    _recover(result, source, rules, blocked)
    rows, proofs = [], []
    placements = defaultdict(list)
    for row, proof in zip(result["rows"], result["lineage"]["rows"], strict=True):
        if not _grade_row(result, row, proof, by_id, source, rules, blocked):
            continue
        rows.append(row)
        proofs.append(proof)
        for field, grade in proof["grades"].items():
            for oid in proof["cells"][field]:
                placements[oid].append((proof["row_id"], grade, proof["reasons"][field]))
    for oid, obs in by_id.items():
        items = placements[oid]
        obs["row_ids"] = list(dict.fromkeys(k for k, _, _ in items))
        obs["grade"] = min((g for _, g, _ in items), default="C")
        if items:
            if obs["grade"] == "B":
                obs.update(delivery="provisional", research_status="displayed")
            obs["grade_reason"] = "｜".join(dict.fromkeys(r for _, _, r in items))
        else:
            obs["delivery"] = "detail"
            obs["grade_reason"] = (obs.get("grade_reason") or _REASONS.get(obs.get("formal_reason"))
                                   or "缺少可独立交付的属性或对应证据")
    result["rows"] = rows
    result["lineage"]["rows"] = proofs
    result["legacy_regraded"] = {"version": 1, "calls": 0, "counts": dict(Counter(o["grade"] for o in by_id.values()))}
    return result
