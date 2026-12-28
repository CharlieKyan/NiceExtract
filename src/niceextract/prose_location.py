"""Second look at pinned prose locations, after checking the original first-read audit.

Only the research projection changes. Search views never replace the original
citation and a hint about a split sentence or quantity cannot clear review.
"""

from collections import defaultdict
import unicodedata

from .chunking import _TRAILING
from .evidence import is_missing
from .normalization import latex_spans
from .value_location import _math_spelling, value_occurrences


def _whole_word(text, start, end):
    for char in (text[start - 1] if start else "", text[end:end + 1]):
        if char and (("x" + char).isidentifier() or unicodedata.category(char) == "Pd"):
            return False
    return True


def _initial_case(text, quote, body, fields):
    """The changed letter must be outside every claimed literal."""
    first, gap, rest = quote.partition(" ")
    if not gap or not first.istitle() or not first.isalpha() or not first[1:].islower():
        return None
    if not all(str(field.value) in rest for field in fields.values() if not is_missing(field.value)):
        return None
    original = first[0].lower() + quote[1:]
    start = text.find(original, body["start"], body["end"])
    if (start < 0 or text.find(original) != start or text.find(original, start + 1) >= 0
            or not _whole_word(text, start, start + len(first))):
        return None
    return start, start + len(original)


def _resolve_quotes(text, fields, body):
    """Narrow an exact repeated excerpt only with longer quotes in this record."""
    anchors = [f.evidence for f in fields.values()
               if not is_missing(f.value) and f.evidence.status == "matched"]
    selected = {}
    for role, field in fields.items():
        e = field.evidence
        if is_missing(field.value) or e.status == "matched":
            continue
        if e.status == "ambiguous" and role in {"value", "unit"}:
            options = {(m.start, m.end) for m in e.matches for a in anchors
                       if a.start <= m.start < m.end <= a.end}
            if len(options) != 1:
                return None
            selected[role], = options
        elif e.status == "unmatched":
            selected[role] = _initial_case(text, e.quote, body, fields)
        else:
            return None
        if not selected[role] or not body["start"] <= selected[role][0] < selected[role][1] <= body["end"]:
            return None
    return selected


def _unit_confirmed(text, value, unit, reading, quote_span, unit_span):
    """Do not clear a partial unit, sign, comparison, range or scaling expression."""
    left, right = reading
    if not unit or unit_span != quote_span or text[left:right] != value:
        return False
    lead = text[:left].rstrip()[-1:]
    if lead and not lead.isalpha() and unicodedata.category(lead) not in {"Ps", "Pi"}:
        return False
    if unit.startswith("$") and unit.endswith("$") and len(unit) > 2:
        if not value.startswith("$") or not value.endswith(unit[1:]) or len(value) <= len(unit):
            return False
        if not (value[-len(unit)].isspace() or value[-len(unit)].isdecimal()):
            return False
    else:
        suffix = text[right:quote_span[1]]
        if not suffix.lstrip().startswith(unit):
            return False
        right += len(suffix) - len(suffix.lstrip()) + len(unit)
    tail = text[right:].lstrip()
    return not tail or tail[0] in _TRAILING


def _math_hints(text, start, end, value, unit):
    """Compare a complete formula, never a component or one endpoint."""
    expected = _math_spelling(value + unit) if unit and value[0].isdecimal() else None
    for left, right in latex_spans(text[start:end]):
        left, right = start + left, start + right
        raw = text[left:right]
        if not (raw.startswith("$") and raw.endswith("$")):
            continue
        inside = raw[1:-1].strip()
        if expected:
            if inside.startswith(r"\left(") and inside.endswith(r"\right)"):
                inside = inside[len(r"\left("):-len(r"\right)")].strip()
            # A possible typeset number is only a hint. Never assign a value
            # to spaced digits, even if it would agree with the model's guess.
            cursor = 0
            for digit in value:
                while cursor < len(inside) and inside[cursor] in " \t":
                    cursor += 1
                if cursor == len(inside) or inside[cursor] != digit:
                    break
                cursor += 1
            else:
                if _math_spelling(value + inside[cursor:]) == expected:
                    yield "formula_review", (left, right)
        elif not unit and inside.isalpha() and value.startswith(inside):
            # A typeset prefix and a connected word, e.g. "$p$ -channel".
            suffix = value[len(inside):]
            if not suffix or unicodedata.category(suffix[0]) != "Pd" or not suffix[1:].isalpha():
                continue
            while right < end and text[right] in " \t":
                right += 1
            if text.startswith(suffix, right, end) and _whole_word(text, left, right + len(suffix)):
                yield "inline_prefix", (left, right + len(suffix))


def _position(text, value, unit, start, end):
    hits = value_occurrences(text, value, start, end)
    if hits and value.isalnum() and not value.isnumeric():
        method = "whole_word" if len(hits) > 1 else "narrowed_quote"
        hits = [hit for hit in hits if _whole_word(text, hit["start"], hit["end"])]
    else:
        method = "narrowed_quote"
    if hits:
        if len(hits) == 1:
            return method, (hits[0]["start"], hits[0]["end"])
        return None
    options = list(_math_hints(text, start, end, value, unit))
    if len(options) == 1:
        return options[0]


def _location(text, candidate, fact, body, cite):
    fields = candidate.fields
    selected = _resolve_quotes(text, fields, body)
    if selected is None:
        return None
    e = fields["value"].evidence
    start, end = selected.get("value", (e.start, e.end))
    if not body["start"] <= start < end <= body["end"]:
        return None
    position = _position(text, fact["value"], fact["unit"], start, end)
    if not position:
        return None
    method, point = position
    if method == "formula_review":
        return {"method": method, "possible_span": {"start": point[0], "end": point[1]}}
    value = fact["value"]
    quantity = fact["unit"] or (not value[0].isalpha() and any(c.isdecimal() for c in value))
    if selected and quantity:
        unit_span = None
        if fact["unit"]:
            unit = fields["unit"].evidence
            unit_span = selected.get("unit", (unit.start, unit.end))
        if (e.status != "ambiguous"
                or not _unit_confirmed(text, value, fact["unit"], point, (start, end), unit_span)):
            # Preserve the retrieved passage without endorsing a partial quantity.
            ref = cite(start, end, text[start:end])
            if ref not in fact["bindings"]["context"]:
                fact["bindings"]["context"].append(ref)
            return {"method": "quantity_review", "context": ref}
    for role, (left, right) in selected.items():
        fact["bindings"][role] = [cite(left, right, text[left:right])]
    fact["start"], fact["end"] = point
    fact["issues"] = []
    return {"method": method, "resolved_fields": sorted(selected)}


def _bridge(text, candidate, fact, body, neighbors, cite):
    """Show both saved halves for review. No joining across an uncited passage."""
    e = candidate.fields["value"].evidence
    if e.status != "matched" or e.start != body["end"] or not any(
            p.role == "neighbor_after" and p.span.start <= e.start < e.end <= p.span.end
            for p in candidate.source_context):
        return None
    prefixes = {(p.span.start, p.span.end, p.quote) for p, _ in neighbors[e.start]
                if body["start"] <= p.span.start < p.span.end <= e.start
                and not text[p.span.end:e.start].strip()}
    if len(prefixes) != 1:
        return None
    left, right, quote = prefixes.pop()
    if quote.rstrip().endswith((".", "?", "!", "。", "？", "！")):
        return None
    keys = ("field", "subject", "value", "unit", "conditions", "start", "end")
    for _, other in neighbors[e.start]:
        if not other["issues"] and all(fact[k] == other[k] for k in keys):
            return {"method": "already_covered", "covered_by": other["id"]}
    ref = cite(left, right, quote)
    context = fact["bindings"]["context"]
    if ref not in context:
        context.append(ref)
    return {"method": "split_sentence_review", "prefix": ref}


def restore_prose(text, result, jobs, facts, cite):
    """Recover evidence only for previously unresolved, individually pinned prose."""
    reviews = defaultdict(set)
    for item in result.review:
        if item.severity == "review":
            reviews[item.candidate_id].add(item.code)
    neighbors = defaultdict(list)
    for candidate, fact in zip(result.candidates, facts, strict=True):
        for key in candidate.chunk_ids:
            if key.startswith(("prose-", "chunk-")):
                for part in jobs[key][0]["body"]:
                    neighbors[part["start"]].extend((p, fact) for p in candidate.source_context
                                                    if p.role == "neighbor_before")
    for c, fact in zip(result.candidates, facts, strict=True):
        if (not fact["issues"] or not fact["value"] or len(c.chunk_ids) != 1
                or not c.chunk_ids[0].startswith(("prose-", "chunk-")) or c.row_relation_issues):
            continue
        parts = jobs[c.chunk_ids[0]][0]["body"]
        if len(parts) != 1:
            continue
        codes = reviews[c.candidate_id]
        failed = {check.code for check in c.checks if not check.passed}
        original = fact["issues"]
        if codes == {"value_only_in_context"}:
            note = _bridge(text, c, fact, parts[0], neighbors, cite)
        elif (codes <= {"evidence_ambiguous", "evidence_unmatched", "value_body_location_unverified"}
              and failed <= {"body_evidence", "evidence_matched"}
              and ("source_review" not in original or codes) and "unlocated_value" in original):
            note = _location(text, c, fact, parts[0], cite)
        else:
            continue
        if note:
            fact["prose_recovery"] = {**note, "original_issues": original, "review_codes": sorted(codes)}
            fact["refs"] = list(dict.fromkeys(k for group in fact["bindings"].values() for k in group))
