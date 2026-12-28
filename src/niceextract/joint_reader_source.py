"""Source windows shared by the joint preflight, reader and targeted rechecks."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil
import re

from .chunking import chunk_document
from .contextual_chunking import merge_spans
from .errors import ConfigurationError
from .models import ContextOptions, SourceSpan
from .structure import Table, build_structure


@dataclass
class Window:
    start: int
    end: int
    table: Table | None = None


def _windows(source, structure, size, row_limit):
    """Pack short adjacent sections. Never split a physical table row or rowspan."""
    blocks = chunk_document(source, max_chars=size, table_rows_per_chunk=row_limit,
                            context=ContextOptions(mode="structure"), structure=structure)
    result = []
    for block in blocks:
        start, end = block.body_segments[0].start, block.body_segments[-1].end
        table = next((t for t in structure.tables if t.span.start < end and start < t.span.end), None)
        if (result and not table and not result[-1].table and end - result[-1].start <= size):
            result[-1].end = end
        else:
            result.append(Window(start, end, table))
    return result


def windows(source, budget):
    if type(budget) is not int or budget < 0:
        raise ConfigurationError("Joint reading requires a nonnegative integer call allowance.")
    if not isinstance(source, str) or not source.strip():
        raise ConfigurationError("Joint reading requires a nonempty source.")
    structure = build_structure(source)
    roster_calls = min(ceil(len(source) / 56000), max(0, budget - 1))
    available = budget - roster_calls
    blocks = _windows(source, structure, 6200, 3)
    # Use the same plan on dry runs and live requests. Don't claim coverage just
    # because an oversized paper was shown in part during roster collection.
    if len(blocks) > available:
        blocks = _windows(source, structure, 12000, 8)
    if len(blocks) > available:
        # A small budget can still cover short papers containing many tiny tables.
        packed = []
        for w in blocks:
            if packed and w.end - packed[-1].start <= 12000:
                packed[-1] = Window(packed[-1].start, w.end)
            else:
                packed.append(w)
        blocks = packed
    roster = []
    cursor = 0
    while len(roster) < roster_calls and cursor < len(source):
        end = min(len(source), cursor + 56000)
        if end < len(source):
            end = max((w.end for w in blocks if cursor < w.end <= end), default=end)
        roster.append(Window(cursor, end))
        cursor = end
    # A boundary just before the limit may have left a short final section.
    if roster and len(source) <= roster_calls * 56000:
        roster[-1].end = len(source)
    return structure, roster, blocks[:available], blocks[available:]


def read_plan(source, max_model_calls):
    _, roster, read, unread = windows(source, max_model_calls)
    return {"roster_calls": len(roster), "read_calls": len(read),
            "unread_ranges": [{"start": w.start, "end": w.end} for w in unread]}


def _span(start, end):
    return SourceSpan(start=start, end=end)


class SourceView:
    """Only exact text shown on this call may supply a quote or source reference."""

    def __init__(self, source, structure, body, extra=()):
        self.source = source
        contexts = list(extra)
        self.parts = {}
        for window in body:
            start, end = window.start, window.end
            self.parts[f"body{len(self.parts) + 1}"] = _span(start, end)
            for table in structure.tables:
                if not (table.span.start < end and start < table.span.end):
                    continue
                contexts.extend([*table.captions, *table.footnotes])
                # Some Markdown importers omit header/footnote metadata. Show the
                # first rows and neighboring text. Only the model can cite them.
                header = set(table.header_rows or [0, 1])
                for index, row in enumerate(table.rows):
                    if index in header or start < row.end and row.start < end:
                        self.parts[f"{table.table_id}:row{index}"] = row
                contexts.extend([_span(max(0, table.span.start - 550), table.span.start),
                                 _span(table.span.end, min(len(source), table.span.end + 1200))])
            headings = [h.span for h in structure.headings if h.span.start < start]
            if headings:
                contexts.append(headings[-1])
        for i, part in enumerate(merge_spans(contexts), 1):
            if not any(w.start <= part.start and part.end <= w.end for w in body):
                self.parts[f"context{i}"] = part
        self.body = body

    def payload(self):
        # Printed Markdown/HTML rows get stable handles without duplicating the
        # text of the whole table in every request.
        return {key: self.source[span.start:span.end] for key, span in self.parts.items()}

    def _locate(self, quote):
        found = None
        for span in self.parts.values():
            index = self.source.find(quote, span.start, span.end)
            if index >= 0:
                # A physical row may also be shown as part of its body.
                if ((found is not None and found.start != index)
                        or self.source.find(quote, index + 1, span.end) >= 0):
                    return None
                found = _span(index, index + len(quote))
        return found

    def proof(self, item):
        spans, unmatched = {}, []
        for quote in item.quotes:
            span = self._locate(quote) if quote.strip() else None
            if span:
                spans[span.start, span.end] = quote
            else:
                unmatched.append(quote)
        for key in item.refs:
            span = self.parts.get(key)
            # Body/context references are too broad to stand in for an exact
            # quotation. Row references correspond to physical table rows.
            if not span or ":row" not in key:
                unmatched.append(key)
            else:
                spans[span.start, span.end] = self.source[span.start:span.end]
        return {"quotes": [*spans.values(), *unmatched],
                "spans": [{"start": s, "end": e, "quote": q} for (s, e), q in spans.items()],
                "unmatched_quotes": unmatched}


def review_windows(source, issues, readings, blocks, tables):
    """Retrieve complete original windows, preferring cited data and named objects."""
    if not blocks:
        return []
    anchors, leads = set(), []
    for issue in issues:
        item = readings.get(issue["reading_id"])
        if item:
            anchors.update(span["start"] for span in item["spans"])
            leads.extend([item["value"], item["partner"]])
        if "start" in issue:
            anchors.add(issue["start"])
        field = issue["field"]
        if field and not item:
            description = tables[issue["table"]]["fields"].get(field, "")
            leads.extend(re.findall(r"[a-zA-Z]{4,}|[\u4e00-\u9fff]{2,5}", field + " " + description))
        leads.append(issue["subject"])
    leads = {key.casefold() for key in leads if key}
    ranked = []
    for i, block in enumerate(blocks):
        text = source[block.start:block.end].casefold()
        hits = sum(block.start <= pos < block.end for pos in anchors)
        score = sum(key in text for key in leads)
        ranked.append((-hits, -score, i, block))
    selected, size = [], 0
    for _, _, _, block in sorted(ranked):
        if selected and size + block.end - block.start > 26000:
            continue
        selected.append(block)
        size += block.end - block.start
    return sorted(selected, key=lambda b: b.start)
