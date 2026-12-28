"""Re-read physical evidence in a frozen dataset without rewriting model responses."""

from collections import defaultdict
import re

from .dataset_citation import check_reading, reading_sentence
from .dataset_experiment_settings import _EXCEPTION
from .dataset_resolution_table import valid_measurement_cell
from .dataset_subject_identity import _span, verified_value_occurrences
from .dataset_table_notes import _heading_mark
from .verification_sources import touches_unread


def setting_sentence(obs, source, rules, blocked):
    """A missing participant can be left blank for a supported setting, never guessed."""
    if (obs.get("entity") or obs.get("source_kind") != "prose"
            or obs["field"] not in rules.get("shared", ())
            or obs.get("formal_reason") != "withheld" or not obs.get("filing_suppressed")
            or obs.get("measurement_use") not in ("process_setting", "unspecified")
            or obs.get("statement_basis") == "inferred" or obs.get("row_relations")
            or obs.get("target_match") != "supported" or (obs.get("fit") or {}).get("status") != "supported"
            or obs.get("citation_status") != "located" or obs.get("field_type_status") != "compatible"
            or obs.get("statistic_kind") not in (None, "value", "point", "range")):
        return None
    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1:
        return None
    start, end = hits[0]
    clause = reading_sentence(source, {"start": start, "end": end})
    if not clause or _EXCEPTION.search(clause["quote"]) or touches_unread(clause, blocked):
        return None
    # An archived type match alone does not distinguish a reported setting
    # from a recommendation, a model assumption, or a value in a reference.
    if obs.get("measurement_use") != "process_setting" and not re.search(
            r"\b(?:was|were)\s+(?:fed|pumped|tested|carried out|performed|conducted|operated)\b"
            r"|在[^。]{1,80}(?:进行|测试|运行)", clause["quote"], re.I):
        return None
    return clause


def _selections(grid, obs, note):
    """Reconstruct the same selections, extending only the cited marked note."""
    selections = defaultdict(list)
    for ref in obs["source_evidence"]:
        span = _span(grid.source, {**(ref.get("span") or {}), "quote": ref.get("quote")})
        if not span:
            return None
        cell = grid.cells.get(ref.get("ref"))
        if cell:
            item = {**cell.model_dump(), "ref": cell.cell_id, "selected_start": span["start"],
                    "selected_end": span["end"], "selected_quote": span["quote"]}
        elif (ref.get("fields") == ["conditions"]
              and note["selected_start"] <= span["start"] < span["end"] <= note["selected_end"]):
            item = {**note, "ref": ref.get("ref")}
        else:
            return None
        for name in ref["fields"]:
            if item not in selections[name]:
                selections[name].append(item)
    if not any(c.get("kind") == "footnote" for c in selections["conditions"]):
        return None
    return {"scope": "individual", "resolved_fields": selections, "fields": {"conditions": {"relation": "context"}}}


def complete_note(grid, obs, blocked):
    """A unique marker can repair a truncated note, never a different row or field."""
    old = obs.get("table_context") or {}
    if (old.get("gap") or old.get("qualifier_gap") != "qualifier_scope_unconfirmed"
            or old.get("scope") != "individual" or old.get("axis") not in ("row", "column")
            or obs.get("formal_reason") != "value_evidence_missing" or obs.get("filing_suppressed")
            or obs.get("statement_basis") != "reported" or obs.get("field_type_status") != "compatible"
            or obs.get("target_match") not in ("supported", "unknown")
            or any((obs.get(k) or {}).get("label") != obs.get("entity") for k in ("direct", "target"))):
        return None
    owner = grid.cells.get((old.get("owner") or {}).get("ref"))
    headers = old.get("headers", [])
    labels = {m[0] for h in headers if (m := _heading_mark(h["quote"].strip()))}
    if not owner or len(labels) != 1 or obs.get("source_property") not in {h["quote"] for h in headers}:
        return None
    table = grid.tables[owner.cell_id.split("-r")[0]]
    span = grid._shared_notes(table, owner, old["axis"]).get(labels.pop())
    if not span:
        return None
    left, right = span
    note = {"kind": "footnote", "selected_start": left, "selected_end": right,
            "selected_quote": grid.source[left:right]}
    record = _selections(grid, obs, note)
    if not record:
        return None
    path = grid.path(obs, record, table.table_id)
    if (not path.get("condition_context") or not path.get("note_marker_offsets")
            or path.get("owner") != old.get("owner") or path.get("value") != old.get("value")
            or path.get("headers") != headers or touches_unread(path, blocked)):
        return None
    # A heading marker cannot supply a missing measurement time, temperature
    # or other numeric qualifier that was never printed in the cited region.
    numbers = re.compile(r"\d+(?:\.\d+)?")
    printed = " ".join(r["quote"] for r in [*path["headers"], *path["condition_context"]])
    if set(numbers.findall(obs.get("conditions") or "")) - set(numbers.findall(printed)):
        return None
    proposal = {**obs, "table_context": path}
    if (not valid_measurement_cell(grid.source, proposal)
            or check_reading(grid.source, proposal, allow_search=False)["citation_status"] != "located"):
        return None
    return path


def _ordered_alias(label, notes, conditions, source, blocked):
    """Only resolve a printed abbreviation when both lists and their order are explicit."""
    aliases = {}
    for note in notes:
        if not _span(source, note) or touches_unread(note, blocked):
            continue
        for match in re.finditer(r"(?:^|[.。;；])\s*([^.;。；]+?)\s+(?:represent|denote|mean)\s+"
                                 r"([^.;。；]+?),\s*respectively\b", note["quote"], re.I):
            printed = re.sub(r"\\(?:mathrm|mathbf)\s*\{([A-Za-z0-9]+)\}", r"\1", match[1])
            labels = [re.sub(r"[{}$_^\s]", "", word)
                      for word in re.split(r"\s*(?:,\s*(?:and\b)?|\band\b)\s*", printed)]
            if not re.fullmatch(r"[\w-]+(?:\s*(?:,\s*(?:and\b)?|\band\b)\s*[\w-]+)+", match[2]):
                continue
            names = [m for m in re.finditer(r"[\w-]+", match[2]) if m[0].lower() != "and"]
            if (len(names) != len(labels) or labels.count(label) != 1 or len(set(labels)) != len(labels)):
                continue
            name = names[labels.index(label)]
            if conditions is None or f"{label} ({name[0]})" in conditions:
                start = note["start"] + match.start(2) + name.start()
                aliases[name[0]] = {"start": start, "end": start + len(name[0]), "quote": name[0]}
    return aliases


def companion(obs, source, rules, blocked):
    """Return one literal companion and its source span, never a guessed alias."""
    field = obs["field"]
    path = obs.get("table_context") or {}
    if path.get("gap") or path.get("qualifier_gap"):
        return None
    conditions = obs.get("conditions") or ""
    found = {}
    if field in rules.get("header_partners", ()):
        # Only headers already bound to the same cell as a condition are
        # eligible. A nearby time, unit, or parent column is not a label.
        headers = {h["ref"]: h for h in path.get("headers", []) if h.get("ref")}
        for sel in path.get("condition_headers", []):
            h = headers.get(sel["ref"])
            if (h and _span(source, h) and not touches_unread(h, blocked)
                    and h["quote"] == sel["quote"] and h["quote"] != obs.get("source_property")
                    and h["quote"] in conditions and re.match(r"[^\W\d_]", h["quote"].strip())):
                aliases = _ordered_alias(h["quote"], path.get("condition_context", ()), conditions, source, blocked)
                found.update(aliases or {h["quote"]: h})
    for ref in path.get("condition_context", ()):
        if not _span(source, ref) or touches_unread(ref, blocked):
            continue
        for pattern in rules.get("partner_patterns", {}).get(field, ()):
            for match in re.finditer(pattern, ref["quote"]):
                value = match[1]
                if value and match[0].casefold() in conditions.casefold():
                    found[value] = {"start": ref["start"] + match.start(1), "end": ref["start"] + match.end(1),
                                    "quote": value}
    return next(iter(found.items())) if len(found) == 1 else None
