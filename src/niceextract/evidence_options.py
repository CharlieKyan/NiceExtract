"""Offer literal source intervals for selection, without inferring what they prove."""


_MATH = {"$": "$", "$$": "$$", r"\(": r"\)", r"\[": r"\]"}
_CLOSERS = '”’"）)]}》」』'


def _formulas(text):
    """Only complete delimited expressions. A bare LaTeX command has no known end."""
    spans = []
    i = depth = 0
    closing = ""
    while i < len(text):
        char = text[i]
        if char == "$":
            token = "$$" if text.startswith("$$", i) else "$"
        elif char == "\\":
            token = text[i:i + 2]
            if token not in (r"\(", r"\)", r"\[", r"\]"):
                i += 2  # Includes escaped dollars, braces and backslashes.
                continue
        else:
            if closing:
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth < 0:
                        return None
            i += 1
            continue
        if not closing:
            if token not in _MATH:
                return None
            start, closing = i, _MATH[token]
        else:
            if token != closing or depth or not text[start + len(token):i].strip():
                return None
            spans.append((start, i + len(token)))
            closing = ""
        i += len(token)
    return None if closing else spans


def _options(ref, spans, limit):
    """Keep repeated strings at distinct offsets and never clip an oversized option."""
    text, offset = ref["quote"], ref["start"]
    if offset < 0 or ref["end"] != offset + len(text):
        return []
    result = []
    for start, end in spans:
        while start < end and text[start].isspace():
            start += 1
        while start < end and text[end - 1].isspace():
            end -= 1
        if 0 < end - start <= limit:
            result.append((offset + start, offset + end))
    return sorted(set(result))


def value_options(ref: dict) -> list[tuple[int, int]]:
    """Offer full formulas in prose, or a short cell as printed, never a numeric substring."""
    text = ref["quote"]
    formulas = _formulas(text)
    if formulas is None:
        return []
    if "column" in ref:
        if len(formulas) > 1 or any(mark in text for mark in ("\n", "\r", ";", "；")):
            return []
        if formulas:
            left, right = formulas[0]
            if text[:left].strip() or text[right:].strip():
                return []
        return _options(ref, [(0, len(text))], 160)
    return _options(ref, formulas, 512)


def _clauses(text, formulas):
    """Offer sentences, single clauses and adjacent clauses, retaining all punctuation."""
    ends = dict(formulas)
    sentence = start = i = 0
    previous = None
    while i < len(text):
        if i in ends:
            i = ends[i]
            continue
        char = text[i]
        i += 1
        if char not in ".!?。！？;；,，\r\n":
            continue
        citation = char == "." and text.startswith("[", i)
        if char in ".," and i < len(text) and not (citation or text[i].isspace() or text[i] in _CLOSERS):
            continue
        while i < len(text) and text[i] in _CLOSERS:
            i += 1
        yield start, i
        if previous is not None:
            yield previous, i
        if char in ",，":
            previous = start
        else:
            yield sentence, i
            sentence, previous = i, None
        start = i
    if start < len(text):
        yield start, len(text)
        if previous is not None:
            yield previous, len(text)
            yield sentence, len(text)


def quote_options(ref: dict) -> list[tuple[int, int]]:
    """Give bounded witnesses in absolute Unicode positions, without joining sentences."""
    text = ref["quote"]
    formulas = _formulas(text)
    if formulas is None:
        return []
    return _options(ref, _clauses(text, formulas), 320)


def phrase_tokens(ref: dict) -> list[tuple[int, int]]:
    """Selectable phrase endpoints, with each delimited formula kept indivisible.

    A selection from token i through j includes the original intervening characters.
    Repeated words keep different indices. Separators never modify the source.
    """
    text = ref["quote"]
    formulas = _formulas(text)
    if formulas is None:
        return []
    ends = dict(formulas)
    spans = []
    i = 0
    while i < len(text):
        if i in ends:
            spans.append((i, ends[i]))
            i = ends[i]
            continue
        if text[i].isspace() or text[i] in ",;，；。！？":
            i += 1
            continue
        start = i
        while i < len(text) and i not in ends and not text[i].isspace() and text[i] not in ",;，；。！？":
            i += 1
            if "\u3400" <= text[i - 1] <= "\u9fff":
                break
        stop = i
        if stop > start and text[stop - 1] == "." and (i == len(text) or text[i].isspace()):
            stop -= 1
        if stop > start:
            spans.append((start, stop))
    return _options(ref, spans, 512)
