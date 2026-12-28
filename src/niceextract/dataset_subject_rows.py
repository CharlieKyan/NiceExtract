"""Lay out one document's source-linked observations at their concrete subject and occasion."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from bisect import bisect_right

from .verification_sources import evidence_exclusions
from .dataset_annotations import finalize_annotations
from .dataset_citation import _sentence_spans
from .dataset_statistics import set_statistic_columns
from .execution import digest
from .value_location import _math_spelling


@dataclass
class _Fact:
    obs: dict
    identity: dict
    proofs: list
    value: object
    repeats: list = field(default_factory=list)

    @property
    def members(self):
        return [self, *self.repeats]


def _unique(values):
    return list(dict.fromkeys(values))


def _reading_context(obs):
    return tuple(obs.get(k) for k in ("conditions", "statistic", "statistic_kind", "measurement_use", "purpose"))


def _fixed(fact, fixed_fields):
    obs = fact.obs
    direct = obs.get("direct", {})
    exact_object = (fact.identity.get("fixed") is True
                    or direct.get("label") == fact.identity.get("label")
                    or direct.get("id") is not None and direct["id"] == obs.get("target", {}).get("id"))
    return (exact_object and obs.get("property_scope") != "occasion"
            and (fact.identity.get("fixed") is True or obs["field"] in fixed_fields
                 or obs.get("property_scope") == "object")
            and obs.get("citation_status") == "located" and not obs.get("conditions")
            and obs.get("statistic_kind") in {None, "point"} and not obs.get("statistic")
            and obs.get("purpose") in {None, "unspecified"}
            and obs.get("measurement_use") in {None, "unspecified", "measured"}
            and not obs.get("field_excluded")
            and obs.get("field_type_status") not in {"review", "excluded"}
            and not obs.get("filing_disagreement")
            and obs.get("field_applicability") not in {"excluded", "uncertain"})


def _repetition_key(fact, fixed_fields, label):
    obs = fact.obs
    if obs.get("citation_status") != "located" or obs.get("filing_disagreement"):
        return None
    printed = str(obs.get("value", "")).strip()
    # A sentence can mention the same number twice. Only an exact value-token
    # span or the particular table value cell identifies its physical occurrence.
    table = (obs.get("table_context") or {}).get("value") or {}
    spans = tuple(sorted((s["start"], s["end"]) for s in obs.get("citation_evidence", [])
                         if s.get("quote", "").strip() == printed and "start" in s and "end" in s))
    # A statement of identity or an established object-wide property can have many
    # independent mentions. For measurements insist on the same source occurrence.
    if obs["field"] == label or _fixed(fact, fixed_fields):
        source = ("object",)
    elif table.get("ref") and isinstance(table.get("start"), int):
        source = ("table-cell", table["ref"], table["start"])
    elif spans:
        source = ("occurrence", spans)
    else:
        return None
    direct = obs.get("direct", {})
    return (source, obs["field"], str(fact.value), obs.get("unit"), obs.get("source_property"), direct.get("label"),
            direct.get("scope"), obs.get("statement_basis"), obs.get("value_role"), *_reading_context(obs))


def _collapse(facts, fixed_fields, label):
    seen, unique = {}, []
    for fact in facts:
        key = _repetition_key(fact, fixed_fields, label)
        if key is not None and key in seen:
            other = seen[key]
            other.repeats.append(fact)
            oid = fact.obs["observation_id"]
            fact.obs["corroborates"] = other.obs["observation_id"]
            ids = other.obs.setdefault("corroborating_observations", [])
            if oid not in ids:
                ids.append(oid)
        else:
            if key is not None:
                seen[key] = fact
            unique.append(fact)
    return unique


def _same_statement_ranges(facts, sentences, starts):
    """Recognize parallel measured ranges anchored in one sentence to one entity mention."""
    possible = defaultdict(list)
    for fact in facts:
        obs = fact.obs
        if (obs.get("numeric_shape") != "range" or obs.get("measurement_use") != "measured"
                or obs.get("purpose") not in {None, "unspecified", "reported_range"}
                or obs.get("citation_status") != "located" or obs.get("record_group")):
            continue
        values = obs.get("citation_evidence") or []
        if not values or any("start" not in s or "end" not in s for s in values):
            continue
        index = bisect_right(starts, min(s["start"] for s in values)) - 1
        if index < 0 or max(s["end"] for s in values) > sentences[index]["end"]:
            continue
        sentence = sentences[index]
        def in_sentence(span):
            a, b = span.get("start"), span.get("end")
            return (type(a) is int and type(b) is int and sentence["start"] <= a < b <= sentence["end"]
                    and sentence["quote"][a-sentence["start"]:b-sentence["start"]] == span.get("quote"))
        if not all(in_sentence(span) for span in values):
            continue
        for entry in obs.get("source_evidence", []):
            anchor = {"quote": entry.get("quote"), **(entry.get("span") or {})}
            if "entity" in entry.get("fields", []) and in_sentence(anchor):
                key = (index, anchor["start"], anchor["end"], obs.get("conditions"), obs.get("statistic"))
                possible[key].append(fact)
    matches = defaultdict(set)
    for key, facts_in_clause in possible.items():
        if len(facts_in_clause) > 1 and len({f.obs["field"] for f in facts_in_clause}) == len(facts_in_clause):
            for f in facts_in_clause:
                matches[f.obs["observation_id"]].add(key)
    return {oid: next(iter(keys)) for oid, keys in matches.items() if len(keys) == 1}


def _lanes(facts, fixed_fields, identities, sentences, starts):
    """Pair repeated columns only at an attested source record and reading context."""
    counts = Counter(f.obs["field"] for f in facts if f.obs["field"] not in identities)
    repeated = any(n > 1 for n in counts.values())
    parallel = _same_statement_ranges(facts, sentences, starts) if sentences else {}
    shared, sessions = [], defaultdict(list)
    for fact in facts:
        obs = fact.obs
        if obs["field"] in identities or counts[obs["field"]] == 1 and _fixed(fact, fixed_fields):
            shared.append(fact)
            continue
        group = obs.get("record_group")
        if obs["observation_id"] in parallel:
            sessions[("parallel-ranges", parallel[obs["observation_id"]])].append(fact)
            continue
        if group:
            record = ("record", digest(group))
        elif repeated:
            record = ("prior-row", fact.proofs[0]["row_id"])
        else:
            record = ("subject",)
        context = _reading_context(obs)
        if not group and not repeated and obs.get("purpose") in {None, "unspecified"}:
            # The general description and one independently reported property may
            # share a subject row. A model setting or a condition still has its own scope.
            if obs.get("measurement_use") in {None, "unspecified", "measured"}:
                context = (obs.get("conditions"), obs.get("statistic"), None, None, None)
        sessions[(record, context)].append(fact)

    lanes = []
    for batch in sessions.values():
        if len({f.obs["field"] for f in batch}) < len(batch):
            lanes.extend([*shared, f] for f in batch)
        else:
            lanes.append([*shared, *batch])
    return lanes or [shared]


def _collect(data, identities):
    label = data.get("subject_label_field")
    secondary = [f for f in data.get("identity_fields", ()) if f != label]
    by_id = {obs["observation_id"]: obs for obs in data["observations"]}
    groups, withheld = defaultdict(dict), []
    for row, proof in zip(data["rows"], data["lineage"]["rows"], strict=True):
        identity_ids = [oid for f in secondary for oid in proof["cells"].get(f, ())
                        if by_id[oid]["field"] == f]
        independent = [oid for oid in proof["observations"] if oid not in identity_ids
                       and (identities.get(oid) or {}).get("action") != "withhold"]
        used_keys = []
        for oid in proof["observations"]:
            obs = by_id[oid]
            decision = identities.get(oid) or {}
            if decision.get("action") == "withhold":
                withheld.append(oid)
                continue
            if independent and oid in identity_ids:
                continue
            known = bool(decision.get("key"))
            # Keep unresolved, same-spelling labels from different original rows apart.
            key = ("subject", decision["key"]) if known else ("original", proof["row_id"])
            key = (*key, tuple(row.get(f) for f in secondary))
            if (label and known and obs["field"] == label and decision.get("label") != obs["value"]
                    and not decision.get("reviewed")):
                # "Object D belongs to unit U" can be an observed schema field.
                # A filing name is never allowed to overwrite the explicitly reported U.
                key = ("identity-value", proof["row_id"], oid)
            members = groups[key]
            used_keys.append(key)
            if oid in members:
                members[oid].proofs.append(proof)
                continue
            obs_field = obs["field"]
            value = obs["value"]
            # A projection may have applied a reader correction. A merged statistical
            # cell, however, has several values; recover each reading from its own record.
            if proof["cells"].get(obs_field) == [oid] and row.get(obs_field) is not None:
                value = row[obs_field]
            members[oid] = _Fact(obs, decision, [proof], value)
        if independent:
            for key in _unique(used_keys):
                for oid in identity_ids:
                    if (identities.get(oid) or {}).get("action") == "withhold":
                        continue
                    obs = by_id[oid]
                    members = groups[key]
                    if oid not in members:
                        members[oid] = _Fact(obs, {}, [proof], row[obs["field"]])
                    elif proof not in members[oid].proofs:
                        members[oid].proofs.append(proof)
    return groups, _unique(withheld)


def _subject_receipts(fact, label, original):
    oid, identity = fact.obs["observation_id"], fact.identity
    if identity.get("key"):
        spans = identity.get("evidence") or []
        return [{"observation_id": oid, "subject_id": identity["key"], "value": label,
                 "direct_subject_id": fact.obs.get("direct", {}).get("id"),
                 "statement_basis": identity.get("statement_basis", "inferred"),
                 "citation_status": "located" if spans else "unverified",
                 "reason": identity.get("reason"), "evidence": spans}]
    saved = [r for p in fact.proofs for r in p.get("subject_annotations", [])
             if r.get("observation_id") == oid and r.get("value") == label]
    if not saved:
        saved = [r for p in fact.proofs for r in p.get("cell_annotations", {}).get(original, [])
                 if r.get("observation_id") == oid and r.get("value") == label]
    return saved


def _make_row(data, lane, group):
    members = [m for fact in lane for m in fact.members]
    by_id = {m.obs["observation_id"]: m for m in members}
    proofs = {p["row_id"]: p for m in members for p in m.proofs}
    primary = next(iter(proofs.values()))
    decision = next((m.identity for m in members if m.identity.get("key")), {})
    name = decision.get("label") or primary.get("subject_label")
    column = data.get("subject_label_field")
    row = dict.fromkeys(data["schema"])
    cells = defaultdict(list)
    for fact in lane:
        field_name = fact.obs["field"]
        row[field_name] = fact.value
        cells[field_name].extend(m.obs["observation_id"] for m in fact.members)
    reviewed_name = any(f.obs["field"] == column and f.identity.get("reviewed") for f in members)
    if column and name and (not cells.get(column) or reviewed_name):
        row[column] = name
        cells[column] = list(by_id)
    original_ids = list(proofs)
    row_id = "row-" + digest([data["source_sha256"], "concrete-subject", group, list(by_id)])[:24]
    proof = {"row_id": row_id, "subject_label": name, "subject_id": decision.get("key") or primary.get("subject_id"),
             "scope": decision.get("scope") if decision.get("key") else primary.get("scope"),
             "cells": dict(cells), "observations": list(by_id), "original_row_ids": original_ids,
             "status": "｜".join(_unique(t for p in proofs.values() for t in p["status"].split("｜"))),
             "delivery": "confirmed" if all(p["delivery"] == "confirmed" for p in proofs.values()) else "provisional",
             "context": _unique(t for p in proofs.values() for t in p.get("context", []))}
    candidates = [c for p in proofs.values() for c in p.get("subject_candidates", [])]
    if candidates:
        proof["subject_candidates"] = list({digest(c): c for c in candidates}.values())
    subject = [r for m in members for r in _subject_receipts(m, name, column)]
    return row, proof, subject


def organize_subject_rows(data, identities, *, fixed_fields=(), source=None):
    """Reshape an assembled snapshot, retaining original readings, evidence and row IDs in lineage."""
    if data.get("subject_organization"):
        raise ValueError("Subject organization requires the original data projection.")
    fixed = set(fixed_fields)
    if fixed.difference(data["schema"]):
        raise ValueError("Fixed fields must belong to the task schema.")
    groups, withheld = _collect(data, identities)
    previous_count = len(data["rows"])
    for obs in data["observations"]:
        obs["row_ids"] = []
        if obs["observation_id"] in withheld:
            obs["delivery"] = "detail"
    data["rows"], data["lineage"]["rows"] = [], []
    receipts = []
    by_id = {obs["observation_id"]: obs for obs in data["observations"]}
    identity_fields = set(data.get("identity_fields", ()))
    label_field = data.get("subject_label_field")
    if label_field:
        identity_fields.add(label_field)
    sentences = list(_sentence_spans(source, evidence_exclusions(data))) if source else []
    starts = [s["start"] for s in sentences]
    for group, obs_map in groups.items():
        facts = _collapse(obs_map.values(), fixed, label_field)
        for lane in _lanes(facts, fixed, identity_fields, sentences, starts):
            row, proof, annotations = _make_row(data, lane, group)
            data["rows"].append(row)
            data["lineage"]["rows"].append(proof)
            receipts.append(annotations)
            for oid in proof["observations"]:
                by_id[oid]["row_ids"].append(proof["row_id"])
    set_statistic_columns(data)
    finalize_annotations(data)
    for row, proof, annotations in zip(data["rows"], data["lineage"]["rows"], receipts, strict=True):
        if annotations:
            proof["subject_annotations"] = annotations
            if label_field in proof["cells"] and row.get(label_field) == proof["subject_label"]:
                label_ids = proof["cells"][label_field]
                if all(by_id[oid]["field"] != label_field or (identities.get(oid) or {}).get("reviewed")
                       for oid in label_ids):
                    proof["cell_annotations"][label_field] = [a for a in annotations if a["observation_id"] in label_ids]
    data["subject_organization"] = {"original_rows": previous_count, "organized_rows": len(data["rows"]),
                                    "withheld_observations": withheld, "fixed_fields": sorted(fixed)}
    return data


def _schema_value(raw, observation):
    if observation.get("citation_status") != "located":
        return raw
    parts = observation.get("numeric_value") or {}
    unit = observation.get("numeric_unit") or observation.get("unit") or ""
    printed = str(raw).strip()
    if observation.get("numeric_shape") == "bound":
        operator = parts.get("bound_operator")
        signs = {"<=": "≤", ">=": "≥", "<": "<", ">": ">"}
        number = parts.get("lower_bound") if operator in {">", ">="} else parts.get("upper_bound")
        if (operator in signs and number is not None and
                printed in {str(number), f"{number}{unit}", f"{number} {unit}".strip()}):
            return " ".join(filter(None, (parts.get("qualifier"), signs[operator] + str(number), unit)))
    if observation.get("numeric_shape") == "range" and parts.get("scale"):
        # Keep the printed endpoints and multiplier when already present. In a
        # table the multiplier can live in the header and still govern both ends.
        expression = printed.strip("$").strip().removesuffix(unit).strip()
        if parts["scale"] in (_math_spelling(expression) or expression):
            return printed if not unit or printed.strip("$").strip().endswith(unit) else f"{printed} {unit}"
        if "min" in parts and "max" in parts:
            return f'({parts["min"]}～{parts["max"]}) {parts["scale"]} {unit}'.rstrip()
    return raw


def schema_rows(data):
    """Yield schema-only rows, keeping supported inequalities and shared powers of ten visible."""
    observations = {o["observation_id"]: o for o in data["observations"]}
    for row, proof in zip(data["rows"], data["lineage"]["rows"], strict=True):
        display = dict(row)
        for field, ids in proof["cells"].items():
            readings = [_schema_value(row[field], observations[oid]) for oid in ids
                        if observations[oid]["field"] == field]
            if readings and all(value == readings[0] for value in readings):
                display[field] = readings[0]
        yield display
