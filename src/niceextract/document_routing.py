"""Route complete source tables and disjoint prose without rewriting the source."""

from __future__ import annotations

import re

from .contextual_chunking import coverage_report, enrich_chunk, merge_spans
from .errors import ConfigurationError
from .models import ContextOptions, DocumentChunk, SourceSpan
from .structure import build_structure, validate_structure


ROUTING_REVISION = "dev33-table-windows-1"


def routing_revision(structure):
    if any(not table.cells for table in structure.tables):
        return "table-grid-text-fallback-v1"
    return ROUTING_REVISION


def table_fallbacks(structure, table_mode):
    """Describe text-routed tables with original source coordinates and one-based pages."""
    if structure is None or table_mode != "auto":
        return []
    summaries = []
    for table in structure.tables:
        if table.cells:
            continue
        prefix = table.table_id + ":"
        reason = next((item[len(prefix):] for item in structure.diagnostics if item.startswith(prefix)),
                      "invalid_cell_grid")
        if prefix + "unclosed_html_table" in structure.diagnostics:
            # The opening offset is known; the parser conservatively owns the rest
            # of the document. Do not imply that EOF was a verified table boundary.
            reason = "unclosed_html_table_to_eof"
        page = table.page_idx + 1 if table.page_idx is not None else None
        if page is None and structure.pdf_source is not None:
            page = structure.pdf_source.page_for(table.span.start, table.span.end)
        summaries.append(dict(table_id=table.table_id, start=table.span.start, end=table.span.end,
                              page=page, reason=reason, route="text_review"))
    return summaries


def is_table_chunk(chunk: DocumentChunk) -> bool:
    return re.fullmatch(r"table-[0-9]{4,}(?:\.[12])*", chunk.chunk_id) is not None


def fallback_table_id(chunk_id: str) -> str | None:
    if chunk_id.startswith("fallback-"):
        return "table-" + chunk_id.partition(".")[0].removeprefix("fallback-")
    return None


def routing_structure(text: str, table_mode: str, structure=None):
    """Return the validated structure only when automatic table routing applies."""
    if table_mode not in {"auto", "text"}:
        raise ConfigurationError("table_mode must be 'auto' or 'text'.")
    if table_mode == "text":
        return None
    detected = structure if structure is not None else build_structure(text)
    validate_structure(text, detected)
    if not detected.tables:
        return None
    return detected


def table_input_for_chunk(text: str, chunk: DocumentChunk, structure=None) -> dict | None:
    """Build the A input from the original document, including supplied MinerU structure."""
    if not is_table_chunk(chunk):
        return None
    detected = routing_structure(text, "auto", structure)
    root_id = chunk.chunk_id.split(".")[0]
    index = int(root_id.split("-")[1]) - 1
    if detected is None or not 0 <= index < len(detected.tables):
        raise ConfigurationError("Table chunk does not identify a table in the current source.")
    table = detected.tables[index]
    body = merge_spans(chunk.body_segments or chunk.segments)
    window = chunk.chunk_id != root_id
    if not window and not any(span.start <= table.span.start and table.span.end <= span.end for span in body):
        raise ConfigurationError("Table chunk does not own the complete original table.")
    for span in body:
        before = text[span.start:min(span.end, table.span.start)]
        after = text[max(span.start, table.span.end):span.end]
        if before.strip() or after.strip():
            raise ConfigurationError("Table chunk contains unrelated prose in its owned source range.")
    from .table_routes import build_table_input
    table_input = build_table_input(text, table_id=table.table_id, structure=detected)
    indexed = {(entry["start"], entry["end"]) for entry in table_input["entries"]}
    for segment in chunk.context_segments:
        span = segment.span
        if segment.role in {"neighbor_before", "neighbor_after"} and (span.start, span.end) not in indexed:
            table_input["entries"].append({
                "ref": f"{segment.role}-{span.start}", "kind": segment.role,
                "quote": text[span.start:span.end], "start": span.start, "end": span.end,
            })
    # A supplied caption/footnote may itself point inside a different, damaged table.
    damaged = [t.span for t in detected.tables if not t.cells]
    if damaged:
        table_input["entries"] = [entry for entry in table_input["entries"] if not any(
            entry["start"] < span.end and span.start < entry["end"] for span in damaged)]
    if window:
        from .table_windows import add_table_window
        return add_table_window(table_input, chunk)
    return table_input


def plan_routed_chunks(text, task, generation, options, *, max_chars, table_rows_per_chunk,
                       context, structure) -> list[DocumentChunk]:
    """Keep each table atomic; use the existing planner for the remaining prose."""
    from .planning import fallback_text_spans, plan_chunks

    context = context or ContextOptions()
    parts = []

    def prose(start, end):
        if start == end:
            return
        if not text[start:end].strip():
            parts.append((None, [SourceSpan(start=start, end=end)]))
            return
        chunks = plan_chunks(text[start:end], task, generation, options, max_chars=max_chars,
                             table_rows_per_chunk=table_rows_per_chunk, table_mode="text")
        for chunk in chunks:
            parts.append((None, [SourceSpan(start=start + span.start, end=start + span.end)
                                 for span in chunk.segments]))

    cursor = 0
    for table in structure.tables:
        prose(cursor, table.span.start)
        if table.cells:
            parts.append((table.table_id, [table.span]))
        else:
            spans = fallback_text_spans(text, table.span, max_chars)
            root_id = table.table_id.replace("table-", "fallback-", 1)
            for index, span in enumerate(spans, 1):
                key = root_id if len(spans) == 1 else f"{root_id}.{index}"
                parts.append((key, [span]))
        cursor = table.span.end
    prose(cursor, len(text))

    # Whitespace belongs to a neighboring owned range, never to an extra model call.
    packed, leading = [], []
    for key, spans in parts:
        if not any(text[span.start:span.end].strip() for span in spans):
            if packed:
                previous_key, previous_spans = packed[-1]
                packed[-1] = (previous_key, merge_spans([*previous_spans, *spans]))
            else:
                leading.extend(spans)
            continue
        packed.append((key, merge_spans([*leading, *spans])))
        leading = []

    result = []
    prose_index = 0
    for key, spans in packed:
        if key is None:
            prose_index += 1
            chunk_id = f"prose-{prose_index:04d}"
            policy = context
        elif key.startswith("fallback-"):
            # Isolate the original text. Adjacent tables supply no headers or evidence.
            chunk_id = key
            policy = ContextOptions()
        else:
            chunk_id = key
            # These are the same mandatory heading/caption/footnote sources as A's input.
            policy = (context if task.statement_protocol == "source-v2" and context.mode == "neighbors"
                      else ContextOptions(mode="structure"))
        base = DocumentChunk(chunk_id=chunk_id, text="".join(text[s.start:s.end] for s in spans),
                             segments=spans, body_segments=spans)
        chunk = enrich_chunk(text, base, structure, policy)
        if key is None and any(
                segment.start < table.span.end and table.span.start < segment.end
                for segment in chunk.segments for table in structure.tables):
            raise ConfigurationError("Prose routing leaked a table source range.")
        result.append(chunk)
    coverage_report(text, result, max_chars=max_chars)
    return result
