"""Recover source locations for a proposal, without deciding its scientific meaning."""

from unicodedata import category, name

from .coverage_claims import _locate, assemble
from .coverage_spans import _MODIFIERS, _OPERATORS, positions
from .normalization import latex_spans


def _connector(char):
    """A printed connector, dash or forward slash between words, never omitted."""
    symbol = name(char, "")
    return (category(char) in ("Pc", "Pd")
            or (category(char) in ("Po", "Sm") and "REVERSE" not in symbol
                and symbol.endswith(("SOLIDUS", "SLASH"))))


def _joined(text, ref, part, role):
    """A complete inline label followed by prose. Keep layout in the source interval."""
    quote = ref["quote"]
    matches = []
    for left, right in latex_spans(quote):
        raw = quote[left:right]
        if not raw.startswith("$") or raw.startswith("$$") or not raw.endswith("$"):
            continue
        body = raw[1:-1]
        offset = ref["start"] + left + 1
        if body.startswith((r"\mathrm{", r"\text{")):
            head, close, suffix = body.partition("{")[2].partition("}")
            if not close:
                continue
            offset += body.index("{") + 1
        else:
            head, suffix = body, ""
            if body and _connector(body[-1]):
                head, suffix = body[:-1], body[-1]
        if not head.isalpha() or not part.text.startswith(head):
            continue
        rest = part.text[len(head):]
        if len(rest) < 2 or not _connector(rest[0]) or not rest[1].isalpha():
            continue
        if suffix and suffix != rest[0]:
            continue
        tail = rest[len(suffix):]
        rest = quote[right:]
        cut = right + len(rest) - len(rest.lstrip(" \t"))
        if not quote.startswith(tail, cut):
            continue
        start, end = ref["start"] + left, ref["start"] + cut + len(tail)
        before = text[:start]
        if before.rstrip(" \t").endswith(_OPERATORS + _MODIFIERS):
            continue
        adjacent = before[-1:]
        if adjacent.isnumeric() or adjacent.lower() != adjacent.upper():
            continue
        if start not in positions(text, ref, text[start:end], part.within, role=role):
            continue
        pieces = [(offset, offset + len(head))]
        if suffix:
            pieces.append((ref["start"] + right - 2, ref["start"] + right - 1))
        pieces.append((ref["start"] + cut, end))
        matches.append((text[start:end], pieces))
    if len(matches) == 1:
        return matches[0]


def _unit_offsets(claim, ref, text, value):
    """Disambiguate an exact unit only inside the same cited value context."""
    offsets = positions(text, ref, claim.unit, "", role="unit")
    a, b = value["start"], value["end"]
    if any(p < b and a < p + len(claim.unit) for p in offsets):
        return []
    if len(offsets) <= 1 or claim.unit_ref != claim.value.ref:
        return offsets
    windows = [(ref["start"] + i, ref["start"] + j) for i, j in latex_spans(ref["quote"])]
    if any((left < a < right) != (left < b < right) for left, right in windows):
        return []
    if claim.value.within:
        return positions(text, ref, claim.unit, claim.value.within, role="unit")
    attached = [p for p in offsets if p >= b and not text[b:p].strip(" \t")]
    if attached:
        return attached
    # An enclosing expression/list may supply a shared unit. Never select a
    # nearest occurrence, or use a partial unit to distinguish two expressions.
    for opening, closing in (("(", ")"), ("（", "）"), ("[", "]")):
        left = text.rfind(opening, ref["start"], a)
        right = text.find(closing, b, ref["end"])
        if left >= 0 and right >= 0 and closing not in text[left:a] and opening not in text[b:right]:
            windows.append((left, right + 1))
    choices = []
    for left, right in windows:
        if left <= a < b <= right:
            inside = [p for p in offsets if left <= p and p + len(claim.unit) <= right]
            if len(inside) == 1:
                choices.extend(inside)
    return sorted(set(choices))


def _member_source(member, claim, refs, text):
    """Correct a misplaced whole name only within its explicitly supplied evidence."""
    if not member or len(member.parts) != 1:
        return member, claim
    part = member.parts[0]
    if part.within or part.text in refs[part.ref]["quote"]:
        return member, claim
    for keys in (member.proof, claim.support):
        matches = [k for k in set(keys) if positions(text, refs[k], part.text, "", role="name")]
        if len(matches) == 1:
            name = part.model_copy(update={"ref": matches[0]})
            support = list(dict.fromkeys([*claim.support, part.ref]))
            return member.model_copy(update={"parts": [name]}), claim.model_copy(update={"support": support})
        if matches:
            break
    return member, claim


def _distinct(groups):
    """Keep alternatives, but require distinct evidence for every fragment."""
    repeated = {}
    for index, options in enumerate(groups):
        repeated.setdefault(tuple(map(tuple, options)), []).append(index)
    reserved = []
    # Reserve constrained locations first. A repeated fragment needs as many
    # disjoint occurrences as copies. Keep all alternatives without favoring one.
    for options, indices in sorted(repeated.items(), key=lambda pair: len(pair[0]) - len(pair[1])):
        available = []
        for option in options:
            if not any(a < end and start < b for a, b in option for start, end in reserved):
                available.append(option)
        if len(available) < len(indices):
            return False
        if len(indices) > 1 and any(a[-1][1] > b[0][0] for a, b in zip(available, available[1:])):
            return False
        for shift, index in enumerate(indices):
            groups[index] = available[shift:] + available[:shift]
        reserved.extend(span for option in available for span in option)
    return True


def _locations(claim, parts, refs, text, anchor):
    # Reuse the original value, formula and surrounding-token checks.
    point = claim.model_copy(update={"unit": "", "event": ""})
    issue, spans = _locate(point, [], refs, text, anchor)
    if issue:
        return issue, spans
    if claim.unit and not anchor:
        offsets = _unit_offsets(claim, refs[claim.unit_ref], text, spans[0])
        if len(offsets) != 1:
            return "unlocated_unit", spans
        spans.append(dict(role="unit", ref=claim.unit_ref, start=offsets[0], end=offsets[0] + len(claim.unit)))
    if claim.event:
        offsets = positions(text, refs[claim.event_ref], claim.event, "", role="context")
        if len(offsets) != 1:
            return "unlocated_context", spans
        spans.append(dict(role="context", ref=claim.event_ref, start=offsets[0], end=offsets[0] + len(claim.event)))
    role = "part" if len(parts) > 1 else "name"
    groups = []
    for part in parts:
        ref = refs[part.ref]
        offsets = positions(text, ref, part.text, part.within, role=role)
        options = [[(p, p + len(part.text))] for p in offsets]
        if not options and part.text not in ref["quote"]:
            joined = _joined(text, ref, part, role)
            if joined:
                options = [joined[1]]
        if not options:
            return "unlocated_" + role, spans
        groups.append(options)
    if not _distinct(groups):
        return "overlapping_name_parts", spans
    for i, options in enumerate(groups):
        for j, pieces in enumerate(options):
            for n, (a, b) in enumerate(pieces):
                spans.append(dict(role=role, ref=parts[i].ref, start=a, end=b, part=i, option=j, piece=n))
    return "", spans


def repair(item, claim, member, fields, parents, refs, layouts, text, parent=None):
    """Retain the original attempt and reapply all assembly gates before review."""
    status = item.get("status", "")
    if status:
        if status not in ("unlocated_unit", "unlocated_name", "unlocated_value", "unlocated_part"):
            return
    elif not (item.get("candidate") and (claim.unit or (member and len(member.parts) > 1))):
        return
    if status == "unlocated_value":
        value = claim.value
        ref = refs[value.ref]
        if value.text in ref["quote"]:
            return
        joined = _joined(text, ref, value, "value")
        if not joined:
            return
        claim = claim.model_copy(update={"value": value.model_copy(update={"text": joined[0]})})
    member, claim = _member_source(member, claim, refs, text)
    revised = dict(id=item["id"], proposed=claim.model_dump(exclude={"members"}),
                   member=member.model_dump() if member else None)
    row = assemble(revised, claim, member, fields, parents, refs, layouts, text, parent, locate=_locations)
    if not row and status:
        return
    item["integrity"] = {key: item.pop(key) for key in ("status", "spans", "member", "proposed")
                         if key in item}
    item.pop("candidate", None)
    item.update(revised)
    return row
