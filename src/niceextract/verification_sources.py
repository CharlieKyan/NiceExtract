"""Bounded local reading tools over unchanged, source-indexed document text.

Search results are retrieval leads, not evidence of identity or attribution.
Every returned text is an exact Unicode slice; callers must retain the shown
ranges when deciding which quotations the model was actually allowed to cite.
"""

from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from copy import deepcopy
import re

from .chunking import _protected_positions, _sentence_ends
from .structure import build_structure


PASSAGE_CHARACTERS = 1600
SNIPPET_CHARACTERS = 400
MAX_READ_CHARACTERS = 24000


def _integer(value, low: int, high: int, name: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}.")


def outside_fallback_tables(start, end, tables):
    """Yield exact eligible subranges of an interval, in original source order."""
    for table in tables:
        if table["end"] <= start:
            continue
        if table["start"] >= end:
            break
        if start < table["start"]:
            yield start, table["start"]
        start = table["end"]
    if start < end:
        yield start, end


def eligible_region(start, end, length, tables):
    """Return the entire continuous readable interval around an original source span."""
    left = 0
    for table in tables:
        if table["end"] <= start:
            left = table["end"]
        elif end <= table["start"]:
            return left, table["start"]
        else:
            return None
    return left, length


def _merged_ranges(spans):
    merged = []
    for start, end in sorted((s["start"], s["end"]) for s in spans):
        if merged and start <= merged[-1]["end"]:
            merged[-1]["end"] = max(end, merged[-1]["end"])
        else:
            merged.append({"start": start, "end": end})
    return merged


def unread_ranges(prose_gaps, failures, *, source=None):
    """Exclude unread bodies and prose statements interrupted by an unread body."""
    if not prose_gaps and not failures:
        return []
    gaps = [s for gap in (*prose_gaps, *failures) for s in gap["body_segments"]]
    unfinished = [*prose_gaps, *(f for f in failures if f["kind"] == "prose")]
    if not source or not unfinished:
        return _merged_ranges(gaps)

    # A chunk can end in the middle of a claim. Its unseen continuation may
    # qualify the owner or value. Reuse the chunker's original sentence rules,
    # respecting paragraph, heading and table edges on either side.
    structure = build_structure(source)
    edges = {0, len(source)}
    edges.update(m.end() for m in re.finditer(r"\r?\n[ \t]*\r?\n", source))
    for obj in [*structure.headings, *structure.tables]:
        edges.update((obj.span.start, obj.span.end))
    covered, blocked = _protected_positions(source)
    boundaries = [0]
    for end in sorted(edges - {0}):
        boundaries.extend(_sentence_ends(source, boundaries[-1], end, covered, blocked))
    for gap in unfinished:
        for span in gap["body_segments"]:
            start, end = span["start"], span["end"]
            left = bisect_right(boundaries, start) - 1
            right = bisect_left(boundaries, end)
            if source[start:min(end, boundaries[left + 1])].strip():
                start = boundaries[left]
            if source[max(span["start"], boundaries[right - 1]):end].strip():
                end = boundaries[right]
            gaps.append({"start": start, "end": end})
    return _merged_ranges(gaps)


def evidence_exclusions(data, *, source=None):
    """Readable ranges are shared by verification, projections and later rereads."""
    tables = data.get("table_fallbacks", ())
    if "unread_ranges" in data:
        gaps = data["unread_ranges"]
    else:
        if not data.get("prose_gaps") and not data.get("chunk_failures"):
            return tables
        gaps = unread_ranges(data.get("prose_gaps", ()), data.get("chunk_failures", ()), source=source)
    if not tables:
        return gaps
    if not gaps or all(any(t["start"] <= g["start"] and g["end"] <= t["end"] for t in tables) for g in gaps):
        return tables
    return _merged_ranges([*tables, *gaps])


def touches_unread(value, gaps):
    """Inspect actual evidence coordinates, including a linked note's full cited claim."""
    if isinstance(value, dict):
        for a, b in (("start", "end"), ("note_start", "note_end")):
            start, end = value.get(a), value.get(b)
            if type(start) is int and type(end) is int and any(start < g["end"] and g["start"] < end for g in gaps):
                return True
        return any(touches_unread(child, gaps) for child in value.values() if isinstance(child, (list, dict)))
    return isinstance(value, list) and any(touches_unread(child, gaps) for child in value)


def reading_uses_unread(obs, gaps):
    """Test evidence used to deliver this reading, excluding unrelated context and alternatives."""
    table = obs.get("table_context") or {}
    proof_fields = ("source_evidence", "citation_evidence", "direct", "target", "fit",
                    "measurement_use_evidence", "measurement_method_caption", "measurement_method_local",
                    "filing_subjects", "row_relations", "research_use_evidence")
    table_fields = ("owner", "headers", "value", "condition_context", "unread_note_spans")
    return (any(touches_unread(obs.get(key), gaps) for key in proof_fields)
            or any(touches_unread(table.get(key), gaps) for key in table_fields)
            or touches_unread((obs.get("reading_review") or {}).get("evidence"), gaps))


class SourceIndex:
    """Deterministic passages and local search, with no network or model use."""

    def __init__(self, text: str, *, table_fallbacks=()):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("SourceIndex requires nonempty original text.")
        self.text = text
        self.table_fallbacks = table_fallbacks
        self.passages = self._passages()
        if table_fallbacks:
            eligible = []
            for passage in self.passages:
                for left, right in outside_fallback_tables(passage["start"], passage["end"], table_fallbacks):
                    eligible.append({**passage, "passage_id": f"passage-{len(eligible) + 1:06d}",
                                     "start": left, "end": right, "text": text[left:right],
                                     "partial_paragraph": passage["partial_paragraph"]
                                     or left != passage["start"] or right != passage["end"]})
            self.passages = eligible
        self._by_id = {item["passage_id"]: index for index, item in enumerate(self.passages)}
        self._starts = [item["start"] for item in self.passages]
        self._add_structure()
        # Case folding may expand characters (for example ß -> ss). Only
        # matches whose boundaries map to whole original characters are valid.
        pieces, offsets = [], array("Q", [0])
        for char in text:
            piece = char.casefold()
            pieces.append(piece)
            offsets.append(offsets[-1] + len(piece))
        self._folded, self._fold_offsets = "".join(pieces), offsets

    def _passages(self) -> list[dict]:
        text = self.text
        covered, blocked = _protected_positions(text)
        ends = [match.end() for match in re.finditer(r"\r?\n[ \t]*\r?\n", text)]
        if not ends or ends[-1] != len(text):
            ends.append(len(text))
        passages, paragraph_start = [], 0
        for paragraph_end in ends:
            sentence_ends = _sentence_ends(text, paragraph_start, paragraph_end, covered, blocked)
            start = paragraph_start
            while start < paragraph_end:
                cap = min(start + PASSAGE_CHARACTERS, paragraph_end)
                # One paragraph can contain thousands of sentences. Search its
                # sorted boundaries instead of rescanning all of them per slice.
                boundary_index = bisect_right(sentence_ends, cap) - 1
                boundary = sentence_ends[boundary_index] if boundary_index >= 0 else start
                if cap == paragraph_end:
                    end = cap
                elif boundary > start:
                    end = boundary
                else:
                    line = text.rfind("\n", start, cap)
                    end = line + 1 if line >= start else cap
                passages.append({
                    "passage_id": f"passage-{len(passages) + 1:06d}",
                    "start": start, "end": end, "text": text[start:end],
                    "partial_paragraph": start != paragraph_start or end != paragraph_end,
                    "forced_split": end != paragraph_end and end != boundary and text[end - 1] != "\n",
                })
                start = end
            paragraph_start = paragraph_end
        return passages

    def _ids_for_span(self, start: int, end: int) -> list[str]:
        first = max(0, bisect_right(self._starts, start) - 1)
        stop = bisect_left(self._starts, end)
        return [item["passage_id"] for item in self.passages[first:stop] if start < item["end"]]

    def _add_structure(self) -> None:
        structure = build_structure(self.text)
        heading_starts = [item.span.start for item in structure.headings]
        table_starts = [item.span.start for item in structure.tables]
        for passage in self.passages:
            hints = []
            previous_heading = bisect_right(heading_starts, passage["start"]) - 1
            if previous_heading >= 0:
                span = structure.headings[previous_heading].span
                hints.extend(self._ids_for_span(span.start, span.end))
            first = max(0, bisect_right(table_starts, passage["start"]) - 1)
            stop = bisect_left(table_starts, passage["end"])
            tables = [table for table in structure.tables[first:stop]
                      if table.span.start < passage["end"] and passage["start"] < table.span.end]
            for table in tables:
                spans = [table.rows[row] for row in table.header_rows]
                spans += table.captions + table.footnotes
                for span in spans:
                    hints.extend(self._ids_for_span(span.start, span.end))
            hints = list(dict.fromkeys(key for key in hints if key != passage["passage_id"]))
            passage.update(kind="table" if tables else "text",
                           context_passage_ids=hints[:12], context_hints_omitted=max(0, len(hints) - 12))

    def get(self, passage_id: str) -> dict:
        if not isinstance(passage_id, str) or passage_id not in self._by_id:
            raise ValueError("Unknown source passage ID.")
        return deepcopy(self.passages[self._by_id[passage_id]])

    def search(self, query: str, offset: int = 0, limit: int = 6) -> dict:
        """Find literal Unicode-casefold matches; no semantic claims or regex."""
        if not isinstance(query, str) or not query.strip() or len(query) > 256:
            raise ValueError("Search query must contain 1–256 nonblank source-search characters.")
        _integer(offset, 0, 1000000000, "offset")
        _integer(limit, 1, 12, "limit")
        needle, position, count, matches = query.casefold(), 0, 0, []
        while (position := self._folded.find(needle, position)) >= 0:
            folded_end = position + len(needle)
            start, end = bisect_left(self._fold_offsets, position), bisect_left(self._fold_offsets, folded_end)
            aligned = (self._fold_offsets[start] == position
                       and end < len(self._fold_offsets) and self._fold_offsets[end] == folded_end)
            position += 1
            if not aligned:
                continue
            if self.table_fallbacks and any(start < t["end"] and t["start"] < end for t in self.table_fallbacks):
                continue
            if offset <= count < offset + limit:
                identifiers = self._ids_for_span(start, end)
                passage = self.get(identifiers[0])
                left = max(passage["start"], start - SNIPPET_CHARACTERS // 2)
                right = min(passage["end"], max(end, left + SNIPPET_CHARACTERS))
                left = max(passage["start"], right - SNIPPET_CHARACTERS)
                matches.append({**passage, "start": left, "end": right, "text": self.text[left:right],
                                "match_start": start, "match_end": end,
                                "continuation_passage_ids": identifiers[1:], "snippet": True})
            count += 1
        has_more = offset + len(matches) < count
        return {"query": query, "matches": matches, "total": count, "offset": offset,
                "has_more": has_more, "next_offset": offset + len(matches) if has_more else None,
                "search_mode": "literal_casefold", "notice": "Search matches are leads, not semantic verification."}

    def _read_indices(self, indices: list[int], max_chars: int) -> dict:
        _integer(max_chars, 1, MAX_READ_CHARACTERS, "max_chars")
        passages, omitted, used = [], [], 0
        for index in dict.fromkeys(indices):
            item = self.passages[index]
            size = item["end"] - item["start"]
            if used + size > max_chars:
                omitted.append(item["passage_id"])
            else:
                passages.append(deepcopy(item))
                used += size
        return {"passages": passages, "omitted_passage_ids": omitted, "has_more": bool(omitted),
                "returned_characters": used,
                "notice": "Only returned passages were read; omitted passages remain unexamined."}

    def read(self, passage_ids: list[str], neighbors: int = 0, max_chars: int = 6000) -> dict:
        if not isinstance(passage_ids, list) or not 1 <= len(passage_ids) <= 3:
            raise ValueError("Read requires one to three source passage IDs.")
        _integer(neighbors, 0, 1, "neighbors")
        for key in passage_ids:
            self.get(key)  # Validate every requested ID before returning anything.
        requested = list(dict.fromkeys(self._by_id[key] for key in passage_ids))
        adjacent = [other for index in requested for other in range(index - neighbors, index + neighbors + 1)
                    if 0 <= other < len(self.passages) and other not in requested]
        # Requested passages take precedence over incidental neighbors.
        return self._read_indices([*requested, *adjacent], max_chars)

    def nearby(self, spans: list[dict], max_chars: int = 6000) -> dict:
        if not isinstance(spans, list):
            raise ValueError("Nearby requires source span dictionaries.")
        indices = []
        for span in spans:
            if not isinstance(span, dict):
                raise ValueError("Nearby requires source span dictionaries.")
            start, end = span.get("start"), span.get("end")
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(self.text):
                raise ValueError("Nearby span is outside the original Unicode source.")
            indices.extend(self._by_id[key] for key in self._ids_for_span(start, end))
        if not spans and self.passages:
            indices = [0]  # Seed a document with no localized extraction evidence.
        return self._read_indices(indices, max_chars)
