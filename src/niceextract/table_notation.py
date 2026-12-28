"""Optional cues for numeric table cells. Depend only on notation, never on field names."""

import re


# Use familiar SI symbols only as positive layout cues. Other units and expressions
# can always be named literally by the user or selected by the table reader.
_SYMBOL = r"(?:[YZEPTGMkhdcmµμunpfazy]?(?:mol|cd|Hz|Pa|Wb|rad|sr|lm|lx|g|m|s|A|K|N|J|W|C|V|F|Ω|S|T|H)|[%‰]|°[CF]?)"
_POWER = r"(?:\^[+−-]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+)?"
_UNIT = rf"{_SYMBOL}{_POWER}(?:\s*[/·⋅]\s*{_SYMBOL}{_POWER})*"
_MAGNITUDE = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)"
_EXPONENT = r"(?:[eE][+−-]?\d+|\s*×\s*10(?:\^?[+−-]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))"
_QUANTITY = re.compile(rf"\s*[<>≤≥≈~]?\s*{_MAGNITUDE}(?:{_EXPONENT})?\s*(?:{_UNIT})?\s*")
NOTE_MARK = re.compile(r"\$\s*(?:\{\})?\s*\^\{([A-Za-z0-9*†‡])\}\s*\$|<sup>([A-Za-z0-9*†‡])</sup>"
                       r"|\[\^([\w-]+)\]", re.I)


def numeric_cell(text):
    """An intervening quantity is compatible with a continuous row or column of values."""
    # A local footnote does not turn a numeric cell into the next panel header.
    # This is only a layout cue. The reading retains the full cell and its marker.
    mark = next((m for m in NOTE_MARK.finditer(text) if not text[m.end():].strip()), None)
    if mark:
        text = text[:mark.start()]
    return bool(_QUANTITY.fullmatch(text) or re.fullmatch(r"[\d\s.,%±+−<>~–—-]+", text))


def header_labels(quote):
    """Keep the entire heading first; split only a complete, recognizable unit suffix."""
    yield quote.strip()
    match = re.fullmatch(rf"(.+?)(?:\s*[/／]\s*{_UNIT}|\s*[(（]\s*{_UNIT}\s*[)）]|\s*\[\s*{_UNIT}\s*\])\s*", quote)
    if match:
        yield match[1].strip()
