"""Reopen pinned reading fragments as questions. Never release a foreign data cell."""

from .normalization import latex_spans
from .observation_changes import _literal
from .observation_recovery import _layout


class _Incomplete(Exception):
    """Keep the original observation and explain why it cannot be reviewed yet."""


def _one(options, reason):
    if len(options) != 1:
        raise _Incomplete(reason)
    return next(iter(options))


def _checked(refs, key, text):
    source = refs.get(key)
    if not source or not (0 <= source["start"] < source["end"] <= len(text)
                          and text[source["start"]:source["end"]] == source["quote"]):
        raise _Incomplete("source_mismatch")
    return source


def _unit_supported(value, start, unit, citation, text):
    """Check the unit at the reading, including any exponent hidden by TeX braces."""
    quote = citation["quote"]
    offset = start - citation["start"]
    for left, right in latex_spans(quote):
        if not left <= offset < right:
            continue
        expression = quote[left:right]
        if not (expression.startswith("$") and expression.endswith("$")):
            return False
        spelling = _layout(expression.replace(r"\;", ""))
        if spelling.startswith("(") and spelling.endswith(")"):
            spelling = spelling[1:-1]
        expected = _layout(unit)
        suffix, dash, exponent = expected.partition("-")
        units = {expected}
        if dash and suffix.isalpha() and exponent.isdecimal():
            units.add(suffix + "^-" + exponent)
        return any(spelling == _layout(value) + u for u in units)
    hits = _literal(unit, citation, text, unit=True)
    if not 0 <= offset < len(quote):
        return bool(hits) and quote.strip() == unit
    end = offset + len(value)
    return any(pos >= end and not quote[end:pos].strip() for pos in hits)


def _sentence(fact, refs, text):
    """Only revisit the two halves previously identified by the original chunk audit."""
    note = fact["prose_recovery"]
    fields = fact["bindings"]
    prefix = note["prefix"]
    key = _one(fields.get("value", []), "missing_or_ambiguous_value")
    left = _checked(refs, prefix, text)
    right = _checked(refs, key, text)
    if (fact["table"] or fact["issues"] != ["source_review"]
            or note["review_codes"] != ["value_only_in_context"]
            or prefix not in fields.get("context", [])
            or left["end"] > right["start"] or text[left["end"]:right["start"]].strip()):
        raise _Incomplete("unverified_sentence_boundary")
    if (not fact["value"] or fact["start"] is None or fact["end"] is None
            or not right["start"] <= fact["start"] < fact["end"] <= right["end"]
            or text[fact["start"]:fact["end"]] != fact["value"]):
        raise _Incomplete("unlocated_value")
    bindings = {"context": [prefix]}
    for role, name in (("entity", "subject"), ("value", "value"), ("unit", "unit"),
                       ("conditions", "conditions")):
        bindings[role] = list(fields.get(role, []))
        if fact[name] and not bindings[role]:
            raise _Incomplete("uncited_" + role)
    required = list(dict.fromkeys(k for group in bindings.values() for k in group))
    for k in required:
        _checked(refs, k, text)
    if fact["unit"] and not any(_unit_supported(fact["value"], fact["start"], fact["unit"], refs[k], text)
                                for k in bindings["unit"]):
        raise _Incomplete("unsupported_unit")
    return {**fact, "bindings": bindings, "refs": required, "required": list(required)}


def _owner(chunk, raw, facts, refs, text):
    """Require the exact anchor to be a locally owned, previously located cell."""
    entity = raw["fields"]["entity"]
    source = _one(entity["sources"], "ambiguous_owner")
    anchor = _one(raw["anchors"], "ambiguous_anchor")
    if (anchor["ref"] != source["ref"] or anchor["quote"] != source["quote"]
            or anchor.get("offset") not in (0, None) or source.get("offset") not in (0, None)):
        raise _Incomplete("owner_anchor_mismatch")
    owners = set()
    for prior in facts:
        if (not prior["table"] or prior["issues"] or prior["scope"] != "individual"
                or prior["origin"].partition("/")[0] != chunk
                or prior["subject"] != entity["value"] or prior["value"] != prior["subject"]):
            continue
        fields = prior["bindings"]
        for key in set(fields.get("entity", [])) & set(fields.get("value", [])):
            cell = _checked(refs, key, text)
            if (cell.get("kind") == "cell" and cell["table"] == prior["table"]
                    and cell["ref"] == source["ref"] and cell["quote"] == source["quote"]
                    and cell["quote"].strip() == prior["subject"]):
                owners.add(key)
    return _one(owners, "unconfirmed_local_owner")


def _metadata(table, facts, refs):
    """Only previously cited context for this table. Proximity alone supplies no link."""
    sources = {}
    for prior in facts:
        if prior["table"] != table or prior["issues"]:
            continue
        for role in ("captions", "conditions"):
            for key in prior["bindings"].get(role, []):
                item = refs[key]
                if (item.get("table") == table and "column" not in item
                        and item.get("kind") in {"caption", "footnote", "neighbor_after"}):
                    sources[key] = item
    return sources


def _piece(binding, sources, text):
    """Locate a saved selection inside its own context reference, never by global search."""
    citation = _one(binding["sources"], "missing_or_ambiguous_selection")
    if citation.get("relation", binding.get("relation")) != "context":
        raise _Incomplete("not_table_context")
    quote = citation["quote"]
    found = {}
    for key, entry in sources.items():
        if entry["ref"] != citation["ref"]:
            continue
        _checked(sources, key, text)
        pos = entry["quote"].find(quote)
        if pos < 0:
            continue
        # A saved excerpt can start inside the original request's paragraph.
        # Its offset is not interchangeable with an offset into that paragraph.
        if citation.get("offset") is not None or entry["quote"].find(quote, pos + 1) >= 0:
            raise _Incomplete("ambiguous_selection_offset")
        start = entry["start"] + pos
        if start not in found or len(entry["quote"]) > len(sources[found[start]]["quote"]):
            found[start] = key
    start = _one(found, "missing_or_ambiguous_context")
    return found[start], {"start": start, "quote": quote}


def _table_row(observation, facts, refs, text):
    raw = observation["raw"]
    fields = raw["fields"]
    if (raw["scope"] != "individual" or raw.get("scope_sources")
            or set(fields) != {"entity", "value", "unit", "conditions"}):
        raise _Incomplete("unsupported_scope_or_fields")
    owner = _owner(observation["chunk"], raw, facts, refs, text)
    table = refs[owner]["table"]
    sources = _metadata(table, facts, refs)
    rejected = {key for error in observation["reason"] for key in error.get("refs", [])}
    if (not rejected or not rejected <= {item["ref"] for item in sources.values()}
            or any(error["type"] != "anchor_outside_window" for error in observation["reason"])):
        raise _Incomplete("not_exclusively_table_context")
    bindings = {"entity": [owner]}
    pieces = {}
    for role in ("value", "unit", "conditions"):
        binding = fields[role]
        bindings[role] = []
        if binding["value"] is None and not binding["sources"]:
            continue
        key, pieces[role] = _piece(binding, sources, text)
        bindings[role].append(key)
    if ("value" not in pieces or fields["value"]["value"] is None
            or sources[bindings["value"][0]]["ref"] not in rejected):
        raise _Incomplete("missing_context_value")
    value = str(fields["value"]["value"])
    offset = _one(_literal(value, pieces["value"], text), "missing_or_ambiguous_value")
    start = pieces["value"]["start"] + offset
    unit = str(fields["unit"]["value"] or "")
    if unit and not all(_unit_supported(value, start, unit, citation, text)
                        for citation in (pieces["unit"], refs[bindings["unit"][0]])):
        raise _Incomplete("unsupported_unit")
    required = list(dict.fromkeys(k for group in bindings.values() for k in group))
    captions = [k for k, s in sources.items() if s["kind"] == "caption"]
    bindings["context"] = list(dict.fromkeys(bindings["value"] + captions))
    support = list(dict.fromkeys(required + captions))
    for k in captions:
        _checked(refs, k, text)
    return dict(subject=fields["entity"]["value"], field=raw["record_type"], value=value,
                conditions=str(fields["conditions"]["value"] or ""), unit=unit,
                start=start, end=start + len(value), scope=raw["scope"], table=table,
                origin=f'{observation["chunk"]}/rejected/{observation["index"]}',
                bindings=bindings, refs=support, required=required)


def _covered(row, existing, refs):
    for other in existing:
        if any(row[k] != other[k] for k in ("subject", "field", "value", "unit")):
            continue
        if (row["start"], row["end"], row["conditions"]) == (other["start"], other["end"], other["conditions"]):
            return True
        if row["table"] and not other["table"]:
            owner = refs[row["bindings"]["entity"][0]]
            owners = [refs[k] for k in other["bindings"].get("entity", [])]
            context = [refs[k] for k in other["bindings"].get("context", [])]
            if (any(s.get("table") == row["table"] and s.get("ref") == owner["ref"] for s in owners)
                    and any(s["start"] <= row["start"] < row["end"] <= s["end"] for s in context)):
                return True
    return False


def context_candidates(frozen, rows, text):
    """Propose additions for independent verification, accounting for every skipped case."""
    facts, refs = frozen["facts"], frozen["evidence"]
    candidates, ledger = [], []
    pending = [(f'context-{x["id"]}', x, None) for x in facts
               if x.get("prose_recovery", {}).get("method") == "split_sentence_review"]
    for obs in frozen.get("observations", []):
        if obs["status"] == "rejected" and any(
                error["type"] == "anchor_outside_window" for error in obs["reason"]):
            pending.append((f'context-{obs["chunk"]}-{obs["index"]}', None, obs))
    for key, fact, obs in pending:
        try:
            row = _sentence(fact, refs, text) if fact else _table_row(obs, facts, refs, text)
            if row["field"] not in frozen["task"]["fields"]:
                raise _Incomplete("unknown_field")
        except _Incomplete as exc:
            ledger.append(dict(id=key, status="unresolved", reason=str(exc)))
            continue
        if _covered(row, rows, refs) or _covered(row, candidates, refs):
            ledger.append(dict(id=key, status="covered", reason="same_observation"))
            continue
        candidates.append(dict(row, id=key, basis="expansion", issues=[], occasion="", target=""))
    return candidates, ledger
