"""Verify an explicitly cited note against its original table and marked heading."""

import re

from .dataset_measurement_use import _captions
from .table_notation import NOTE_MARK as _NOTE


# Keep the printed marker separate from the unit or property. OCR may flatten a
# superscript following a closing unit bracket, e.g. "Duration (s)a".
_FLAT_MARK = re.compile(r"(?<=[)\]])\s*([a-z*†‡])$")
_SCOPED = re.compile(r"\b(?:except|excluding|unless|only|not|never|whereas|respectively for)\b|"
                     r"\b(?:first|last|even|odd|selected) (?:row|column|group)s?\b|"
                     r"除外|除非|仅适用|仅对|不适用", re.I)
_NOTE_END = re.compile(r"[\r\n]|<table\b", re.I)
_NEXT_LINE = re.compile(r"(?:\r\n|\n|\r)([^\r\n]*)")
_CLAUSE_START = re.compile(r"[,;，；。.](?:\s*(?:and|while|but))?\s*$", re.I)
_DEFINITION = re.compile(r"\b(?:means?|represents?|denotes?|stands? for)\b|表示|指代", re.I)
_PERIOD = r"(?<!\d)\.|\.(?!\d)|。"
_SENTENCE_END = re.compile(_PERIOD + r"|[;；]")
_SYMBOL = r"(?:\$[^$\n]+\$|[A-Z][A-Z0-9_+−=-]*|[a-z])"
_LEGEND_SUBJECT = re.compile(rf"(?:(?:and|while|but)\s+)?{_SYMBOL}"
                             rf"(?:\s*(?:[,，、]\s*(?:and\s+)?|\band\s+){_SYMBOL})*")


def displayed_conditions(obs):
    """Retain the complete cited sentence without changing the archived model condition."""
    subject = obs.get("research_subject") or {}
    if subject.get("route") == "ordered_statement" and subject.get("condition_quote"):
        return subject["condition_quote"]
    original = obs.get("conditions")
    refs = (obs.get("table_context") or {}).get("condition_context", [])
    claims = dict.fromkeys(ref["full_claim"]["quote"] for ref in refs if ref.get("full_claim"))
    if not claims:
        return original
    return "｜".join(filter(None, (original, "原表注 " + " / ".join(claims))))


def _heading_mark(text):
    matches = list(_NOTE.finditer(text))
    if matches and matches[-1].end() == len(text):
        return next(g for g in matches[-1].groups() if g), matches[-1].start()
    match = _FLAT_MARK.search(text)
    if match:
        return match[1], match.start()
    return None


def has_note_reference(quote, declared=()):
    """Unambiguous note references, excluding superscript digits that may denote powers."""
    text = quote.strip()
    mark = _heading_mark(text)
    if mark and mark[0] in declared:
        return True
    return any(m.end() == len(text) and (m[3] or not (m[1] or m[2]).isdigit()) for m in _NOTE.finditer(text))


def attached_note_labels(source, table):
    """Localize explicit importer-supplied notes only when each has a printed cell marker."""
    labels = set()
    cursor = table.span.end
    for note in sorted(table.footnotes, key=lambda span: span.start):
        body = source[note.start:note.end].strip()
        marker = _NOTE.match(body)
        if (note.start < cursor or source[cursor:note.start].strip() or not marker
                or _NOTE.search(body, marker.end())):
            return None
        key = next(group for group in marker.groups() if group)
        if key in labels:
            return None
        labels.add(key)
        cursor = note.end
    printed = {_heading_mark(source[c.span.start:c.span.end].strip()) for c in table.cells}
    return labels if labels <= {mark[0] for mark in printed if mark} else None


def _complete_claim(before, quote, after):
    """Do not drop either half of a qualified claim at a comma.

    Several legend definitions may occupy one sentence. A complete definition
    can stand alone beside other definitions; keep the whole note's coordinates.
    """
    if before and not _CLAUSE_START.search(before):
        return False
    if after and after[0] not in ".,;。；，" and quote[-1] not in ".;。；":
        return False
    left = _SENTENCE_END.split(before)[-1].strip()
    right = "" if quote[-1] in ".;。；" else _SENTENCE_END.split(after)[0].strip()
    return (not left and not right) or bool(
        _DEFINITION.search(quote) and all(_DEFINITION.search(fragment) for fragment in (left, right) if fragment))


def _covers_note(source, left, right, spans):
    """Every omitted statement must be a legend definition, not a possible qualification."""
    for start, end in [*sorted(spans), (right, right)]:
        for fragment in _SENTENCE_END.split(source[left:start]):
            fragment = fragment.strip(" \t\r\n,，")
            if fragment and not re.fullmatch(r"and|while|but", fragment, re.I):
                verb = _DEFINITION.search(fragment)
                if not verb or not _LEGEND_SUBJECT.fullmatch(fragment[:verb.start()].strip()):
                    return False
        left = max(left, end)
    return True


def _marked_sections(source, start):
    """Keep printed note boundaries, including indented Markdown paragraphs."""
    boundary = _NOTE_END.search(source, start)
    stop = boundary.start() if boundary else len(source)
    first = _NOTE.match(source, start)
    if first and first[3] and source.startswith(":", first.end()):
        # A Markdown definition owns its indented continuation, even after
        # blank lines. A reference inside the definition is not a new note.
        cursor = stop
        while line := _NEXT_LINE.match(source, cursor):
            cursor = line.end()
            if not line[1].strip():
                continue
            if not line[1].expandtabs(4).startswith("    "):
                break
            stop = cursor
        yield first[3], first.end() + 1, stop
        return
    marks = list(_NOTE.finditer(source, start, stop))
    for i, m in enumerate(marks):
        key = next(g for g in m.groups() if g)
        yield key, m.end(), marks[i + 1].start() if i + 1 < len(marks) else stop


def _next_note(source, start):
    while start < len(source) and source[start].isspace():
        start += 1
    return start if _NOTE.match(source, start) else None


def unread_note_markers(source, table, gaps):
    """Map printed note marks to unread qualifications, regardless of model citations."""
    start = _next_note(source, table.span.end)
    missing = {}
    # If the entire adjacent body is missing, even its note marker may have
    # been lost in the source. A column that points to an unresolved note
    # cannot be completed from the number and header alone.
    adjacent = next((g for g in gaps if g["end"] > table.span.end
                     and not source[table.span.end:g["start"]].strip()), None)
    if adjacent:
        missing[None] = adjacent
    while start is not None:
        for key, left, right in _marked_sections(source, start):
            missing.setdefault(key, None)
            if any(g["start"] < right and left < g["end"] for g in gaps):
                missing[key] = {"start": left, "end": right}
        start = _next_note(source, right)
    return missing


def unread_notes_for_path(path, missing):
    cells = [*path.get("headers", ()), path.get("value"), path.get("owner")]
    found = []
    for cell in cells:
        mark = cell and _heading_mark(cell["quote"].strip())
        if mark and (span := missing.get(mark[0], missing.get(None))) and span not in found:
            found.append(span)
    return found


def shared_note_sections(source, table, row_labels):
    """Index adjacent, marked note sections without row exceptions, once per axis."""
    start = _next_note(source, table.span.end)
    if start is None:
        return {}
    labels = {name.strip() for name in row_labels if name.strip()}
    sections = {}
    while start is not None:
        for key, left, right in _marked_sections(source, start):
            if key in sections:
                return {}
            sections[key] = left, right
        start = _next_note(source, right)
    shared = {}
    for key, (left, right) in sections.items():
        section = source[left:right]
        if not _SCOPED.search(section) and not any(
                re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", section, re.I) for name in labels):
            shared[key] = (left, right)
    return shared


def linked_conditions(source, table, headers, selections, sections):
    """Match original selections to the caption and the applicable heading's note marker."""
    if not sections:
        return None
    marked = {h["ref"]: mark for h in headers if (mark := _heading_mark(h["quote"].strip()))}
    captions = _captions(source, table)
    evidence, linked, note_spans = [], {}, {}
    for sel in selections:
        a, b, quote = sel.get("selected_start"), sel.get("selected_end"), sel.get("selected_quote")
        if (type(a) != int or type(b) != int or not 0 <= a < b <= len(source) or source[a:b] != quote
                or not isinstance(sel.get("ref"), str)):
            return None
        proof = {"start": a, "end": b, "quote": quote, "ref": sel["ref"]}
        if sel.get("kind") in {"footnote", "neighbor_after"}:
            labels = [label for label, (left, right) in sections.items() if left <= a < b <= right]
            if len(labels) != 1:
                return None
            label = labels[0]
            matched = {ref: cut for ref, (mark, cut) in marked.items() if mark == label}
            left, right = sections[label]
            before, after = source[left:a].strip(), source[b:right].strip()
            if not matched or not _complete_claim(before, quote, after):
                return None
            linked.update(matched)
            start = a
            if before.endswith((";", "；")) and quote.endswith((".", "。")):
                # A qualifier selected after a semicolon is part of the same
                # printed sentence. Keep its preceding clause in the delivery.
                prefix = re.split(_PERIOD, source[left:a])[-1].lstrip()
                start = a - len(prefix)
                proof["full_claim"] = {"start": start, "end": b, "quote": source[start:b]}
            note_spans.setdefault(label, []).append((start, b))
            proof.update(note_start=left, note_end=right)
        elif (sel.get("kind") not in {"caption", "neighbor_before"}
              or not any(c["start"] <= a < b <= c["end"] for c in captions)):
            return None
        evidence.append(proof)
    if any(not _covers_note(source, *sections[label], spans) for label, spans in note_spans.items()):
        return None
    return (evidence, linked) if linked else None
