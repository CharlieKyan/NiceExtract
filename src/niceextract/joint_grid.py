"""Bind joint table evidence to one intersection and its printed qualifications."""

import re

from .dataset_citation import check_reading
from .dataset_identity import literal_name
from .dataset_table_notes import _heading_mark, shared_note_sections
from .legacy_delivery_evidence import _ordered_alias
from .table_notation import header_labels
from .table_panels import PanelLayout
from .value_location import locate_value
from .verification_sources import touches_unread


def _part(cell, source):
    start, end = cell.span.start, cell.span.end
    return {"ref": cell.cell_id, "start": start, "end": end, "quote": source[start:end]}


def _covers(cell, other, axis):
    pos = getattr(cell, axis)
    return pos <= getattr(other, axis) < pos + (cell.rowspan if axis == "row" else cell.colspan)


def _notes(source, table, refs, path, owner, blocked):
    """Expand just the marked section containing a citation, never an adjacent note."""
    marked = {p["ref"]: mark for p in [*path["headers"], path["value"], path["owner"]]
              if (mark := _heading_mark(p["quote"].strip()))}
    if not marked:
        return True
    axis = "column" if path["axis"] == "row" else "row"
    labels = [_part(c, source)["quote"] for c in table.cells if getattr(c, axis) == getattr(owner, axis)]
    sections = shared_note_sections(source, table, labels)
    notes = []
    for key in dict.fromkeys(m[0] for m in marked.values()):
        if key not in sections:
            return False
        a, b = sections[key]
        if not any(source[max(a, r["start"]):min(b, r["end"])].strip() for r in refs):
            return False
        note = {"ref": table.table_id + ":note:" + key, "start": a, "end": b, "quote": source[a:b]}
        if touches_unread(note, blocked):
            return False
        notes.append(note)
    path["condition_context"] = notes
    path["note_marker_offsets"] = {k: m[1] for k, m in marked.items()}
    return True


def _row_partner(source, cells, cell, header_rows, rules, item):
    """Use a separate column only if the cited task names its heading explicitly."""
    field = rules.get("partners", {}).get(item["field"])
    if not field or not item.get("partner"):
        return []
    names = {s.casefold() for s in [field, rules.get("fields", {}).get(field)] if isinstance(s, str)}
    titles = [c for c in cells if c.row in header_rows and c.colspan == 1 and c.column != cell.column
              and _part(c, source)["quote"].strip().casefold() in names]
    if not titles:
        return []
    peers = [c for c in cells if _covers(c, cell, "row") and c.column == titles[0].column and c.colspan == 1]
    if len(titles) != 1 or len(peers) != 1 or _part(peers[0], source)["quote"].strip() != item["partner"]:
        return None
    return [_part(titles[0], source), _part(peers[0], source)]


def _partner(source, path, item, rules, blocked):
    partner = item.get("partner")
    if not partner or path.get("partner_cells"):
        return True
    if not path["headers"]:
        return False
    leaf = path["headers"][0]
    cut = path.get("note_marker_offsets", {}).get(leaf["ref"])
    label = leaf["quote"].strip()[:cut].strip()
    if partner in header_labels(label):
        return True
    # A list in a note is evidence only for the label at its own position.
    notes = path.get("condition_context", ())
    aliases = _ordered_alias(label, notes, None, source, blocked)
    if aliases:
        return set(aliases) == {partner}
    # A task may supply a relationship pattern. Its matched phrase also
    # has to name this column, not a different property in the same note.
    names = set()
    titles = [s.casefold() for s in header_labels(label)]
    for pattern in rules.get("partner_patterns", {}).get(item["field"], ()):
        for note in notes:
            for match in re.finditer(pattern, note["quote"]):
                if match[1] and any(re.search(literal_name(t), match[0].casefold()) for t in titles if t):
                    names.add(match[1])
    return names == {partner}


def _reading(source, path, item):
    value = path["value"]
    # A citation to just one endpoint cannot create two independent points.
    if re.fullmatch(r"[+−-]?\d+(?:\.\d+)?", item["value"]) and re.search(
            r"\d\s*(?:[~～–—±-]|to\b|至)\s*[+−-]?\d", value["quote"]):
        return False
    evidence = [{"fields": ["unit"], "span": p} for p in path["headers"]]
    evidence.append({"fields": ["value"], "span": path["value"]})
    obs = {**item, "source_kind": "table", "source_evidence": evidence, "table_context": path}
    return check_reading(source, obs, allow_search=False)["citation_status"] == "located"


def grid(source, table, refs, item, rules=None, blocked=()):
    """Require cited owner, value and all aligned headings to agree on one path."""
    layout = PanelLayout.from_table(source, table)
    header_rows = layout.headers_at
    by_ref = {c.cell_id: c for c in table.cells}
    cells = [c for c in table.cells if any(r["start"] <= c.span.start and c.span.end <= r["end"] for r in refs)]
    owners = [c for c in cells if item["subject"] and _part(c, source)["quote"].strip() == item["subject"]]
    hits = []
    for cell in cells:
        if cell.is_header or not locate_value(
                source, item["value"], cell.span.start, cell.span.end):
            continue
        entry = layout.cells[cell.cell_id]
        local = [c for c in cells if layout.same_panel(entry, layout.cells[c.cell_id])]
        for owner in owners:
            if owner == cell or owner not in local:
                continue
            horizontal = _covers(owner, cell, "row")
            # A merged reading cannot identify a single intersecting member
            # when it covers a larger extent than that member's own label.
            if item.get("kind", "direct") == "direct" and (
                    (horizontal and owner.row + owner.rowspan < cell.row + cell.rowspan)
                    or (not horizontal and owner.column + owner.colspan < cell.column + cell.colspan)):
                continue
            if horizontal:
                headers = [by_ref[h["ref"]] for h in reversed(layout.headers(entry))]
            elif owner.row in header_rows and _covers(owner, cell, "column"):
                _, left = layout.panel(entry)
                headers = [c for c in table.cells if c.column < cell.column and _covers(c, cell, "row")
                           and (c.column == left or c.is_header) and layout.same_panel(entry, layout.cells[c.cell_id])]
                headers.sort(key=lambda c: -c.column)
            else:
                continue
            # In a table without a header, require the unit in the reading cell
            # itself. Neither the first row nor a previous panel can supply it.
            if (not headers and (header_rows or not item.get("unit"))) or not all(c in cells for c in headers):
                continue
            # One merged cell across separate leaf properties cannot be
            # identified with just the first of those properties.
            if item.get("kind", "direct") == "direct":
                axis, extent = ("column", "colspan") if horizontal else ("row", "rowspan")
                if getattr(cell, extent) > 1 and (not headers or
                        getattr(headers[0], axis) + getattr(headers[0], extent)
                        < getattr(cell, axis) + getattr(cell, extent)):
                    continue
            path = {"value": _part(cell, source), "owner": _part(owner, source),
                    "axis": "row" if horizontal else "column", "headers": [_part(c, source) for c in headers]}
            if horizontal:
                peer = _row_partner(source, local, cell, header_rows, rules or {}, item)
                if peer is None:
                    continue
                if peer:
                    path["partner_cells"] = peer
            if (_notes(source, table, refs, path, owner, blocked) and _reading(source, path, item)
                    and _partner(source, path, item, rules or {}, blocked)):
                hits.append(path)
    return hits[0] if len(hits) == 1 else None
