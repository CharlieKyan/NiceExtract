"""Read a measurement on the original grid, including local repeated header bands."""

import re

from .dataset_citation import _unit_text
from .dataset_measurement_use import _captions
from .dataset_resolution_table import TablePaths, valid_measurement_cell
from .dataset_subject_identity import _span
from .normalization import evidence_quote
from .structure import build_structure
from .table_notation import numeric_cell
from .value_location import _math_spelling, locate_value


def _unit_token(unit):
    return re.sub(r"[\s\$\{\}]", "", _unit_text(unit or ""))


def _empty_or_numeric(raw):
    return not raw.strip() or numeric_cell(raw) or bool(_math_spelling(raw.strip().strip("$")))


class ResearchTables:
    def __init__(self, source):
        self.source = source
        self.grid = TablePaths(source, build_structure(source))

    def _selected_cell(self, obs, field):
        cells = {}
        for ref in obs.get("source_evidence", ()):
            if field not in ref.get("fields", ()):
                continue
            cell = self.grid.cells.get(ref.get("ref"))
            span = ref.get("span") or {}
            if (cell and cell.span.start <= span.get("start", -1) < span.get("end", -1) <= cell.span.end
                    and _span(self.source, {**span, "quote": evidence_quote(ref)})):
                cells[cell.cell_id] = cell
        return next(iter(cells.values())) if len(cells) == 1 else None

    def _merged_header(self, obs, value, owner, table):
        if (value.rowspan != 1 or value.colspan < 2 or owner.row != value.row
                or owner.column + owner.colspan > value.column):
            return None
        if any(not _empty_or_numeric(self.grid.quote(c)["quote"]) for c in table.cells
               if c.row <= value.row < c.row + c.rowspan and owner.column < c.column < value.column):
            return None
        # Full-width horizontal merges carry one reading only when the entire
        # same-width column band has an immediately governing property header.
        aligned = sorted((c for c in table.cells if c.row < value.row
                          and c.column < value.column + value.colspan
                          and value.column < c.column + c.colspan), key=lambda c: -c.row)
        for cell in aligned:
            raw = self.grid.quote(cell)
            if _empty_or_numeric(raw["quote"]):
                continue
            if cell.column != value.column or cell.colspan != value.colspan:
                return None
            prop, _, unit = raw["quote"].partition("/")
            if str(obs.get("source_property") or "").strip() not in {prop.strip(), raw["quote"].strip()}:
                return None
            if obs.get("unit") and (_unit_token(obs["unit"]) != _unit_token(unit)
                                    or self._selected_cell(obs, "unit") != cell):
                return None
            return raw
        return None

    def evidence(self, obs):
        path = obs.get("table_context") or {}
        value = self._selected_cell(obs, "value")
        owner = self._selected_cell(obs, "entity")
        if not value or not owner or value.cell_id.split("-r")[0] != owner.cell_id.split("-r")[0]:
            return None
        table = self.grid.tables[value.cell_id.split("-r")[0]]
        value_ref, owner_ref = self.grid.quote(value), self.grid.quote(owner)
        if owner_ref["quote"].strip() != str(obs.get("entity") or "").strip():
            return None
        if (not _span(self.source, path.get("value")) or path["value"].get("ref") != value.cell_id
                or not locate_value(self.source, obs["value"], value.span.start, value.span.end)):
            return None
        captions = _captions(self.source, table)
        if path.get("gap") == "merged_value_scope_requires_review":
            header = self._merged_header(obs, value, owner, table)
            if not header or obs.get("conditions"):
                return None
            return owner_ref, [value_ref, owner_ref, header, *captions], "merged_header"
        if path.get("qualifier_gap") == "qualifier_scope_unconfirmed":
            # A condition cited outside the grid may be the caption of this
            # very table. Check each assigned qualifier against that caption.
            cond = [r for r in obs.get("source_evidence", ()) if "conditions" in r.get("fields", ())]
            spans = sorted(captions, key=lambda c: c["start"])
            if (not cond or not spans or any(self.source[a["end"]:b["start"]].strip()
                                             for a, b in zip(spans, spans[1:]))
                    or not all(spans[0]["start"] <= (r.get("span") or {}).get("start", -1)
                               < (r.get("span") or {}).get("end", -1) <= spans[-1]["end"] for r in cond)):
                return None
            path = {**path, "qualifier_gap": None}
        if (not valid_measurement_cell(self.source, {**obs, "table_context": path})
                or path["owner"].get("ref") != owner.cell_id):
            return None
        if obs.get("citation_status") != "located" and obs.get("unit"):
            unit_cell = self._selected_cell(obs, "unit")
            if not unit_cell or not any(h.get("ref") == unit_cell.cell_id for h in path["headers"]):
                return None
            header = self.grid.quote(unit_cell)["quote"]
            if _unit_token(header.partition("/")[2] or header) != _unit_token(obs["unit"]):
                return None
        conditions = path.get("condition_context", [])
        refs = [value_ref, owner_ref, *path["headers"], *captions, *conditions,
                *(ref["full_claim"] for ref in conditions if ref.get("full_claim"))]
        return owner_ref, refs, "group" if path.get("scope") == "group" else "table"
