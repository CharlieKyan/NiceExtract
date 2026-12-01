"""Bind unmodified MinerU Markdown to physically corroborated PDF pages."""

from collections import defaultdict

from .documents import Document
from .models import PdfPageSpan, PdfSource
from .structure import build_structure, _unique_span


def _physical_block_text(block):
    """Read pre-merge spans. Ignore bitmaps, inferred descriptions and moved lines."""
    if not isinstance(block, dict) or block.get("cross_page") or block.get("lines_deleted"):
        return
    for child in block.get("blocks", []):
        yield from _physical_block_text(child)
    lines = []
    for line in block.get("lines", []):
        fragments = []
        for span in line.get("spans", []):
            if span.get("cross_page"):
                return
            if span.get("type") == "table":
                html = span.get("html")
                if isinstance(html, str) and html.strip():
                    yield html
            elif span.get("type") in {"text", "inline_equation", "interline_equation"}:
                content = span.get("content")
                if isinstance(content, str) and content.strip():
                    fragments.append(content)
        if fragments:
            lines.append(fragments)
    # Match only a complete physical block against a complete exported item.
    # Different renderers join literal text runs with or without a space.
    parts = [part for line in lines for part in line]
    if parts:
        yield "".join(parts).strip()
        yield " ".join(part.strip() for part in parts)


def _exported_quotes(item):
    kind = item.get("type")
    if kind in {"text", "equation"}:
        yield item.get("text")
    elif kind in {"table", "image", "chart"}:
        if kind == "table":
            yield item.get("table_body")
        for field in (f"{kind}_caption", f"{kind}_footnote"):
            values = item.get(field, [])
            if isinstance(values, list):
                yield from values


def _page_locations(text, content, pages):
    physical = defaultdict(set)
    for page in pages:
        for block in page.get("preproc_blocks", []):
            for quote in _physical_block_text(block):
                physical[quote].add(page["page_idx"])
    exported = defaultdict(set)
    for item in content:
        index = item.get("page_idx")
        if type(index) is not int or not 0 <= index < len(pages):
            raise ValueError("MinerU content must identify an existing PDF page.")
        for quote in _exported_quotes(item):
            if isinstance(quote, str) and quote.strip():
                exported[quote].add(index)

    located = []
    for quote, indexes in exported.items():
        # A merged table may carry the first page's index for rows on later pages.
        # Require the entire body in the physical, pre-merge layout as well.
        physical_quote = quote
        if quote.startswith("$$") and quote.endswith("$$") and quote not in physical:
            physical_quote = quote[2:-2].strip()
        if len(indexes) != 1 or physical.get(physical_quote) != indexes:
            continue
        span = _unique_span(text, quote)
        if span is not None:
            located.append(PdfPageSpan(start=span.start, end=span.end, page=next(iter(indexes)) + 1))

    # Exports occasionally nest a caption literal in another block. Never
    # resolve intersecting claims for different pages by preferring one.
    group = []
    group_end = 0
    for interval in sorted(located, key=lambda item: (item.start, item.end)):
        if group and interval.start >= group_end:
            if all(item.page == group[0].page for item in group):
                yield PdfPageSpan(start=group[0].start, end=group_end, page=group[0].page)
            group = []
        group.append(interval)
        group_end = max(group_end, interval.end)
    if group and all(item.page == group[0].page for item in group):
        yield PdfPageSpan(start=group[0].start, end=group_end, page=group[0].page)


def document_from_mineru(text: str, *, source_name: str, pdf_sha256: str,
                         content: list[dict], middle: dict) -> Document:
    """Keep Markdown anchors exact; omit page claims lacking physical support."""
    structure = build_structure(text, mineru_content=content)
    pages = middle.get("pdf_info")
    if not isinstance(pages, list) or not pages or any(
        not isinstance(page, dict) or type(page.get("page_idx")) is not int or page["page_idx"] != i
        for i, page in enumerate(pages)
    ):
        raise ValueError("MinerU middle JSON must identify contiguous PDF pages.")
    structure.pdf_source = pdf_source = PdfSource(
        sha256=pdf_sha256, page_count=len(pages), locations=list(_page_locations(text, content, pages)),
    )
    for table in structure.tables:
        if table.page_idx is None:
            continue
        # Table spans may include a trailing newline outside the HTML literal.
        end = table.span.start + len(text[table.span.start:table.span.end].rstrip())
        if pdf_source.page_for(table.span.start, end) != table.page_idx + 1:
            table.page_idx = None
            table.bbox = None
    return Document.from_text(text, source_name=source_name, representation="text/markdown",
                              representation_version=f"mineru-3.4.4:{pdf_sha256}", structure=structure)
