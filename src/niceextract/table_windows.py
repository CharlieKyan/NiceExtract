"""Bound output responsibility without rewriting a table or its physical headers.

Every physical cell belongs to exactly one window. The full, unchanged table is
still shared context, so merged labels, units and footnotes remain available.
These helpers never infer that an owned cell contains a requested measurement.
"""

from __future__ import annotations

from copy import deepcopy
import re

from .contextual_chunking import _table_bodies, enrich_chunk, merge_spans
from .errors import ConfigurationError
from .json_validation import digest
from .models import ContextOptions, DocumentChunk, SourceSpan, TaskSpec
from .table_attribution import header_label
from .table_panels import PanelLayout, starts_with_reading
from .value_location import value_occurrences


WINDOW_REVISION = "table-window-v1"


def retry_tables(plan, report):
    """Select failed data batches alone. Leave every prior answer in its original run."""
    try:
        old, audit = report["plan"], report["audit"]
        keys = ("source_sha256", "task_sha256", "strategy", "view", "table_policy", "table_data_rows")
        if (not plan.get("table_data_rows") or any(old[k] != plan[k] for k in keys)
                or audit["plan_sha256"] != digest(old)
                or audit["evidence_sha256"] != digest([audit["jobs"], audit["records"], audit["cells"]])):
            raise ValueError
        # Changing the output budget may repartition prose. Never send that prose again.
        prior = {}
        for before, receipt in zip(old["jobs"], audit["jobs"], strict=True):
            key = before["chunk_id"]
            if key != receipt["chunk_id"] or key in prior:
                raise ValueError
            if "table_scope" in before:
                prior[key] = (before, receipt)
        selected, skipped = [], []
        for job in plan["jobs"]:
            failed = False
            if "table_scope" in job:
                before, receipt = prior.pop(job["chunk_id"])
                if any(job[k] != before[k] for k in ("body", "columns", "table_scope")):
                    raise ValueError
                failed = receipt["status"] in {"failed", "context_overflow", "not_sent"}
            if failed and job["table_scope"]["data_rows"]:
                selected.append(job["chunk_id"])
            else:
                skipped.append(job["chunk_id"])
                if job["status"] != "header_only":
                    job.update(original_status=job["status"], status="skipped_by_focus")
        if prior:
            raise ValueError
    except (TypeError, KeyError, ValueError, AttributeError, RecursionError):
        raise ConfigurationError("Table retry requires the same source, task and intact row assignments.") from None
    plan["table_retry"] = {"selected": selected, "skipped": skipped, "prior_plan_sha256": audit["plan_sha256"]}
    plan["planned_calls"] = sum(j["status"] == "ready" for j in plan["jobs"])
    return skipped

DATA_ROW_INSTRUCTIONS = """
Read the complete table, but answer only for output_scope.data_rows (zero-based
row numbers in table.entries). This narrows physical window ownership further.
Do not return other rows. Column headings, units and subheadings are context,
never observed values. Cite them to explain an owned reading. Row labels may
identify a subject. Use each cell's original ref and quote. Check the first and
last assigned rows, including any merged labels. Do not repeat a shared group
reading as individual values. If a possible_header_rows cell actually reports
a requested observation, preserve it for separate review in the first batch.
Inspect every assigned data cell against its own column heading and unit,
including the rightmost columns. For each measurement use the reading cell
itself as both the observation anchor and the value source (relation anchor).
Row labels may themselves supply requested names. Footnotes and surrounding
prose can supply context and exceptions but never substitute for cell values.
Use output_scope.column_index as a checklist. For each column, look at all
matching headers and units, then check the data cells below. The index is
untrusted source material. Do not return the checklist. Skip unrelated columns.
Where present, output_scope.panel_hints gives possible blocks for the assigned
rows. Check the actual table before using them; inferred headings can be data.
Do not borrow an earlier block's units or labels across a header restart.
"""


def data_scope(table_input, scope):
    """Give the reader a compact column view without assigning fields or inventing cells."""
    headers = set(scope["header_rows"] + scope["possible_header_rows"])
    rows = set(scope["data_rows"])
    layout = PanelLayout(table_input)
    if layout.split or layout.possible - headers:
        # Preserve a separate scope for each block. These hints never change
        # row ownership or turn unmarked text rows into confirmed headings.
        hints = {}
        for cell in layout.cells.values():
            if cell["row"] not in rows:
                continue
            top, left = layout.panel(cell)
            if (top, left) not in hints:
                hints[top, left] = {"start_row": top, "start_column": left,
                                    "heading_rows": sorted({h["row"] for h in layout.titles[top]})}
        return {**scope, "column_index": [], "panel_hints": list(hints.values())}
    # Repeated header bands and cells spanning multiple properties do not
    # establish a single column path. The original grid remains available.
    if headers != set(range(len(headers))) or any(
            e["kind"] == "cell" and e["row"] in rows and e["colspan"] > 1
            for e in table_input["entries"]):
        return {**scope, "column_index": []}
    columns = {}
    for cell in table_input["entries"]:
        if cell["kind"] != "cell" or cell["row"] not in rows:
            continue
        column = columns.setdefault(cell["column"], {"headers": [], "cells": []})
        column["cells"].append([cell["ref"], cell["quote"]])
    for cell in table_input["entries"]:
        if cell["kind"] != "cell" or cell["row"] not in headers:
            continue
        for index in range(cell["column"], cell["column"] + cell["colspan"]):
            if index in columns:
                columns[index]["headers"].append([cell["ref"], cell["quote"]])
    return {**scope, "column_index": list(columns.values())}


def _possible_headers(text, table):
    """Recognize an unmarked multi-level column band, never an arbitrary first row."""
    if table.header_rows or not table.cells:
        return []
    first = [c for c in table.cells if c.row == 0]
    depth = max((c.rowspan for c in first), default=1)
    if depth < 2 or depth >= len(table.rows) or not any(c.colspan > 1 for c in first):
        return []
    # A merged title sits above distinct sublabels. Avoid treating a merged
    # data group (including signed/scaled numeric readings) as a header.
    if not any(c.row == 1 and any(h.colspan > 1 and h.column <= c.column < h.column + h.colspan
                                   for h in first) for c in table.cells):
        return []
    def numeric(cell):
        return starts_with_reading(text[cell.span.start:cell.span.end])

    if (any(numeric(c) or c.row + c.rowspan > depth for c in table.cells if c.row < depth)
            or not any(numeric(c) for c in table.cells if c.row == depth)):
        return []
    return list(range(depth))


def _window_ids(prefix, count):
    """Generate distinct binary leaf IDs compatible with the physical window format."""
    if count == 1:
        yield prefix
    else:
        yield from _window_ids(prefix + ".1", count // 2)
        yield from _window_ids(prefix + ".2", count - count // 2)


def data_windows(text, parent, structure, limit):
    """Assign each physical row once, counting only data rows toward the soft limit."""
    table = next(t for t in structure.tables if t.table_id == parent.chunk_id)
    possible = _possible_headers(text, table)
    headers = set(table.header_rows + possible)
    layout = table.model_copy(update={"header_rows": sorted(headers)})
    # Keep connected rowspans whole. A terminal band without data belongs to
    # the previous batch. The first and last batch own surrounding whitespace.
    # Pack adjacent groups only if the entire next group still fits.
    spans = _table_bodies(layout, len(text), 1)
    active = {c.row for c in table.cells if c.row not in headers}
    starts, batches = [], []
    for (span,) in spans:
        rows = sorted(row for row in active if span.start <= table.rows[row].start < span.end)
        if not rows:
            continue
        if batches and len(batches[-1]) + len(rows) <= limit:
            batches[-1].extend(rows)
        else:
            starts.append(span.start)
            batches.append(rows)
    if not batches:
        batches = [[]]
    body = parent.body_segments or parent.segments
    edges = [body[0].start, *starts[1:], body[-1].end]
    ids = _window_ids(parent.chunk_id, len(batches))
    for i, (key, rows) in enumerate(zip(ids, batches, strict=True)):
        chunk = parent
        if key != parent.chunk_id:
            left, right = edges[i:i + 2]
            owned = [SourceSpan(start=left, end=right)]
            base = DocumentChunk(chunk_id=key, text=text[left:right], segments=owned, body_segments=owned)
            chunk = enrich_chunk(text, base, structure, parent.context_policy or ContextOptions(mode="structure"))
        yield chunk, {"table_id": table.table_id, "data_rows": rows,
                      "header_rows": table.header_rows, "possible_header_rows": possible}


def _has_data_value(record, table_input, data_cells):
    """For mixed refs require one exact data value inside a cited data anchor."""
    from .table_routes import _resolve

    value = record["fields"].get("value", {})
    try:
        anchors = [_resolve(a, data_cells) for a in record["anchors"] if a["ref"] in data_cells]
        sources = [_resolve(s, data_cells) for s in value.get("sources", []) if s["ref"] in data_cells]
    except ValueError:
        # Missing or ambiguous quotation. Keep the candidate for review.
        return False
    base = table_input["start"]
    positions = set()
    for source in sources:
        left, right = source["selected_start"] - base, source["selected_end"] - base
        for point in value_occurrences(table_input["table_source"], value["value"], left, right):
            positions.add((base + point["start"], base + point["end"]))
    if len(positions) != 1:
        return False
    start, end = positions.pop()
    return any(a["selected_start"] <= start and end <= a["selected_end"] for a in anchors)


def defer_header_values(raw, table_input, scope, *, pair_labels=True):
    """Keep raw header claims in the audit, with their original indices and refs."""
    rows = set(scope["header_rows"] + scope["possible_header_rows"])
    if not rows:
        return []
    cells = {e["ref"]: e for e in table_input["entries"] if e["kind"] == "cell"}
    headings = {ref for ref, cell in cells.items() if cell["row"] in rows}
    data_rows = set(scope["data_rows"])
    data_cells = {ref: cell for ref, cell in cells.items() if cell["row"] in data_rows}
    held, kept, indices = [], [], []
    for index, record in zip(raw["record_indices"], raw["records"], strict=True):
        anchors = {s["ref"] for s in record["anchors"]}
        sources = {s["ref"] for s in record["fields"].get("value", {}).get("sources", [])}
        refs = anchors | sources
        if (not refs & headings or (refs - headings and _has_data_value(record, table_input, data_cells))
                or (pair_labels and header_label(record, cells, rows, data_rows))):
            indices.append(index)
            kept.append(record)
            continue
        evidence = "possible_header" if scope["possible_header_rows"] else "explicit_header"
        if refs - headings:
            evidence = "mixed_refs"
        held.append({"response_index": index, "record_type": record["record_type"],
                     "reason": "header_value", "refs": sorted(refs & headings),
                     "evidence_scope": evidence, "raw": record})
    raw.update(records=kept, record_indices=indices)
    return held


def _owned_cells(entries: list[dict], start: int, end: int) -> list[dict]:
    cells = []
    for entry in entries:
        if entry["kind"] != "cell":
            continue
        left, right = entry["start"], entry["end"]
        # Empty cells use their physical point; the right window owns a seam.
        owned = start <= left < end and right <= end
        if not owned and max(start, left) < min(end, right):
            raise ConfigurationError("Table window cuts through a physical cell.")
        if owned:
            cells.append(entry)
    return cells


def add_table_window(table_input: dict, chunk: DocumentChunk) -> dict:
    """Add checked ownership; canonical split-tree validation is execution's job."""
    spans = merge_spans(chunk.body_segments or chunk.segments)
    if len(spans) != 1:
        raise ConfigurationError("A table window needs one contiguous owned source range.")
    start, end = spans[0].start, spans[0].end
    if end <= table_input["start"] or start >= table_input["end"]:
        raise ConfigurationError("Table window does not overlap its source table.")
    cells = _owned_cells(table_input["entries"], start, end)
    if not cells:
        raise ConfigurationError("Table window owns no physical cells.")
    result = deepcopy(table_input)
    result["window"] = {"revision": WINDOW_REVISION, "chunk_id": chunk.chunk_id,
                        "start": start, "end": end,
                        "owned_cell_refs": [entry["ref"] for entry in cells]}
    window_owned_refs(result)
    return result


def window_owned_refs(table_input: dict) -> set[str] | None:
    """Validate ownership metadata before constructing requests or reading replies."""
    window = table_input.get("window")
    if window is None:
        return None
    keys = {"revision", "chunk_id", "start", "end", "owned_cell_refs"}
    if (not isinstance(window, dict) or set(window) != keys
            or window["revision"] != WINDOW_REVISION
            or not isinstance(window["chunk_id"], str)
            or re.fullmatch(r"table-[0-9]{4,}(?:\.[12])+", window["chunk_id"]) is None
            or window["chunk_id"].split(".")[0] != table_input["table_id"]
            or type(window["start"]) is not int or type(window["end"]) is not int
            or not 0 <= window["start"] < window["end"]
            or window["end"] <= table_input["start"] or window["start"] >= table_input["end"]):
        raise ConfigurationError("Invalid table window metadata.")
    expected = [entry["ref"] for entry in _owned_cells(
        table_input["entries"], window["start"], window["end"])]
    if not expected or window["owned_cell_refs"] != expected or len(expected) != len(set(expected)):
        raise ConfigurationError("Table window cell ownership does not match its source range.")
    return set(expected)


def split_table_chunk(text: str, parent: DocumentChunk, *, structure=None) -> list[DocumentChunk]:
    """Split physical rows, or cells of one wide row; never split cell text.

    A binary split balances the number of owned cells, an output-complexity
    proxy. Input character limits do not prevent splitting a short, dense table.
    Each split strictly reduces owned cells; a single physical cell is terminal.
    """
    from .document_routing import routing_structure, table_input_for_chunk

    detected = routing_structure(text, "auto", structure)
    table_input = table_input_for_chunk(text, parent, detected)
    if table_input is None:
        raise ConfigurationError("Table subdivision requires a routed table chunk.")
    body = merge_spans(parent.body_segments or parent.segments)
    if len(body) != 1:
        raise ConfigurationError("Table subdivision requires contiguous source ownership.")
    start, end = body[0].start, body[0].end
    cells = _owned_cells(table_input["entries"], start, end)
    if len(cells) < 2:
        return []
    table = next(t for t in detected.tables if t.table_id == table_input["table_id"])

    def usable(point):
        if not start < point < end:
            return False
        if any(entry["start"] < point < entry["end"] for entry in cells):
            return False
        count = sum(entry["start"] < point for entry in cells)
        return 0 < count < len(cells)

    row_points = [row.start for row in table.rows if usable(row.start)]
    points = row_points or [entry["start"] for entry in cells if usable(entry["start"])]
    if not points:
        return []
    point = min(points, key=lambda pos: (abs(2 * sum(c["start"] < pos for c in cells) - len(cells)), pos))
    children = []
    for number, (left, right) in enumerate(((start, point), (point, end)), 1):
        spans = [SourceSpan(start=left, end=right)]
        chunk = DocumentChunk(chunk_id=f"{parent.chunk_id}.{number}", text=text[left:right],
                              segments=spans, body_segments=spans)
        child = enrich_chunk(text, chunk, detected, parent.context_policy or ContextOptions(mode="structure"))
        # Construction rejects any split cell or empty ownership, independently
        # of the boundary selection heuristic above.
        add_table_window(table_input, child)
        children.append(child)
    return children


def _owned_value_fields(task: TaskSpec | dict | None) -> dict[str, set[str]]:
    """Use declared observation roles, never infer arbitrary string semantics."""
    if task is None:
        return {}
    spec = task if isinstance(task, TaskSpec) else TaskSpec.model_validate(task)
    fields = {}
    for name, record in spec.record_types.items():
        values = {group.value_field for group in record.measurement_groups.values()}
        shared = set(record.identity_fields + record.condition_fields)
        for group in record.measurement_groups.values():
            shared.update([group.unit_field, *group.condition_fields])
        values.update(field for field, definition in record.fields.items()
                      if definition.type in {"integer", "number"} and field not in shared)
        if spec.input_materials is not None:
            values.add("value")
        fields[name] = values
    return fields


def filter_window_records(parsed: dict, table_input: dict, task: TaskSpec | dict | None = None) -> dict:
    """Quarantine foreign anchors; retain raw rejected records and original indices."""
    owned = window_owned_refs(table_input)
    if owned is None:
        return parsed
    value_fields = _owned_value_fields(task)
    records = parsed["records"]
    indices = parsed.get("record_indices", list(range(len(records))))
    if len(indices) != len(records) or any(type(i) is not int or i < 0 for i in indices):
        raise ValueError("Invalid original record indices")
    retained, retained_indices = [], []
    rejections = deepcopy(parsed.get("rejections", []))
    for index, record in zip(indices, records):
        foreign = sorted({selection["ref"] for selection in record["anchors"]
                          if selection["ref"] not in owned})
        observed = value_fields.get(record["record_type"], set())
        foreign += sorted({selection["ref"] for name, binding in record["fields"].items()
                           for selection in binding["sources"]
                           if selection.get("relation", binding.get("relation")) == "anchor" or name in observed
                           if selection["ref"] not in owned and selection["ref"] not in foreign})
        if foreign:
            rejections.append({"index": index, "raw": deepcopy(record), "errors": [{
                "loc": ["anchors"], "msg": "Record uses observation anchors outside this table window.",
                "type": "anchor_outside_window", "refs": foreign}]})
        else:
            retained.append(deepcopy(record))
            retained_indices.append(index)
    return {"records": retained, "record_indices": retained_indices, "rejections": rejections}
