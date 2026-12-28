"""Locate description conditions in unchanged, already cited Unicode text.

Only a unique match within a single citation can supply evidence. Nearby and
multi-part matches are suggestions for review, never replacement citations.
"""

import re

from .normalization import SearchView
from .table_notation import _UNIT
from .value_location import _MATH, _SUPERSCRIPTS, _math_spelling, _numeric_boundary


_SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_CJK = re.compile(r"[\u3400-\u9fff，。；：！？、（）]")
_RENDER = re.compile(r"\\(?:mathrm|mathbf|mathit|mathsf|mathtt)\s*\{\s*([A-Za-z ]+?)\s*\}")
_INDEX = re.compile(r"((?:[A-Z][a-z]?){1,8})\s*_\s*(?:\{\s*(\d+)\s*\}|(\d))")
_PART = re.compile(
    _MATH.pattern
    + r"|(?P<sub>(?:[A-Z][a-z]?){1,8}[₀₁₂₃₄₅₆₇₈₉]+)"
    + r"|(?P<power>[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
    + r"|(?P<space>[ \r\n\u00a0\u2009\u202f]+)")
_PARAGRAPH = re.compile(r"\r?\n[ \t]*\r?\n|(?:^|\n)[ \t]*(?:#|[|]|<table\b)", re.I)
_END = re.compile(r"[。！？!?]|\.(?=\s)")
_DURATION = (r"(?i:(?:sec(?:ond)?|min(?:ute)?|h(?:r|our)?|d(?:ay)?|wk|week|mo(?:nth)?|yr|year)s?)"
             r"|[毫微纳]?秒|分钟|小时|天|日|周|月|年")
_TRAILING_UNIT = re.compile(rf"\s*(?:{_UNIT}|{_DURATION})(?![a-zA-Z])")
_TEX_OPERATOR = r"\\(?:times|cdot|pm|div)(?![A-Za-z])"
_LEADING_OPERATOR = re.compile(
    rf"(?:[+−\-–—±~～<>≈≤≥×·⋅*/^]|{_TEX_OPERATOR})" r"(?:\s*(?:\${1,2}|\\[)\]]))?\s*$")
_TRAILING_OPERATOR = re.compile(
    rf"\s*(?:[/·⋅^×*%‰°±~～⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹$]|[+−\-–—]\s*\d|\\[%\[(]|{_TEX_OPERATOR})")


def _math_atom(body):
    """Accept only whole simple labels with a numeric index or intact quantities."""
    if len(body) > 256 or re.search(r"\d\s+\d|[()]", body):
        return None
    label = _RENDER.sub(lambda m: m[1].replace(" ", ""), body).strip()
    # A single pair of formatting braces sometimes encloses the index as well.
    wrapped = re.fullmatch(r"\\(?:mathrm|mathbf)\s*\{([A-Za-z0-9_{} ]+)\}", label)
    if wrapped:
        label = wrapped[1].replace(" ", "")
    index = _INDEX.fullmatch(label)
    if index:
        return index[1] + (index[2] or index[3])
    quantity = _math_spelling(body)
    if quantity and re.fullmatch(rf"[+\-]?\d+(?:\.\d+)?(?:{_UNIT})?", quantity):
        return quantity
    return None


def _view(text, offset=0):
    """Record the complete original extent of each rendered atom."""
    output, origins, rules = [], [], set()
    cursor = 0
    for token in _PART.finditer(text):
        start, end = token.span()
        preceding = (output[-1][-2:] if output else "") + text[max(cursor, start - 2):start]
        output.append(text[cursor:start])
        origins.extend((offset + i, offset + i + 1) for i in range(cursor, start))
        kind = token.lastgroup
        if kind == "space":
            if _PARAGRAPH.search(token[0]):
                rendered = token[0]
            elif (_CJK.fullmatch(text[start - 1:start]) or _CJK.fullmatch(text[end:end + 1])
                  or (text[start - 1:start].isdigit() and re.match(r"%|°[CF]", text[end:end + 2]))):
                rendered = ""
            else:
                rendered = " "
        elif kind == "sub":
            rendered = token[0].translate(_SUBSCRIPTS)
        elif kind == "power":
            rendered = "^" + token[0].translate(_SUPERSCRIPTS)
        else:
            rendered = _math_atom(token[kind]) or token[0]
            kind = "math"
        # Keep adjacent digit runs in distinct atoms. Stripping the markup
        # in 1$2$, $1$2 or two consecutive formulas could invent a number.
        if ((rendered[:1].isdigit() and re.search(r"\d\.?$", preceding))
                or (rendered[-1:].isdigit() and re.match(r"\.?\d", text[end:end + 2]))):
            rendered = token[0]
        if rendered != token[0]:
            rules.add(kind)
        output.append(rendered)
        origins.extend([(offset + start, offset + end)] * len(rendered))
        cursor = end
    output.append(text[cursor:])
    origins.extend((offset + i, offset + i + 1) for i in range(cursor, len(text)))
    return SearchView("".join(output), tuple(origins), tuple(sorted(rules)))


def _whole(text, start, end, value):
    before, after = text[max(0, start - 1):start], text[end:end + 1]
    if (re.match("[a-zA-Z0-9]", value) and re.match(r"[a-zA-Z0-9_.^]", before)
            or re.search("[a-zA-Z0-9]$", value) and re.match(r"[a-zA-Z0-9_^⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉]", after)):
        return False
    # Keep signs and compound units even when a condition includes prose or
    # its submitted citation stops just before a denominator or exponent.
    if re.match(r"[+\-−]?\d", value) and _LEADING_OPERATOR.search(text, max(0, start - 256), start):
        return False
    if value[-1].isdigit() and _TRAILING_UNIT.match(text, end):
        return False
    if re.search(r"\d", value) and _TRAILING_OPERATOR.match(text, end):
        return False
    return _numeric_boundary(text, start, end, value)


def _matches(text, ranges, condition):
    target = _view(condition.strip()).text
    found = set()
    if not target:
        return found
    for start, end in ranges:
        view = _view(text[start:end], start)
        cursor = 0
        while (left := view.text.find(target, cursor)) >= 0:
            cursor = left + 1
            right = left + len(target)
            a = view.origins[left][0]
            b = view.origins[right - 1][1]
            # Never match just an exponent, prefix, endpoint or inner math token.
            if ((left and view.origins[left - 1][1] > a)
                    or (right < len(view.text) and view.origins[right][0] < b)):
                continue
            if _whole(view.text, left, right, target) and _whole(text, a, b, target):
                found.add((a, b))
    return found


def _neighborhood(text, start, end, lower, upper):
    left, right = max(lower, start - 240), min(upper, end + 240)
    for boundary in _PARAGRAPH.finditer(text, left, start):
        left = boundary.end()
    stop = _PARAGRAPH.search(text, end, right)
    if stop:
        right = stop.start()
    before = list(_END.finditer(text, left, start))
    after = _END.search(text, end, right)
    following = _END.search(text, after.end(), right) if after else None
    return before[-2].end() if len(before) > 1 else left, following.end() if following else right


def condition_evidence(context, spans, condition, *, nearby=True):
    text = context["_original"]
    ranges = [(s["start"], s["end"]) for s in spans]
    if not condition.strip() or not ranges:
        return None

    def evidence(status, positions):
        return {"status": status, "spans": [
            {"start": a, "end": b, "quote": text[a:b]} for a, b in sorted(positions)]}

    hits = _matches(text, ranges, condition)
    if len(hits) == 1:
        a, b = next(iter(hits))
        return evidence("literal" if text[a:b] == condition else "format_match", hits)
    if len(hits) > 1:
        return evidence("ambiguous", hits)
    if not nearby:
        return None

    lower = context["start"]
    upper = lower + len(context["source"])
    windows = [_neighborhood(text, a, b, lower, upper) for a, b in ranges]
    hits = _matches(text, windows, condition)
    if hits:
        return evidence("nearby" if len(hits) == 1 else "ambiguous", hits)
    parts = re.split("[;；]", condition)
    if not 2 <= len(parts) <= 8:
        return None
    pieces = []
    for part in parts:
        found = _matches(text, windows, part)
        if len(found) != 1:
            return None
        match = next(iter(found))
        if pieces and match[0] < pieces[-1][1]:
            return None
        pieces.append(match)
    return evidence("fragments", pieces)
