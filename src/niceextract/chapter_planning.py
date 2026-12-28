"""Plan Markdown reading with the entire original chapter visible to every answer."""

from __future__ import annotations

from bisect import bisect_right
from math import ceil
import re
from typing import Literal

from .contextual_chunking import _table_bodies
from .errors import ConfigurationError
from .models import ContractModel, DocumentChunk, SourceSpan
from .planning import estimate_output_tokens
from .structure import _fenced_blocks, build_structure
from .task_input import compile_task


class ChapterJob(ContractModel):
    chunk: DocumentChunk
    chapter_id: str
    title: str
    start: int
    end: int
    headings: list[dict]
    status: Literal["ready", "context_overflow"]
    batch_index: int
    batch_count: int
    owned_start: int
    owned_end: int
    first_line: int
    last_line: int
    table_rows: list[dict[str, int]]
    columns: list[str]
    instruction: str
    estimated_input_tokens: int
    estimated_output_tokens: int
    diagnostics: list[str]

    def owns(self, start: int, end: int) -> bool:
        """Check an absolute value anchor. Its supporting evidence can be elsewhere."""
        return any(s.start <= start < end <= s.end for s in self.chunk.body_segments)

    def to_dict(self) -> dict:
        return {"chunk_id": self.chunk.chunk_id, **self.model_dump(exclude={"chunk"})}


_NUMBER = re.compile(r"^(\d{1,3}(?:[.．]\d{1,3})*)(?:[.．、:：)）](?!\d)|\s|(?=[\u3400-\u9fff])|$)")
_CHINESE = re.compile(r"^第\s*([零一二三四五六七八九十百〇两\d]+)\s*([章节])")
_BACK = re.compile(r"^(?:references|appendix|acknowledg[e]?ments|supplementary material)\b|^(?:参考文献|附录|致谢)", re.I)
_FRONT = re.compile(r"^(?:abstract|summary|keywords?|article\s*info)\b|^(?:摘要|关键词)", re.I)


def _heading(source, heading):
    # Parse a label only for navigation. Never rewrite the actual Markdown.
    span = heading.span
    title = re.sub(r"^#{1,6}\s*", "", source[span.start:span.end].strip().splitlines()[0])
    label = re.sub(r"</?(?:sub|sup)>", "", title, flags=re.I).strip()
    number = ""
    if match := _NUMBER.match(label):
        number = match[1].replace("．", ".")
    elif match := _CHINESE.match(label):
        number = match[1] if match[2] == "章" else "." + match[1]
    return dict(start=span.start, end=span.end, title=title, number=number,
                markdown_level=heading.level, level=heading.level)


def _infer_missing_numbers(entries):
    """Mark a single plausible peer in a one-number gap, preserving source labels."""
    previous = 0
    candidates = []
    for index, item in enumerate(entries):
        number = item["number"]
        if not number:
            if index and item["title"] and not _FRONT.match(item["title"]) and not _BACK.match(item["title"]):
                candidates.append(item)
            continue
        # A numbered child confirms that the preceding text is still part of
        # its parent. Only consider peers after that child for a missing root.
        if number.isdecimal():
            peers = [c for c in candidates if c["markdown_level"] == item["markdown_level"]]
            if previous is not None and int(number) == previous + 2 and len(peers) == 1:
                peers[0]["inferred_number"] = str(previous + 1)
            previous = int(number)
        elif not number.startswith(f"{previous}."):
            previous = None
        candidates = []


def _chapters(source, headings):
    """Resolve flattened numbered headings without trusting the number of hashes."""
    entries = [_heading(source, h) for h in headings]
    _infer_missing_numbers(entries)
    numbered = any(h["number"] for h in entries)
    root = min((h["markdown_level"] for h in entries), default=1)
    if not numbered and sum(h["markdown_level"] == root for h in entries) == 1:
        # A document title followed by several peer sections.
        sub = [h["markdown_level"] for h in entries if h["markdown_level"] > root]
        if sub and sub.count(min(sub)) > 1 and entries[0]["markdown_level"] == root:
            root = min(sub)
    start, current, diagnostics = 0, [], []
    major = None
    for item in entries:
        number = item.get("inferred_number", item["number"])
        top = number.partition(".")[0]
        issues = ["inferred_chapter_boundary"] if "inferred_number" in item else []
        if number:
            item["level"] = 1 + number.count(".")
            boundary = bool(top and top != major)
            if boundary and item["level"] > 1:
                issues.append("missing_parent_heading")
            if top and top == major and item["level"] == 1:
                issues.append("ambiguous_repeated_chapter_number")
                item["level"] = 2
            if top:
                major = top
        elif numbered:
            boundary = bool(major and _BACK.match(item["title"]))
            if boundary:
                major = None
            elif major:
                item["level"] = max(2, item["level"])
                issues.append("unnumbered_subheading")
        else:
            boundary = item["markdown_level"] == root
        if not item["title"]:
            boundary = False
            issues.append("empty_heading")
        if boundary and source[start:item["start"]].strip():
            yield start, item["start"], current, diagnostics
            start, current, diagnostics = item["start"], [], []
        diagnostics.extend(issues)
        current.append(item)
    yield start, len(source), current, diagnostics if current else ["no_heading"]


def _units(source, start, end, headings, tables, fences, task, *, separate_tables=False):
    """Return contiguous answer units. Keep paragraphs and connected rowspans whole."""
    cuts = {start, end, *(h["start"] for h in headings)}
    cuts.update(m.end() for m in re.compile(r"\r?\n[ \t]*\r?\n").finditer(source, start, end))
    table_costs = {}
    excluded = set()
    record_cost = estimate_output_tokens("1", task) - 16
    for table in tables:
        cuts = {p for p in cuts if not table.span.start < p < table.span.end}
        if separate_tables:
            cuts.update((table.span.start, table.span.end))
            excluded.add((table.span.start, table.span.end))
            continue
        # A header belongs with the first data group. Later groups can still
        # cite it, as every request includes every character in the chapter.
        for (row,) in _table_bodies(table, end - start, 1):
            cuts.update((row.start, row.end))
            cells = sum(row.start <= cell.span.start < row.end and not cell.is_header
                        and cell.span.start < cell.span.end for cell in table.cells)
            table_costs[row.start] = cells * record_cost
    for fence in fences:
        cuts = {p for p in cuts if not fence.start < p < fence.end}
    ordered = sorted(cuts)
    heading_ends = {h["start"]: h["end"] for h in headings}
    units = []
    cursor = start
    for left, right in zip(ordered, ordered[1:]):
        if (left, right) in excluded or not source[heading_ends.get(left, left):right].strip():
            continue  # Keep heading and leading whitespace with the next unit.
        body = source[left:right] if excluded else source[cursor:right]
        cost = max(estimate_output_tokens(body, task), table_costs.get(left, 0))
        units.append((cursor, right, cost))
        cursor = right
    if not units:
        return [(start, end, 1 if excluded else estimate_output_tokens(source[start:end], task))]
    # Trailing whitespace or an isolated final heading still has an owner.
    units[-1] = (units[-1][0], end, units[-1][2])
    return units


def _groups(columns, field_groups):
    """Keep explicitly related columns together, defaulting to dotted siblings."""
    if field_groups is not None and not isinstance(field_groups, list):
        raise ConfigurationError("Field groups must be a list.")
    assigned = {}
    for index, group in enumerate(field_groups or []):
        if not isinstance(group, list) or not group:
            raise ConfigurationError("Each field group must be a nonempty list.")
        for name in group:
            if name not in columns or name in assigned:
                raise ConfigurationError("Field groups must reference distinct declared columns.")
            assigned[name] = index
    groups = {}
    for name in columns:
        parent = name.rpartition(".")[0]
        key = assigned.get(name, ("parent", parent) if parent else ("column", name))
        groups.setdefault(key, []).append(name)
    return list(groups.values())


def _table_rows(tables, start, end):
    """Count physical rows, including headers, even when all HTML shares a line."""
    ranges = []
    for ordinal, table in enumerate(tables, 1):
        if table.span.start >= end or table.span.end <= start:
            continue
        rows = [i for i, row in enumerate(table.rows, 1) if start <= row.start and row.end <= end]
        if rows:
            ranges.append(dict(table=ordinal, first=rows[0], last=rows[-1]))
    return ranges


def _batches(units, columns, groups, limit):
    start, cost = units[0][0], 0
    for left, right, weight in units:
        if cost and cost + weight > limit:
            yield start, left, columns, cost
            start, cost = left, 0
        if weight > limit and len(groups) > 1:
            # A single dense paragraph or row group. Only the output fields
            # vary; the same evidence, units and conditions remain available.
            size = max(1, len(columns) * limit // weight)
            batch = []
            for group in groups:
                if batch and len(batch) + len(group) > size:
                    yield left, right, batch, ceil(weight * len(batch) / len(columns))
                    batch = []
                batch.extend(group)
            yield left, right, batch, ceil(weight * len(batch) / len(columns))
            start = right
        else:
            cost += weight
    if cost:
        yield start, units[-1][1], columns, cost


def plan_chapters(source: str, *, columns: list[str], strategy: str, context_tokens: int,
                  output_tokens: int, prompt_tokens: int,
                  field_groups: list[list[str]] | None = None,
                  separate_tables: bool = False) -> list[ChapterJob]:
    """Plan one answer or disjoint output batches over identical chapter inputs.

    Input size uses a UTF-8 byte heuristic plus caller-supplied prompt overhead.
    Reserve the complete output allowance, including for indivisible records.
    Neither estimate guarantees a provider will accept or finish a request.
    """
    if strategy not in ("chapter", "chapter-batch"):
        raise ConfigurationError("Choose chapter or chapter-batch.")
    if not isinstance(source, str) or not source.strip():
        raise ConfigurationError("Chapter reading needs nonempty Markdown.")
    if (any(type(n) is not int or n <= 0 for n in (context_tokens, output_tokens))
            or type(prompt_tokens) is not int or prompt_tokens < 0):
        raise ConfigurationError("Invalid chapter token limits.")
    if (not isinstance(columns, list) or not columns or not all(isinstance(c, str) and c.strip() for c in columns)
            or len(set(columns)) != len(columns)):
        raise ConfigurationError("Chapter columns must be distinct nonempty names.")
    groups = _groups(columns, field_groups)
    task = compile_task(columns=columns)
    structure = build_structure(source)
    fences = _fenced_blocks(source)
    jobs = []
    limit = max(1, output_tokens * 7 // 10)
    for serial, (start, end, headings, notes) in enumerate(_chapters(source, structure.headings), 1):
        chapter_id = f"chapter-{serial:04d}"
        text = source[start:end]
        lines = [0, *(m.end() for m in re.finditer(r"\r\n|\r|\n", text))]
        tables = [t for t in structure.tables if start <= t.span.start and t.span.end <= end]
        if any(not t.cells for t in tables):
            notes.append("damaged_table_grid")
        units = _units(source, start, end, headings, tables, fences, task, separate_tables=separate_tables)
        estimated = prompt_tokens + ceil(len(text.encode("utf-8")) / 3)
        overflow = estimated + output_tokens > context_tokens
        batches = [(start, end, columns, sum(u[2] for u in units))]
        if strategy == "chapter-batch" and not overflow:
            batches = list(_batches(units, columns, groups, limit))
        for index, (left, right, fields, weight) in enumerate(batches, 1):
            diagnostics = list(dict.fromkeys(notes))
            first_line = bisect_right(lines, left - start)
            last_line = bisect_right(lines, right - start - 1)
            table_rows = [] if separate_tables else _table_rows(tables, left, right)
            instruction = (
                f"Read the entire chapter. Report only observations with value anchors in chapter lines "
                f"{first_line}–{last_line} (1-based), Unicode offsets [{left-start}, {right-start}) "
                "from the start of this chapter. Use the rest as context, including headers, captions and "
                "footnotes. Keep each observation complete, with its owner, unit, conditions and evidence."
            )
            if table_rows and len(batches) > 1:
                instruction += (
                    " Within tables, report only these rows (1-based table order in this chapter, "
                    "count every physical row including headers, one per HTML <tr>, excluding Markdown separators): "
                    + ", ".join(f"table {r['table']} rows {r['first']}–{r['last']}" for r in table_rows) + "."
                )
            if fields != columns:
                positions = [columns.index(c) + 1 for c in fields]
                instruction += f" Return only target fields at 1-based positions {positions} in the original list."
                diagnostics.append("field_group_output_estimate")
                if not field_groups:
                    diagnostics.append("field_relationships_unverified")
            if weight > limit:
                diagnostics.append("output_pressure")
            chunk = DocumentChunk(chunk_id=f"{chapter_id}.{index:04d}", text=text,
                                  segments=[SourceSpan(start=start, end=end)],
                                  body_segments=[SourceSpan(start=left, end=right)])
            jobs.append(ChapterJob(chunk=chunk, chapter_id=chapter_id, title=headings[0]["title"] if headings else "",
                                   start=start, end=end, headings=headings, diagnostics=diagnostics,
                                   status="context_overflow" if overflow else "ready",
                                   estimated_input_tokens=estimated, estimated_output_tokens=weight,
                                   owned_start=left, owned_end=right, first_line=first_line, last_line=last_line,
                                   table_rows=table_rows,
                                   batch_index=index, batch_count=len(batches), columns=fields, instruction=instruction))
    return jobs
