"""Project only independently checked changes. Unresolved source evidence stays in the ledger."""
from collections import defaultdict
import unicodedata

from .observation_sources import reply_fields
from .review_requests import header_aliases


def _complete(text, start, value, *, unit=False, separate_cell=False):
    """Use original neighbors even if an excerpt starts in the middle of a token."""
    left, right = text[:start], text[start + len(value):]
    before, after = left[-1:], right[:1]
    for edge, adjacent in ((value[0], before), (value[-1], after)):
        if edge.isalnum() and adjacent and (adjacent == "_" or unicodedata.category(adjacent) == "Pd"):
            return False
        if (edge.isascii() and adjacent.isascii() and edge.isalnum() and adjacent.isalnum()
                and not (unit and adjacent == before and before.isdecimal())):
            return False
    if value[0].isdecimal() and left.rstrip().endswith(("−", "-", "+", "±", "–", "—", "~", "×")):
        return False
    if value[-1].isdecimal() and right.lstrip().startswith(("±", "–", "—", "~", "×", "^", "-", "\\times")):
        return False
    if unit:
        if (right.startswith(("/", "·", "^", "⁻", "⁺")) or (after and after.isnumeric())
                or left.endswith(("·", "^")) or (left.endswith("/") and not separate_cell)):
            return False
        tail = right.split(maxsplit=1)
        if tail and tail[0][0].isalpha() and any(c in tail[0] for c in ("⁻", "⁺", "^")):
            return False
    if len(left) >= 2 and left[-2].isdecimal() and before == "." and value[0].isdecimal():
        return False
    return not (len(right) >= 2 and right[1].isdecimal() and after == "." and value[-1].isdecimal())


def _literal(value, ref, text, *, unit=False, separate_cell=False):
    """Find a complete literal, not a substring of a longer label or decimal."""
    if not value.strip():
        return []
    quote = ref["quote"]
    result = []
    start = quote.find(value)
    while start >= 0:
        if _complete(text, ref["start"] + start, value, unit=unit, separate_cell=separate_cell):
            result.append(start)
        start = quote.find(value, start + 1)
    return result


def _unique(items):
    return list(dict.fromkeys(items))


def _new_row(item, claim, owner, fields, refs, basis, text):
    field = fields.get(claim.field)
    support = _unique([claim.source, *claim.evidence] + ([owner.ref] if owner else []))
    if not field or not set(support) <= refs.keys():
        item["status"] = "unknown_field_or_evidence"
        return None
    source = refs[claim.source]
    locations = _literal(claim.value, source, text)
    if len(locations) != 1:
        item["status"] = "ambiguous_or_missing_value"
        return None
    if owner and not _literal(owner.name, refs[owner.ref], text):
        item["status"] = "missing_member"
        return None
    units = [k for k in support if claim.unit and _literal(
        claim.unit, refs[k], text, unit=True, separate_cell="column" in refs[k] and k != claim.source)]
    if claim.unit and not units:
        item["status"] = "missing_unit"
        return None
    start = source["start"] + locations[0]
    return dict(id=item["id"], field=field, subject=owner.name if owner else "",
                value=claim.value, unit=claim.unit, conditions=claim.conditions,
                start=start, end=start + len(claim.value), refs=support,
                bindings={"value": [claim.source], "entity": [owner.ref] if owner else [],
                          "unit": units, "context": claim.evidence},
                origin=claim.source, basis=basis, scope="individual" if owner else "unspecified",
                table=source.get("table", ""), issues=[], occasion="", target="")


def _projection(row):
    return {key: row[key] for key in ("field", "subject", "value", "unit", "conditions", "refs")}


def _question(item, action, row, required, context, *, alternatives=()):
    return {"id": item["id"], "action": action, "observation": _projection(row),
            "required": _unique(required), "context": _unique(context),
            "already_reported": [_projection(other) for other in alternatives]}


def _decisions(rows, refs, disputes):
    indexed = {r["id"]: r for r in rows}
    aliases = header_aliases(refs)
    seen = set()
    for number, dispute in enumerate(disputes, 1):
        for pos, key in enumerate(dispute.facts, 1):
            if key in seen:
                continue
            row = indexed.get(key)
            item = dict(id=f"remove-{key}", action="remove", fact=key, reason=dispute.reason,
                        proposed_evidence=dispute.evidence)
            if not row or not dispute.evidence or not set(dispute.evidence) <= refs.keys():
                yield {**item, "id": f"invalid-{number}-{pos}", "status": "unavailable_evidence"}, None
                continue
            bound = {aliases.get(k, k) for k in row["refs"]}
            if not any(aliases.get(k, k) in bound for k in dispute.evidence):
                yield {**item, "id": f"invalid-{number}-{pos}", "status": "not_local"}, None
                continue
            seen.add(key)
            bindings = row["bindings"]
            required = bindings["value"] + bindings.get("headers", []) + bindings.get("entity", [])
            yield item, _question(item, "remove", row, required, row["refs"] + dispute.evidence)

    origins = {r["origin"]: r for r in rows if "basis_ids" not in r}
    for row in rows:
        partner = row.get("paired_reading")
        if not (partner or row["bindings"].get("intervening_context") or row.get("prose_recovery")):
            continue
        item = dict(id="retain-" + row["id"], action="retain", fact=row["id"])
        if partner and partner not in origins:
            yield {**item, "status": "missing_reading"}, None
            continue
        required = _required_reading(row)
        context = list(row["refs"])
        if partner:
            context.extend(origins[partner]["refs"])
            required.extend(_required_reading(origins[partner]))
        yield item, _question(item, "retain", row, required, context)


def _required_reading(row):
    roles = ["value", "entity", "unit"]
    if "intervening_context" in row["bindings"]:
        roles.extend(["conditions", "intervening_context"])
    return [k for role in roles for k in row["bindings"].get(role, [])]


def plan_changes(task, refs, rows, changes, supplement, full_refs, text):
    """Each owner needs its own evidence. Earlier model interpretations are never proof."""
    mapping = reply_fields(task)
    items, questions, candidates = [], [], {}
    for item, question in _decisions(rows, refs, changes.disputes):
        items.append(item)
        if question:
            questions.append(question)
    existing = defaultdict(list)
    for row in rows:
        existing[row["field"], row["subject"], row["value"], row["unit"]].append(row)
    seen = set()
    for basis, reply, available in (("expansion", changes, refs), ("reread", supplement, full_refs)):
        if not reply:
            continue
        for i, claim in enumerate(reply.claims, 1):
            for j, owner in enumerate(claim.owners or [None], 1):
                key = f"{basis}-{i}-{j}"
                item = {"id": key, "action": "add", "basis": basis, "proposal": claim.model_dump(),
                        "member": owner.name if owner else ""}
                items.append(item)
                row = _new_row(item, claim, owner, mapping, available, basis, text)
                if not row:
                    continue
                signature = (row["field"], row["subject"], row["value"], row["unit"])
                others = existing[signature]
                if any(r["start"] == row["start"] and r["end"] == row["end"]
                       and r["conditions"] == row["conditions"] for r in others):
                    item["status"] = "covered"
                    continue
                identity = (signature, row["start"], row["end"], row["conditions"])
                if identity in seen:
                    item["status"] = "duplicate"
                    continue
                seen.add(identity)
                required = row["refs"]
                context = row["refs"] + [k for other in others for k in other["refs"]]
                questions.append(_question(item, "add", row, required, context, alternatives=others))
                candidates[key] = row
    return items, questions, candidates


def _same_table_observation(row, previous, origins, refs):
    """One observation may be phrased twice. A shared heading alone proves no duplication."""
    if (not row["table"] or not row["subject"] or previous["basis"] != "direct"
            or previous["table"] != row["table"] or previous["unit"] != row["unit"]
            or previous["value"] != row["value"]):
        return False
    cell_ids = {refs[k]["ref"] for k in row["refs"] if "column" in refs[k]}
    owners = previous["bindings"].get("entity", [])
    if len(owners) != 1 or refs[owners[0]].get("ref") not in cell_ids:
        return False
    measurement = origins.get(previous["paired_reading"]) if "paired_reading" in previous else previous
    if not measurement:
        return False
    values = measurement["bindings"]["value"]
    if len(values) != 1:
        return False
    cell = refs[values[0]]
    return (cell.get("whole_cell") and cell.get("ref") in cell_ids and cell["rowspan"] == cell["colspan"] == 1
            and cell["quote"].strip() == measurement["value"] and cell.get("ref") != refs[owners[0]].get("ref"))


def project(rows, items, candidates, answers, refs):
    """Hold dependent labels and structure in lockstep with their supporting measurements."""
    held = set()
    additions = []
    for item in items:
        answer = answers.get(item["id"])
        if answer:
            item["review"] = answer.model_dump()
        if item["action"] == "retain":
            if not answer or answer.decision != "yes":
                held.add(item["fact"])
                item.setdefault("status", "unresolved" if not answer or answer.decision == "uncertain" else "rejected")
            else:
                item["status"] = "confirmed"
        elif answer is None:
            continue
        elif item["action"] == "remove":
            if answer.decision in ("misassigned", "outside_task"):
                held.add(item["fact"])
                item["status"] = "field_conflict"
            else:
                item["status"] = "confirmed" if answer.decision == "fits" else "unresolved"
        elif answer.decision != "yes":
            item["status"] = "unresolved" if answer.decision == "uncertain" else "rejected"
        else:
            row = candidates[item["id"]]
            item["status"] = "supported"
            additions.append({**row, "refs": _unique(row["refs"] + answer.evidence)})

    for row in rows:
        if "basis_ids" in row and len(set(row["basis_ids"]) - held) < 2:
            held.add(row["id"])
    blocked = {r["origin"] for r in rows if r["id"] in held and "basis_ids" not in r}
    for row in rows:
        if row.get("paired_reading") in blocked:
            held.add(row["id"])
            items.append(dict(id="dependency-" + row["id"], fact=row["id"], status="withheld_reading"))
    kept = [r for r in rows if r["id"] not in held]
    origins = {r["origin"]: r for r in kept if r["basis"] == "direct"}
    decisions = {item["id"]: item for item in items}
    for row in additions:
        same = [r for r in rows if all(r[k] == row[k] for k in ("start", "end", "subject", "field"))]
        if any(r["id"] in held for r in same):
            decisions[row["id"]]["status"] = "conflicting_basis"
        elif any(r["value"] == row["value"] and r["unit"] != row["unit"] for r in same):
            decisions[row["id"]]["status"] = "unit_disagreement"
        elif len(same) == 1 and _same_table_observation(row, same[0], origins, refs):
            decisions[row["id"]].update(status="corroboration", corroborates=same[0]["id"],
                                        additional_evidence=row["refs"])
        elif any(r["conditions"] == row["conditions"] and r["value"] == row["value"] for r in same):
            decisions[row["id"]]["status"] = "covered"
        else:
            kept.append(row)
    return kept
