"""Revisit failed locations without rewriting the original observations or decisions."""

from .observation_changes import _literal, _question, _unique
from .observation_review import _surrounding, verify_proposals
from .observation_sources import reply_fields


def _member(name, ref, text):
    """Only allow a leading list dash for a whole, named list entry."""
    if _literal(name, ref, text):
        return True
    if not name or not name[0].isalpha() or "column" in ref:
        return False
    start, end = ref["start"], ref["end"]
    line = ref["quote"].strip()
    if (text[:start].split("\n")[-1].strip() or text[end:].split("\n")[0].strip()
            or not line.startswith("- ") or "\n" in line):
        return False
    entries = [part.strip() for part in line[1:].split(" -")]
    return len(entries) >= 3 and all(part and part[0].isalpha() for part in entries) and entries.count(name) == 1


def _failed(frozen, decisions, text):
    refs = frozen["evidence"]
    fields = reply_fields(frozen["task"])
    for item in decisions:
        if item["status"] not in ("ambiguous_or_missing_value", "missing_unit", "missing_member"):
            continue
        claim = item["proposal"]
        field = fields.get(claim["field"])
        if field is None:
            continue
        owner = item["member"]
        locations = {o["ref"] for o in claim["owners"] if o["name"] == owner}
        if len(locations) != 1 or not owner.strip():
            continue
        member = locations.pop()
        if not _member(owner, refs[member], text):
            continue
        yield item, field, member


def _layout(value):
    """Comparison only. No character in the output or quote comes from this key."""
    literal = value.replace("−", "-").replace("\\ ", "").replace("\\%", "%")
    if "$" in literal or "\\" in literal or "^" in literal:
        literal = literal.replace("\\mathrm", "").replace("\\circ", "°").replace("_{", "{")
        literal = literal.translate(str.maketrans("", "", "\u0024{}")).replace("^°", "°")
    return "".join(literal.split()).replace("^°", "°")


def _compatible(row, claim):
    """Require the same complete value and any stated unit, not just the same digits."""
    if not any(c in row["value"] + claim["value"] for c in ("$", "\\", "^")):
        # Only join separate value and unit. Spaces in plain names and
        # separate readings are meaningful, even if all characters match.
        base = row["value"].strip()
        value = claim["value"].strip()
        if value != base and not (row["unit"] and value.startswith(base)
                                  and _layout(value[len(base):]) == _layout(row["unit"])):
            return False
    unit = _layout(row["unit"])
    units = {unit}
    if unit and unit[0].isalpha():
        units.add(unit.replace("^-", "-"))
        if "-" in unit and "^" not in unit:
            units.add(unit.replace("-", "^-"))
    if claim["unit"] and _layout(claim["unit"]) not in units:
        return False
    original = _layout(row["value"])
    value = _layout(claim["value"])
    if not original or not value:
        return False
    if unit:
        base = original.removesuffix(unit) if original != unit else original
        return value == original or value == base or value in {base + u for u in units}
    return original == value


def _anchor(rows, field, claim, source, text):
    """A proposal can point to one existing observation. Never select by nearest number."""
    matches = []
    for row in rows:
        if row["field"] != field or row["basis"] != "direct" or row["issues"]:
            continue
        if not source["start"] <= row["start"] < row["end"] <= source["end"]:
            continue
        if text[row["start"]:row["end"]] != row["value"]:
            continue
        offsets = _literal(row["value"], source, text)
        if offsets and offsets != [row["start"] - source["start"]]:
            continue
        if not offsets and source["quote"].count(row["value"]) != 1:
            continue
        if (row["unit"] and not row["bindings"].get("unit")) or (claim["unit"] and not row["unit"]):
            continue
        if _compatible(row, claim):
            matches.append(row)
    return matches[0] if len(matches) == 1 else None


def _reuse(failed, rows, refs, text):
    for item, field, member in failed:
        claim = item["proposal"]
        source = refs[claim["source"]]
        base = _anchor(rows, field, claim, source, text)
        support = _unique([claim["source"], member, *claim["evidence"]])
        bindings = {"entity": [member], "context": list(claim["evidence"])}
        if base:
            if base["subject"] == item["member"]:
                continue
            start, value, unit = base["start"], base["value"], base["unit"]
            support = _unique(support + base["refs"])
            for role in ("value", "unit", "headers"):
                bindings[role] = list(base["bindings"].get(role, []))
        elif item["status"] == "missing_member":
            locations = _literal(claim["value"], source, text)
            units = [k for k in support if claim["unit"] and _literal(
                claim["unit"], refs[k], text, unit=True,
                separate_cell="column" in refs[k] and k != claim["source"])]
            if len(locations) != 1 or (claim["unit"] and not units):
                continue
            start = source["start"] + locations[0]
            value, unit = claim["value"], claim["unit"]
            bindings.update(value=[claim["source"]], unit=units)
        else:
            continue
        row = dict(id="reuse-" + item["id"], field=field, subject=item["member"], value=value, unit=unit,
                   start=start, end=start + len(value), conditions=claim["conditions"], bindings=bindings,
                   refs=support, origin=claim["source"], basis="expansion", scope="individual",
                   table=source.get("table", ""), issues=[], occasion="", target="")
        # The original entity and auxiliary context remain visible. Only the
        # new participant and the evidence for this claim are its proof.
        proof = _unique([claim["source"], member, *claim["evidence"], *bindings["value"],
                         *bindings["unit"], *bindings.get("headers", [])])
        row["required"] = [k for k in proof if not any(
            refs[j]["start"] <= refs[k]["start"] and refs[k]["end"] <= refs[j]["end"]
            and (refs[j]["start"] < refs[k]["start"] or refs[k]["end"] < refs[j]["end"])
            and refs[j].get("table") == refs[k].get("table")
            and refs[j].get("column") == refs[k].get("column")
            and refs[j].get("row") == refs[k].get("row") for j in proof)]
        yield row, dict(parent=item["id"], anchor=base["id"] if base else None,
                        proposed_value=claim["value"], proposed_unit=claim["unit"])


_CHECK = """
Recheck the original locations. proposed_value and proposed_unit, if present, must
describe the SAME complete value, sign, range, units and scale as the observation.
Formatting differences alone are acceptable. For separate points require direct
evidence for the specific point and participant together. A group statement about
preparation or a roster does not prove participation. Check for changes in event,
exceptions and different subgroups. An unverified table association or a sentence
fragment alone is insufficient. Decline any duplicate of an already reported result.
For each yes answer, explicitly return ALL ids from that question's required array
in evidence, including the source for the participant and any linking evidence.
If they do not support this claim do not answer yes."""


def _adjudicate(task, refs, full_refs, text, rows, withheld, proposals, ask, stage):
    items, questions, candidates = [], [], {}
    for row, details in proposals:
        required = row.pop("required", row["refs"])
        item = dict(id=row["id"], action="add", recovery=stage, **details)
        items.append(item)
        if (text[row["start"]:row["end"]] != row["value"] or not row["value"].strip()
                or not set(required) <= set(row["refs"]) <= refs.keys()):
            item["status"] = "unavailable_evidence"
            continue
        def same_position(other):
            return all(row[k] == other[k] for k in ("field", "subject", "start", "end"))
        if any(row["field"] == r["field"] and row["subject"] == r["subject"]
               and row["start"] < r["end"] and r["start"] < row["end"] for r in withheld):
            item["status"] = "conflicting_basis"
            continue
        conflicts = [r for r in candidates.values() if same_position(r) and r["unit"] != row["unit"]]
        if conflicts:
            item["status"] = "unit_disagreement"
            for earlier in items:
                if any(earlier["id"] == r["id"] for r in conflicts):
                    earlier["status"] = "unit_disagreement"
            candidates[row["id"]] = row
            continue
        prior = [r for r in rows if r["field"] == row["field"] and r["subject"] == row["subject"]]
        same = [r for r in prior if same_position(r)]
        if same:
            item["status"] = "overlapping_basis" if all(r["unit"] == row["unit"] for r in same) else "unit_disagreement"
            continue
        if any(same_position(r) and r["unit"] == row["unit"] and r["conditions"] == row["conditions"]
               for r in candidates.values()):
            item["status"] = "duplicate"
            continue
        alternatives = [r for r in prior if stage == "context" or r["value"] == row["value"]
                        or (r["start"] < row["end"] and row["start"] < r["end"])]
        context = row["refs"] + [k for r in alternatives for k in r["refs"]]
        q = _question(item, "add", row, required, context, alternatives=alternatives)
        if "proposed_value" in details:
            q.update(proposed_value=item["proposed_value"], proposed_unit=item["proposed_unit"])
        if "excerpt" in details:
            q.update(exact_location=item["excerpt"], proposed_sequence=item["series"])
        questions.append(q)
        candidates[row["id"]] = row
        item["candidate"] = row
    blocked = {item["id"] for item in items if item.get("status") == "unit_disagreement"}
    questions = [q for q in questions if q["id"] not in blocked]
    _surrounding(refs, full_refs, questions)

    def check(key, data, schema, prompt):
        return ask(f"recover-{stage}-{key}", data, schema, prompt + _CHECK)

    answers = verify_proposals(task, refs, questions, check, batch_size=25)
    accepted = []
    for item in items:
        answer = answers.get(item["id"])
        if not answer:
            continue
        item["review"] = answer.model_dump()
        if answer.decision != "yes":
            item["status"] = "rejected" if answer.decision == "no" else "unresolved"
            continue
        candidate = candidates[item["id"]]
        item["status"] = "supported"
        accepted.append({**candidate, "refs": _unique(candidate["refs"] + answer.evidence)})
    return rows + _distinct(accepted, items, rows), items


def _distinct(accepted, items, rows):
    """Different qualifiers at one location cannot be resolved by response order."""
    by_id = {item["id"]: item for item in items}
    anchors = {row["id"]: row for row in rows}
    groups = {}
    for row in accepted:
        if any(r["subject"] == row["subject"] and r["field"] == row["field"]
               and r["start"] < row["end"] and row["start"] < r["end"]
               and _measurement(r) == _measurement(row) for r in rows):
            by_id[row["id"]]["status"] = "overlapping_basis"
            continue
        position = tuple(row[k] for k in ("field", "subject", "start", "end"))
        groups.setdefault(position, []).append(row)
    distinct = []
    for group in groups.values():
        if len(group) == 1:
            distinct.extend(group)
            continue
        # Retain the reviewed original reading if all proposals reuse it.
        # Different interpretations stay pending until the event is known.
        keys = {by_id[row["id"]].get("anchor") for row in group}
        base = anchors.get(next(iter(keys))) if len(keys) == 1 else None
        exact = [r for r in group if base and r["conditions"] == base["conditions"]]
        for row in group:
            if len(exact) == 1 and row is exact[0]:
                distinct.append(row)
            else:
                by_id[row["id"]]["status"] = "overlapping_basis"
    return distinct


def _measurement(row):
    value = _layout(row["value"])
    unit = _layout(row["unit"])
    return value if value.endswith(unit) else value + unit


def _rejected(frozen, decisions, text):
    """A second spelling must not undo a previous negative verdict."""
    fields = reply_fields(frozen["task"])
    for item in decisions:
        if item.get("action") != "add" or item.get("status") != "rejected":
            continue
        if "candidate" in item:
            yield item["candidate"]
            continue
        claim = item["proposal"]
        source = frozen["evidence"][claim["source"]]
        for offset in _literal(claim["value"], source, text):
            start = source["start"] + offset
            yield dict(field=fields[claim["field"]], subject=item["member"],
                       start=start, end=start + len(claim["value"]))


def recover(frozen, original, rows, decisions, text, full_refs, ask, mode):
    """Only supplement the research arm. Never retry a semantic rejection."""
    refs = frozen["evidence"]
    kept = {row["id"] for row in rows}
    withheld = [row for row in original if row["id"] not in kept]
    withheld.extend(_rejected(frozen, decisions, text))
    failed = list(_failed(frozen, decisions, text))
    proposals = _reuse(failed, rows, refs, text)
    rows, attempts = _adjudicate(frozen["task"], refs, full_refs, text, rows, withheld, proposals, ask, "reuse")
    if mode in ("context", "coverage", "grounded", "reconciled"):
        from .recovery_context import context_candidates
        from .recovery_locations import locate
        context, pending = context_candidates(frozen, rows, text)
        tried = {item["parent"] for item in attempts}
        remaining = [entry for entry in failed if entry[0]["id"] not in tried]
        located, missing = locate(frozen, remaining, text, ask)
        proposals = [(row, {}) for row in context] + located
        withheld.extend(_rejected(frozen, attempts, text))
        rows, checked = _adjudicate(frozen["task"], refs, full_refs, text, rows, withheld, proposals, ask, "context")
        attempts.extend(pending + missing + checked)
    return rows, attempts
