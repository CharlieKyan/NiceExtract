"""Local table sections shared by table-route checks, batch hints and joint citations.

The physical grid and source offsets are never modified. Inferred bands are
only alternative scope hints: they cannot create citations or remove data.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from html import unescape
import re

from .structure import build_structure
from .table_notation import header_labels


def starts_with_reading(quote):
    """Layout cue only. Never replace original cell text or its coordinates."""
    from .table_coverage import _numeric

    text = unescape(re.sub(r"</?[A-Za-z][^<>]*>", "", quote))
    visible = re.sub(r"\\(?:[A-Za-z]+\s*\{|[()\[\],;! ])", "", text)
    return bool(_numeric({"quote": visible.lstrip(" \t\r\n$({")}))


def _numbered(cell):
    return starts_with_reading(cell["quote"])


def _title_shape(row):
    return any(c["quote"].strip() for c in row) and not any(map(_numbered, row))


def _formula_titles(row, below):
    """A reciprocal symbol can begin with a digit without being a reading.

    Require parallel text labels above quantitative columns and reject the
    entire hint if a plain reading is mixed into the apparent header band.
    """
    numeric = {c["column"] for c in below if _numbered(c)}
    plain = [c for c in row if c["column"] in numeric and not _numbered(c) and c["quote"].strip()]
    return len(plain) >= 2 and all(
        c["column"] in numeric and re.match(r"^[\s$({]*\d+\s*[/／]\s*\\?[^\W\d_]", c["quote"])
        for c in row if _numbered(c))


def _property(cell):
    # Require a separate label before a bracketed qualifier. The text alone
    # cannot distinguish a heading from e.g. a missing reading with a unit.
    label = cell["quote"].strip()
    part = re.fullmatch(r"(.+?)\s*(?:\([^)]+\)|\[[^]]+\]|（[^）]+）)", label)
    if part:
        return part[1].strip()
    return next((s for s in header_labels(label) if s and s != label), None)


def _candidate_rows(rows, explicit):
    """Unmarked adjacent layers and restarts, with data on the other side.

    Keep these rows in the first reading even when their geometry resembles
    headings. A text-only row in a Markdown conversion can also be data.
    """
    potential = set()
    prior_data = False
    for i, row in sorted(rows.items()):
        if i in explicit:
            prior_data = False
            continue
        if any(map(_numbered, row)):
            if i == 0 and _formula_titles(row, [c for r, band in rows.items() if r > i for c in band]):
                potential.add(i)
                continue
            prior_data = True
            continue
        if not _title_shape(row):
            continue
        # An unmarked title with a merged parent and child headings.
        if (not prior_data and any(c["colspan"] > 1 for c in row)
                and _title_shape(rows.get(i + 1, [])) and any(map(_numbered, rows.get(i + 2, [])))):
            potential.update((i, i + 1))
        if not any(map(_numbered, rows.get(i + 1, []))):
            continue
        if i == 0:
            potential.add(i)
            continue
        # Plain text belonging to a data row (such as an absent reading)
        # does not establish a second header or cancel a real parent label.
        repeats = row[0]["column"] == 0 and any(
            rows[j] and rows[j][0]["quote"].strip() == row[0]["quote"].strip() != ""
            for j in explicit | potential if j < i)
        # A possible restart needs an earlier axis label or an earlier
        # property in the same column. Parentheses alone are insufficient.
        labels = {(c["column"], name) for c in row if c["column"] and (name := _property(c))}
        parallel = any((c["column"], _property(c)) in labels
                       for j in explicit | potential if j < i for c in rows[j])
        # Two or more labelled children immediately below unqualified
        # parents can supply the second layer of a flattened Markdown band.
        children = (i - 1 in explicit and len(labels) > 1
                    and not any(_property(c) for c in rows[i - 1]))
        if repeats or parallel or children:
            potential.add(i)
    return potential - explicit


def _split_columns(titles, body, row_labels):
    """Restart at another label axis, never at each numeric subcolumn."""
    cuts = {0}
    numeric = {c["column"] for c in body if _numbered(c)}
    merged = {c["column"] for c in body if c["rowspan"] > 1 or c["colspan"] > 1}
    labels = {c["column"] for c in body if c["quote"].strip() and not _numbered(c)}
    row_titles = {c["column"] for c in body if _property(c)}
    for row in titles:
        if not row:
            continue
        first = row[0]
        by_column = {c["column"]: c for c in row}
        for cell in row[1:]:
            column = cell["column"]
            if column < 2 or cell["colspan"] != 1:
                continue
            repeats = (first["column"] == 0 and first["colspan"] == 1
                       and first["quote"].strip() and first["quote"].strip() == cell["quote"].strip())
            # A text column between quantities may be a grouping variable.
            # Require parallel headings too, and never cut through nested
            # rowspans merely because the alternating data types look similar.
            label_pair = (0 in labels and column in labels and not {0, column} & numeric
                          and not merged and column - 1 in numeric and column + 1 in numeric
                          and 1 in by_column and column + 1 in by_column
                          and (_parallel(by_column[1], by_column[column + 1])
                               or (_property(by_column[1]) and _property(by_column[column + 1]))
                               or {0, column} <= row_titles))
            if ((repeats or column in row_labels or label_pair)
                    and any(i < column for i in numeric) and any(i > column for i in numeric)):
                cuts.add(column)
    return sorted(cuts)


def _parallel(a, b):
    return bool((set(header_labels(a["quote"])) & set(header_labels(b["quote"]))) - {""})


class PanelLayout:
    """A coordinate index over one table. No inference of field names or units."""

    def __init__(self, table_input, *, table=None):
        if table is None:
            # Original table-route payloads contain no th metadata. Recover
            # markup locally without changing stored model requests.
            grids = build_structure(table_input.get("table_source", "")).tables
            table = grids[0] if len(grids) == 1 else None
        self.cells = {e["ref"]: e for e in table_input["entries"] if e["kind"] == "cell"}
        self.rows = defaultdict(list)
        for cell in self.cells.values():
            self.rows[cell["row"]].append(cell)
        explicit = set(table.header_rows) if table else set()
        self.possible = _candidate_rows(self.rows, explicit)
        self.headers_at = explicit | self.possible
        starts = sorted({0} | {r for r in self.headers_at if r - 1 not in self.headers_at})
        self.starts = starts
        self.columns = {}
        self.titles = {}
        self.labels = set(table.row_header_columns) if table else set()
        for start, stop in zip(starts, starts[1:] + [max(self.rows, default=-1) + 1]):
            titles = [self.rows[r] for r in range(start, stop) if r in self.headers_at]
            body = [c for r in range(start, stop) if r not in self.headers_at for c in self.rows[r]]
            self.columns[start] = _split_columns(titles, body, self.labels)
            self.titles[start] = [c for band in titles for c in band]
        self.split = len(starts) > 1 or len(self.columns[0]) > 1

    @classmethod
    def from_table(cls, text, table):
        return cls({"entries": [
            {"kind": "cell", "ref": c.cell_id, "row": c.row, "column": c.column,
             "rowspan": c.rowspan, "colspan": c.colspan, "start": c.span.start,
             "end": c.span.end, "quote": text[c.span.start:c.span.end]} for c in table.cells
        ]}, table=table)

    def panel(self, cell):
        top = self.starts[bisect_right(self.starts, cell["row"]) - 1]
        columns = self.columns[top]
        return top, columns[bisect_right(columns, cell["column"]) - 1]

    def same_panel(self, a, b):
        return self.panel(a) == self.panel(b)

    def headers(self, cell):
        """Potential column labels, in physical order, never inferred values."""
        top, _ = self.panel(cell)
        return [h for h in self.titles[top] if h["row"] < cell["row"]
                and h["column"] <= cell["column"] < h["column"] + h["colspan"]
                and self.same_panel(cell, h)]

    def problems(self, candidate):
        """Reject crossed citations even when unit and value share the same column."""
        if not self.split:
            return []
        fields = candidate["resolved_fields"]
        anchors = [a for a in candidate["resolved_anchors"] if a["ref"] in self.cells]
        if not anchors:
            return []
        # Citing the old header in both the value and unit bindings must
        # not enlarge the panel of a single anchored observation.
        primary = {v["ref"] for v in fields.get("value", [])}
        hits = [a for a in anchors if a["ref"] in primary]
        data = [a for a in hits if a["row"] not in self.headers_at]
        panels = {self.panel(self.cells[a["ref"]]) for a in data or hits or anchors}
        # A single value with matching anchors in distinct blocks does not
        # identify which object and unit belong together. Require disambiguation.
        if hits and len(panels) > 1:
            return [{"code": "citation_outside_local_panel", "record_id": candidate["record_id"],
                     "field": "value", "refs": [a["ref"] for a in hits]}]
        problems = []
        qualified = {**fields, "scope_sources": candidate.get("resolved_scope_sources", [])}
        for name, citations in qualified.items():
            for citation in citations:
                ref = citation["ref"]
                if ref in self.cells and self.panel(self.cells[ref]) not in panels:
                    problems.append({"code": "citation_outside_local_panel", "record_id": candidate["record_id"],
                                     "field": name, "source": {"ref": ref}})
        return problems
