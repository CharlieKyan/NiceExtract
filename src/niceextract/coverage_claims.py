"""Turn proposed relationships into reviewable observations with immutable source spans."""

from .coverage_spans import positions
from .normalization import latex_spans
from .observation_changes import _unique
from .recovery_context import _unit_supported
from .structure import build_structure
from .table_panels import PanelLayout


_INDIVIDUAL = {"individual", "shared", "subset", "exception", "respective"}


def panels(text):
    return {table.table_id: PanelLayout.from_table(text, table)
            for table in build_structure(text).tables if table.cells}


def _aligned(first, second):
    for axis, width in (("row", "rowspan"), ("column", "colspan")):
        if first[axis] < second[axis] + second[width] and second[axis] < first[axis] + first[width]:
            return True
    return False


def table_safe(bindings, refs, layouts):
    """Check both table directions, including merged cells. The reviewer must still prove the role."""
    proof = [refs[k] for keys in bindings.values() for k in keys]
    if len({r["table"] for r in proof if r.get("table")}) > 1:
        return False
    cells = [r for r in proof if "column" in r]
    if not cells:
        return True
    layout = layouts.get(cells[0]["table"])
    if not layout or any(c["table"] != cells[0]["table"] or c["ref"] not in layout.cells for c in cells):
        return False
    if any(not layout.same_panel(c, cells[0]) for c in cells):
        return False
    value = refs[bindings["value"][0]]
    if "column" in value:
        for key in bindings["entity"] + bindings["unit"]:
            if "column" in refs[key] and not _aligned(value, refs[key]):
                return False
    return True


def _formula_anchor(claim, parent, field, ref, text):
    """Only reuse the parent's own complete, unit-bearing formula, never a nearby value."""
    if (not parent or field != parent["field"] or parent["value"] != claim.value.text
            or parent.get("issues") or parent["table"]
            or not ref["start"] <= parent["start"] < parent["end"] <= ref["end"]
            or text[parent["start"]:parent["end"]] != parent["value"]):
        return
    if claim.value.within:
        windows = positions(text, ref, claim.value.within, "", role="context")
        if len(windows) != 1 or not (windows[0] <= parent["start"] and
                                      parent["end"] <= windows[0] + len(claim.value.within)):
            return
    for left, right in latex_spans(ref["quote"]):
        start, end = ref["start"] + left, ref["start"] + right
        if not start <= parent["start"] < parent["end"] <= end:
            continue
        raw = text[start:end]
        if raw == parent["value"] and not claim.unit:
            return start, end
        if (claim.unit and parent["unit"] and claim.unit_ref == claim.value.ref
                and (claim.unit == parent["unit"] or text[parent["end"]:end - 1] == claim.unit)
                and parent["bindings"].get("unit") and not any(c.isspace() for c in parent["unit"])
                and _unit_supported(parent["value"], parent["start"], parent["unit"], ref, text)):
            return start, end


def _split_label(ref, literal):
    """Keep exact pieces when a label crosses the end of inline math into prose."""
    quote = ref["quote"]
    options = []
    for left, right in latex_spans(quote):
        if quote[right - 1] != "$":
            continue
        tail = quote[right:]
        boundary = right + len(tail) - len(tail.lstrip(" \t"))
        end = right - 1
        while end > left and quote[end - 1] == "}":
            end -= 1
        for n in range(1, len(literal)):
            if not quote.startswith(literal[n:], boundary):
                continue
            head = literal[:n]
            matches = []
            for pos in range(len(head)):
                a, b = head[:pos], head[pos:]
                cut = end - len(b)
                if cut < left or quote[cut:end] != b:
                    continue
                if not a:
                    matches.append([(cut, end)])
                elif quote[left:cut].endswith(a + "}"):
                    matches.append([(cut - len(a) - 1, cut - 1), (cut, end)])
            for match in matches:
                options.append(match + [(boundary, boundary + len(literal) - n)])
    if len(options) == 1:
        return [(ref["start"] + a, ref["start"] + b) for a, b in options[0]]
    return []


def _locate(claim, parts, refs, text, anchor, *, separate_unit=False):
    slices = [("value", claim.value.ref, claim.value.text, claim.value.within)]
    if claim.unit and (not anchor or separate_unit):
        slices.append(("unit", claim.unit_ref, claim.unit, ""))
    if claim.event:
        slices.append(("context", claim.event_ref, claim.event, ""))
    slices.extend(("part" if len(parts) > 1 else "name", p.ref, p.text, p.within) for p in parts)
    spans = []
    name_groups = []
    for role, key, literal, within in slices:
        if role == "value" and anchor:
            left, right = anchor
            if left not in positions(text, refs[key], text[left:right], "", role="value"):
                return "unlocated_value", spans
            spans.append(dict(role=role, ref=key, start=left, end=right))
            continue
        offsets = positions(text, refs[key], literal, within, role=role)
        if not offsets and role == "part" and not within:
            pieces = _split_label(refs[key], literal)
            if pieces:
                for a, b in pieces:
                    if any(max(old) < b and a < min(old) + size for old, size in name_groups):
                        return "overlapping_name_parts", spans
                    name_groups.append(([a], b - a))
                    spans.append(dict(role=role, ref=key, start=a, end=b))
                continue
        if not offsets or (len(offsets) > 1 and role not in ("name", "part")):
            return "unlocated_" + role, spans
        if role == "part":
            for earlier, width in name_groups:
                if max(offsets) < min(earlier) + width and max(earlier) < min(offsets) + len(literal):
                    return "overlapping_name_parts", spans
            name_groups.append((offsets, len(literal)))
        spans.extend(dict(role=role, ref=key, start=p, end=p + len(literal)) for p in offsets)
    return "", spans


def assemble(item, claim, member, fields, parents, refs, layouts, text, parent=None, *, locate=_locate):
    """One member at a time; an invalid relationship cannot affect its siblings."""
    field = fields.get(claim.field)
    if not field or claim.parent not in parents:
        item["status"] = "unknown_field_or_parent"
        return
    if claim.relation == "unknown" or (len(claim.members) > 1 and claim.relation not in ("shared", "subset")):
        item["status"] = "unresolved_scope"
        return
    if ((not member and claim.relation in _INDIVIDUAL)
            or (member and (not member.parts or not member.proof))):
        item["status"] = "missing_participation"
        return
    parts = member.parts if member else []
    if bool(claim.unit_ref) != bool(claim.unit) or bool(claim.event_ref) != bool(claim.event):
        item["status"] = "unpaired_reference"
        return
    bindings = dict(value=[claim.value.ref], unit=[claim.unit_ref] if claim.unit else [],
                    entity=_unique([p.ref for p in parts]), participation=member.proof if member else [],
                    context=_unique(claim.support + ([claim.event_ref] if claim.event else [])))
    required = _unique([key for keys in bindings.values() for key in keys])
    if not set(required) <= refs.keys() or not set(required).intersection(parents[claim.parent].sources):
        item["status"] = "unavailable_evidence"
        return
    if not table_safe(bindings, refs, layouts):
        item["status"] = "table_scope"
        return
    anchor = _formula_anchor(claim, parent, field, refs[claim.value.ref], text)
    if (not anchor and parent and field == parent["field"] and claim.value.text == parent["value"]
            and claim.unit and parent["unit"] and parent["unit"] != claim.unit
            and refs[claim.value.ref]["start"] <= parent["start"] < refs[claim.value.ref]["end"]):
        item["status"] = "unit_disagreement"
        return
    issue, spans = locate(claim, parts, refs, text, anchor)
    item["spans"] = spans
    if issue:
        item["status"] = issue
        return
    subject = "".join(p.text for p in parts)
    if subject.strip() != subject:
        item["status"] = "unlocated_name"
        return
    scope = "individual" if claim.relation in _INDIVIDUAL else claim.relation
    if anchor:
        item["anchor"] = claim.parent
        item["proposed"]["anchored_expression"] = dict(start=anchor[0], end=anchor[1],
                                                       offset=anchor[0] - refs[claim.value.ref]["start"])
    row = dict(id=item["id"], field=field, subject=subject, value=text[spans[0]["start"]:spans[0]["end"]],
               unit="" if anchor else claim.unit, conditions=claim.conditions,
               start=spans[0]["start"], end=spans[0]["end"], refs=required, bindings=bindings,
               origin=claim.value.ref, basis="expansion", scope=scope, table=refs[claim.value.ref].get("table", ""),
               issues=[], occasion=claim.event, target="")
    if claim.event:
        row["event_ref"] = claim.event_ref
    item["candidate"] = row
    return row
