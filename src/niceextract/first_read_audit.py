"""Source-level accounting for the first pass. A mention is never an accepted fact."""

from collections import Counter, defaultdict
import re

from .contextual_chunking import merge_spans
from .json_validation import digest
from .models import SourceSpan
from .observation_ledger import table_record_id
from .structure import caption_quotes
from .table_attribution import attach_label_pairs, split_note, supports_attribution
from .table_panels import PanelLayout, starts_with_reading
from .value_location import value_occurrences


def _locations(text, value, spans):
    positions = {(p["start"], p["end"]) for start, end in spans
                 for p in value_occurrences(text, value, start, end)}
    # One ambiguous quote cannot account for two cells.
    if len(positions) == 1:
        left, right = positions.pop()
        return {"start": left, "end": right}
    return None


def _caption_context(text, table, entries):
    """Only a printed caption or an adjacent numbered title shown to this request."""
    for part in caption_quotes(text, table):
        for e in entries:
            if e["kind"] not in ("caption", "neighbor_before"):
                continue
            if not (e["start"] <= part["start"] < part["end"] <= e["end"]
                    and text[e["start"]:e["end"]] == e["quote"]):
                continue
            # Prose mentioning the table number is not itself its title.
            explicit = e["kind"] == "caption"
            if not explicit and not re.match(
                    r"^\s*(?i:table|表)\s*\d+(?:\s*[:：.．–—-]|\s+[A-Z\u3400-\u9fff])", part["quote"]):
                continue
            yield {**part, "kind": "caption", "ref": e["ref"],
                   "certainty": "explicit" if explicit else "possible"}
            break


def _table_context(layout, captions, candidate, location):
    """Keep geometry separate from what the reader actually quoted."""
    parts = candidate["resolved_fields"]
    values = {s["ref"] for s in parts.get("value", []) if s["kind"] == "cell"
              and s["selected_start"] <= location["start"] < location["end"] <= s["selected_end"]}
    if len(values) != 1:
        return {}
    cell = layout.cells.get(next(iter(values)))
    if not cell or cell["row"] in layout.headers_at:
        return {}
    owners = [layout.cells[s["ref"]] for s in parts.get("entity", []) if s["ref"] in layout.cells]
    if len(owners) == 1 and owners[0] in layout.headers(cell):
        # Transposed table. Locate the row title in this block only.
        _, left = layout.panel(cell)
        labels = [s for s in layout.rows[cell["row"]] if s["column"] < cell["column"]
                  and (s["column"] == left or s["column"] in layout.labels)
                  and layout.same_panel(s, cell) and not starts_with_reading(s["quote"])]
        headings = [{**s, "certainty": "explicit" if s["column"] in layout.labels else "possible"}
                    for s in labels]
    else:
        headings = [{**s, "certainty": "possible" if s["row"] in layout.possible else "explicit"}
                    for s in layout.headers(cell) if s["quote"].strip()]
    if headings or captions:
        return {"table_context": {"headers": headings, "captions": captions}}
    return {}


def supports_candidate_digests(version):
    """The original dev9–12 reports lack prose digests and local table context."""
    return version not in {f"0.1.0a6.dev{n}" for n in range(9, 13)}


def _records(text, result, structure, receipts):
    legacy = not supports_candidate_digests(result.package_version)
    for candidate in result.candidates:
        value = candidate.fields.get("value")
        spans = []
        if value and value.evidence.status == "matched":
            spans = [(s.start, s.end) for s in value.evidence.matches]
        location = _locations(text, value.value, spans) if value else None
        yield {"id": candidate.candidate_id, "type": candidate.record_type, "origin": candidate.chunk_ids,
               "value_span": location, "review": candidate.needs_review or location is None,
               **({} if legacy else {"candidate_sha256": digest(candidate.model_dump(mode="json"))})}
    observed = {r["chunk_id"] for r in receipts if r["status"] == "observed" and "code" not in r}
    grids = {t.table_id: t for t in structure.tables if t.cells}
    # Earlier audit digests contain no local context and must stay replayable.
    for table in result.table_results:
        layout = None
        records = []
        notes = {}
        grid = grids.get(table.table_id)
        if (not legacy and grid and table.chunk_id in observed and table.candidates
                and table.status in {"checked", "issues_found"}):
            entries = table.evidence["table_input"]["entries"]
            layout = PanelLayout.from_table(text, grid)
            captions = list(_caption_context(text, grid, entries))
            if supports_attribution(result.package_version):
                notes = {e["ref"]: e for e in entries if e["kind"] in {"footnote", "neighbor_after"}}
        for index, candidate in enumerate(table.candidates):
            anchors = candidate["resolved_anchors"]
            spans = [(s["selected_start"], s["selected_end"])
                     for s in candidate["resolved_fields"].get("value", [])
                     if s["kind"] == "cell"]
            location = _locations(text, candidate["values"].get("value"), spans)
            if location and not any(a["selected_start"] <= location["start"] and
                                    location["end"] <= a["selected_end"] for a in anchors):
                location = None
            context = _table_context(layout, captions, candidate, location) if layout and location else {}
            if layout and location:
                context["panels"] = {
                    c["ref"]: list(layout.panel(layout.cells[c["ref"]]))
                    for parts in candidate["resolved_fields"].values() for c in parts if c["ref"] in layout.cells
                }
            key = digest(candidate["original_records"])
            if notes and location and (parts := split_note(candidate, notes)):
                context["split_note"] = parts
            records.append({"id": table_record_id(table.chunk_id, index), "type": candidate["record_type"],
                            "origin": [table.chunk_id], "value_span": location, "table_record_hash": key,
                            "review": bool(candidate["issues"]) or location is None, **context})
        if layout and supports_attribution(result.package_version):
            attach_label_pairs(layout, table.candidates, records)
        yield from records


def _cells(text, structure, records, plan, receipts):
    sources = [(r["value_span"], r["id"]) for r in records if r["value_span"]]
    failures = {r["chunk_id"] for r in receipts if "code" in r or r["status"] == "partial_format_error"}
    skipped = {r["chunk_id"] for r in receipts if r["status"] == "skipped_by_focus"}
    possible = {(scope["table_id"], row) for job in plan["jobs"] if (scope := job.get("table_scope"))
                for row in scope["possible_header_rows"]}
    for table in structure.tables:
        if not table.cells:
            yield {"table_id": table.table_id, "span": table.span.model_dump(), "status": "damaged_grid"}
        for c in table.cells:
            start, end = c.span.start, c.span.end
            jobs = [job["chunk_id"] for job in plan["jobs"]
                    if any(s["start"] <= start and end <= s["end"] for s in job["body"])]
            candidates = [key for span, key in sources if start <= span["start"] < span["end"] <= end]
            literal = text[start:end].strip()
            if c.is_header or c.row in table.header_rows:
                status = "header"
            elif not literal:
                status = "blank"
            elif jobs and skipped.issuperset(jobs):
                status = "skipped_by_focus"
            elif not jobs or failures.intersection(jobs) or skipped.intersection(jobs):
                status = "incomplete"
            elif candidates:
                status = "value_mentioned"
            elif literal.casefold() in {"not applicable", "不适用"}:
                status = "explicit_not_applicable"
            else:
                status = "needs_check"
            # N/A and dashes have several possible meanings. Keep them open for review.
            maybe_heading = (table.table_id, c.row) in possible or (not table.header_rows and c.row == 0)
            role = ("row_label" if c.column in table.row_header_columns else
                    "possible_header" if maybe_heading else
                    "contains_number" if re.search(r"\d", literal) else "text")
            yield {"table_id": table.table_id, "cell_id": c.cell_id, "row": c.row, "column": c.column,
                   "rowspan": c.rowspan, "colspan": c.colspan, "span": c.span.model_dump(),
                   "status": status, "content_hint": role if status not in ("blank", "header") else status,
                   "jobs": jobs, "candidate_ids": candidates}


def _coverage(text, plan, receipts):
    """Whole-source coverage is the union, never the sum of overlapping field assignments."""
    receipts_by_id = {r["chunk_id"]: r for r in receipts}
    processed, uncertain = [], []
    for job in plan["jobs"]:
        receipt = receipts_by_id[job["chunk_id"]]
        if "code" not in receipt and receipt["status"] not in ("skipped_by_focus", "header_only"):
            processed.extend(SourceSpan(**s) for s in job["body"])
        if receipt["status"] != "observed" or receipt.get("deferred"):
            reason = receipt.get("code") or receipt.get("check_reason") or receipt["status"]
            if reason == "observed":
                reason = "deferred_records"
            body = "\n".join(text[s["start"]:s["end"]] for s in job["body"])
            hints = [name for name in job["columns"] if name.casefold() in body.casefold()]
            uncertain.append({"chunk_id": job["chunk_id"], "body": job["body"], "columns": job["columns"],
                              "reason": reason, "literal_field_hints": hints,
                              "has_numeric_text": bool(re.search(r"\d", body))})
    return {"processed_body_characters": sum(s.end - s.start for s in merge_spans(processed)),
            "planned_body_characters": plan["coverage"]["covered_characters"], "unresolved": uncertain}


def audit_pass(text, structure, result, plan, receipts):
    records = list(_records(text, result, structure, receipts))
    cells = list(_cells(text, structure, records, plan, receipts))
    coverage = _coverage(text, plan, receipts)
    cross_batch = []
    for receipt in receipts:
        for item in receipt.get("deferred", []):
            if not item.get("owners"):
                continue
            matching = [r["id"] for r in records if r["type"] == item["record_type"]
                        and r["value_span"] == item["value_span"]
                        and set(item["owners"]).intersection(r["origin"])]
            cross_batch.append({**item, "reported_in": receipt["chunk_id"],
                                "owner_mentions": matching,
                                "status": "compare_scope" if matching else "missing_in_owner"})
    review = bool(coverage["unresolved"] or result.table_fallbacks or any(r["review"] for r in records) or
                  any(c["status"] in {"damaged_grid", "incomplete", "needs_check"} for c in cells))
    return {"stage": "initial", "semantic_verification": "not_run", "strategy": plan["strategy"],
            **({"table_data_rows": plan["table_data_rows"]} if "table_data_rows" in plan else {}),
            "table_policy": plan.get("table_policy", "native"), "plan_sha256": digest(plan),
            "coverage": coverage, "requires_review": review,
            "view": plan["view"], "source_sha256": plan["source_sha256"], "task_sha256": plan["task_sha256"],
            "jobs": receipts, "records": records, "cells": cells, "cross_batch": cross_batch,
            "evidence_sha256": digest([receipts, records, cells]),
            "structure_diagnostics": structure.diagnostics,
            "job_statuses": dict(Counter(r["status"] for r in receipts)),
            "cell_statuses": dict(Counter(c["status"] for c in cells)),
            "table_fallbacks": [t["table_id"] for t in result.table_fallbacks],
            "deferred_count": sum(len(r.get("deferred", [])) for r in receipts),
            "usage": result.run.usage, "cost": None, "elapsed_seconds": result.run.elapsed_seconds}


def compare_views(audits):
    """Index independent mentions. Never merge distinct record types, owners or experiments."""
    if not audits or len({(a["task_sha256"], a["source_sha256"], a["strategy"], a.get("table_policy", "native"),
                           a.get("table_data_rows"))
                          for a in audits}) != 1:
        raise ValueError("View comparison requires one task, source, strategy and table policy.")
    if len({a["view"] for a in audits}) != len(audits):
        raise ValueError("Repeated views are separate trials.")
    mentions = defaultdict(list)
    unlocated = []
    for audit in audits:
        for record in audit["records"]:
            ref = {"view": audit["view"], "candidate_id": record["id"], "review": record["review"]}
            span = record["value_span"]
            if span:
                mentions[(record["type"], span["start"], span["end"])].append(ref)
            else:
                unlocated.append(ref)
    by_view = {a["view"]: set() for a in audits}
    for key, refs in mentions.items():
        for ref in refs:
            by_view[ref["view"]].add(key)
    independent = set().union(*(keys for view, keys in by_view.items() if view != "direct"))
    counts = {"by_view": {view: len(keys) for view, keys in by_view.items()},
              "union": len(mentions), "combined_specialist_views": len(independent)}
    if "direct" in by_view and len(by_view) > 1:
        counts.update(direct_only=len(by_view["direct"] - independent),
                      specialist_only=len(independent - by_view["direct"]),
                      overlap=len(independent & by_view["direct"]))
    return {"semantic_verification": "not_run", "unlocated": unlocated, "distinct_mentions": counts,
            "mentions": [{"type": field, "start": start, "end": end, "references": refs}
                         for (field, start, end), refs in mentions.items()]}
