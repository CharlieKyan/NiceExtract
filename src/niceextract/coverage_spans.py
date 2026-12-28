"""Literal source anchors for coverage proposals. Never repair the quote or infer its meaning."""

from .observation_changes import _complete


_OPERATORS = ("−", "-", "+", "±", "–", "—", "~", "～", "×", "·", "/", "^", "⁻", "⁺",
              "\\pm", "\\times", "\\cdot", "\\div")
_MODIFIERS = ("<", "≤", "≥", "≈", "≠", "\\le", "\\leq", "\\ge", "\\geq", "\\sim", "\\approx")
_LAYOUT = " \t\u00a0\u202f{}$"


def _numeric_edges(left, right, literal):
    """Inspect the *original* neighbors even when the supplied quote clips a number."""
    before, after = left.rstrip(_LAYOUT), right.lstrip(_LAYOUT)
    if before.endswith(_OPERATORS + _MODIFIERS) or after.startswith(_OPERATORS):
        return False
    if before.endswith(">"):
        # A source cell can start immediately after its opening tag.
        _, opening, tag = before[:-1].rpartition("<")
        if not opening or not tag[:1].isalpha() or ">" in tag:
            return False
    # A grouping space, decimal comma or thin space can be part of the number.
    # A semicolon, a list separator or a word between points is not such a space.
    core = literal.strip(_LAYOUT)
    if core[:1].isdecimal() or core.startswith(("+", "-", "−", "±", ".")):
        if before[-1:].isdecimal() or left.endswith(".") or before.endswith("\\frac"):
            return False
        if len(before) >= 2 and before[-1] in "eE" and before[-2].isdecimal():
            return False
        if len(before) >= 2 and before[-1] in ",:" and before[-2].isdecimal() and left == before:
            return False
        if before.endswith("[") and after.startswith(","):
            return False
    if core[-1:].isdecimal():
        if after.startswith(".") and after[1:].lstrip(_LAYOUT + "~")[:1].isdecimal():
            return False
        if right.startswith("(") and right[1:2].isdecimal():
            return False
        if after[:1].isnumeric():
            return False
        if len(after) >= 2 and after[0] in ".,:" and after[1].isdecimal():
            return False
        if after.startswith("]") and before.endswith(","):
            return False
    return True


def _unit_edges(left, right, *, includes_number=False):
    """A bare token inside an exponent, denominator or product cannot stand for the unit."""
    before, after = left.rstrip(_LAYOUT), right.lstrip(_LAYOUT)
    if before.endswith(("\\mathrm", "\\text")):
        before = before[:before.rindex("\\")].rstrip(_LAYOUT)
    if before.endswith(("/", "^", "·", "°", "\\circ", "\\cdot", "\\frac", "\\times")):
        return False
    # Reject the second factor of a space-separated product following a reading.
    prefix = before.rsplit(maxsplit=2)
    if not includes_number and len(prefix) >= 2 and prefix[-2][-1:].isdecimal() and prefix[-1].isalpha():
        return False
    if after.startswith(("/", "^", "·", "⁻", "⁺", "\\cdot", "\\times")):
        return False
    if after[:1].isnumeric() or after.startswith(("\\mathrm", "\\,")):
        return False
    following = after.split(maxsplit=1)
    return not following or not following[0][0].isalpha() or not any(c in following[0] for c in ("⁻", "⁺", "^"))


def _fits(text, start, literal, role):
    if role in ("part", "context"):
        # Fragments are not complete identifiers. Their relationship requires review.
        return True
    if not _complete(text, start, literal, unit=role == "unit"):
        return False
    left, right = text[:start], text[start + len(literal):]
    # Keep accented letters and Unicode prefixes such as µ within the token.
    # Unspaced scripts may legitimately abut a number or unit.
    for edge, adjacent in ((literal[0], left[-1:]), (literal[-1], right[:1])):
        if edge.lower() != edge.upper() and adjacent.lower() != adjacent.upper():
            return False
    if role == "unit":
        return _unit_edges(left, right)
    if role == "value" and any(c.isdecimal() for c in literal):
        if literal.count("{") != literal.count("}"):
            return False
        if not _numeric_edges(left, right, literal):
            return False
        if literal[-1].isalpha() or literal.endswith("}"):
            return _unit_edges(left, right, includes_number=True)
    return True


def locate_span(text: str, ref: dict, literal: str, excerpt: str = "", *, role: str = "value") -> int | None:
    """Return one absolute Unicode offset inside a verified source, or leave it unresolved."""
    matches = positions(text, ref, literal, excerpt, role=role)
    return matches[0] if len(matches) == 1 else None


def positions(text, ref, literal, excerpt, *, role):
    """Keep multiple mentions of a label visible without selecting one by proximity."""
    if role not in ("value", "unit", "name", "part", "context"):
        raise ValueError("Unknown coverage span role.")
    start, end, quote = ref["start"], ref["end"], ref["quote"]
    if not (0 <= start < end <= len(text)) or text[start:end] != quote or not literal.strip():
        return []
    if role not in ("part", "context") and literal != literal.strip():
        return []
    if excerpt:
        pos = quote.find(excerpt)
        if pos < 0 or quote.find(excerpt, pos + 1) >= 0:
            return []
        start += pos
        end = start + len(excerpt)
    matches = []
    pos = text.find(literal, start, end)
    while pos >= 0:
        if _fits(text, pos, literal, role):
            matches.append(pos)
        pos = text.find(literal, pos + 1, end)
    return matches
