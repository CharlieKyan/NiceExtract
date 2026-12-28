"""Local evidence for first-read candidates. Never edit the returned model records."""

from collections import defaultdict

_BREAKS = ",.;!?，。；！？"


def _at_break(text, end):
    """A slash, decimal point or blank before another token can extend a literal."""
    tail = text[end:]
    return not tail.strip() or (tail[0] in _BREAKS and (len(tail) == 1 or tail[1].isspace()))


def supports_attribution(version):
    """Replay the original header deferrals and audit digests of older reports."""
    return version not in {f"0.1.0a6.dev{n}" for n in range(9, 14)}


def _whole(selections, cells):
    if len(selections) != 1:
        return None
    selected, = selections
    entry = cells.get(selected["ref"])
    if (entry and entry["quote"].strip() and entry["quote"] == selected["quote"]
            and selected.get("offset") in (None, 0)):
        return entry


def _label_cells(record, cells):
    if record.get("value_role") != "label" or record["scope"] != "individual":
        return None
    value = record["fields"].get("value", {})
    entity = record["fields"].get("entity", {})
    title = _whole(value.get("sources", []), cells)
    owner = _whole(entity.get("sources", []), cells)
    data = _whole(record["anchors"], cells)
    if (title and owner and data and title["quote"] == value["value"] and owner["quote"] == entity["value"]
            and len({title["ref"], owner["ref"], data["ref"]}) == 3
            and data["rowspan"] == data["colspan"] == 1):
        return title, owner, data


def header_label(record, cells, headers, rows):
    """Admit a label for *checking* only. Its anchor must be owned data."""
    selected = _label_cells(record, cells)
    if not selected:
        return False
    title, owner, data = selected
    return (title["row"] in headers and data["row"] in rows and owner["row"] in rows
            and title["column"] <= data["column"] < title["column"] + title["colspan"]
            and owner["row"] <= data["row"] < owner["row"] + owner["rowspan"])


def _axis_pair(layout, title, owner, data):
    if data["row"] in layout.headers_at or not all(layout.same_panel(c, data) for c in (title, owner)):
        return False
    # A transposed table swaps the roles of the two axes.
    headings = layout.headers(data)
    across, down = (title, owner) if title in headings else (owner, title)
    _, first_column = layout.panel(data)
    return (across in headings and down["row"] not in layout.headers_at
            and (down["column"] == first_column or down["column"] in layout.labels)
            and down["row"] <= data["row"] < down["row"] + down["rowspan"]
            and down["column"] + down["colspan"] <= data["column"])


def _whole_reading(candidate, record, owner, data):
    """A single returned quantity cannot decide among several readings in one cell."""
    if (candidate["scope"] != "individual" or (candidate["issues"] and "split_note" not in record)
            or candidate["values"].get("entity") != owner["quote"] or len(candidate["resolved_anchors"]) != 1):
        return False
    fields = candidate["resolved_fields"]
    for name, expected in (("entity", owner), ("value", data)):
        sources = fields.get(name, [])
        if (len(sources) != 1 or sources[0]["ref"] != expected["ref"]
                or sources[0]["selected_quote"] != expected["quote"]):
            return False
    span = record["value_span"]
    if not span:
        return False
    a, b = span["start"] - data["start"], span["end"] - data["start"]
    return not data["quote"][:a].strip() and not data["quote"][b:].strip()


def attach_label_pairs(layout, candidates, records):
    """Pair only with the single located reading at the exact cited intersection."""
    quantities = defaultdict(list)
    for index, candidate in enumerate(candidates):
        if candidate.get("value_role") == "quantity":
            for anchor in candidate["resolved_anchors"]:
                quantities[anchor["ref"]].append(index)
    for candidate, record in zip(candidates, records, strict=True):
        if record["value_span"] or candidate["issues"]:
            continue
        selected = _label_cells(candidate, layout.cells)
        if not selected:
            continue
        title, owner, data = selected
        options = quantities[data["ref"]]
        if len(options) != 1 or not _axis_pair(layout, title, owner, data):
            continue
        index, = options
        if not _whole_reading(candidates[index], records[index], owner, data):
            continue
        record.update(paired_reading=records[index]["id"], review=records[index]["review"],
                      value_span={"start": title["start"], "end": title["end"]})
        record["panels"] = {c["ref"]: list(layout.panel(c)) for c in selected}


def _split_positions(text, quote):
    """Two unique ordered verbatim fragments, with exactly one possible break."""
    for pos, ch in enumerate(quote):
        if not pos or not ch.isspace() or quote[pos - 1] not in _BREAKS:
            continue
        left, right = quote[:pos], quote[pos:].lstrip()
        if not right or not left.strip():
            continue
        first, second = text.find(left), text.find(right)
        if first < 0 or first != text.rfind(left) or second != text.rfind(right) or first + len(left) >= second:
            continue
        end = second + len(right)
        gap = text[first + len(left):second].rstrip()
        prefix = text[:first].rstrip()
        # Do not cut through a token or leave a sign just outside either citation.
        if (not gap or gap[-1] not in _BREAKS or not text[second - 1].isspace()
                or (prefix and (prefix[-1] not in _BREAKS or not text[first - 1].isspace()))
                or not _at_break(text, end)):
            continue
        yield first, first + len(left), second, end


def split_note(candidate, entries):
    """Keep omitted context as its own citation for subsequent semantic review."""
    if len(candidate["issues"]) != 1:
        return None
    issue, = candidate["issues"]
    if issue["code"] != "source_quote_missing" or issue.get("field") != "conditions":
        return None
    selection = issue["source"]
    entry = entries.get(selection["ref"])
    relation = selection.get("relation", candidate["fields"]["conditions"]["relation"])
    if (not entry or entry["kind"] not in {"footnote", "neighbor_after"} or relation != "context"
            or selection.get("offset") is not None):
        return None
    options = list(_split_positions(entry["quote"], selection["quote"]))
    if len(options) == 1:
        start, left, right, end = options[0]
        return [{"ref": entry["ref"], "kind": entry["kind"], "start": entry["start"] + a,
                 "end": entry["start"] + b, "quote": entry["quote"][a:b]}
                for a, b in ((start, left), (left, right), (right, end))]
