"""Verify each pair in an explicitly ordered prose list, including indexed object families."""

from collections import defaultdict
import re

from .dataset_citation import check_reading, reading_sentence
from .dataset_identity import literal_name
from .dataset_subject_identity import _field_refs, _spans, verified_value_occurrences
from .execution import digest
from .verification_sources import evidence_exclusions, eligible_region


_SEPARATOR = r"\s*(?:,\s*(?:and\b)?|\band\b|、|，|和|与)\s*"
_NEGATION = re.compile(r"\b(?:not|except\w*|estimated|predicted|target|expected|previously|literature)\b|"
                       r"除外|预计|设计目标|文献值|并非", re.I)


def _math_names(text):
    """Render only printed identifier typography for a comparison; citations use original spans."""
    def render(match):
        body = re.sub(r"\\(?:mathbf|mathrm)\s*\{\s*([A-Za-z0-9/\s.-]+)\s*\}", r"\1", match[1])
        body = re.sub(r"\\scriptstyle\b|\\(?=\s)", "", body)
        if re.fullmatch(r"[A-Za-z0-9()\s=/.-]+", body):
            return "".join(body.split())
        return match[0]
    return re.sub(r"\$([^$\r\n]+)\$", render, text)


def _listed_names(header, names, prop=None):
    def complete(pattern):
        # A previous mention somewhere in the sentence cannot identify the
        # subject of a later list. Require the entire name list at the predicate.
        suffix = r"(?:\s+[A-Za-z]+)?\s+(?:was|were|are|is)\s*$|\s*分别为\s*$"
        match = re.search("(?:" + pattern + ")(?:" + suffix + ")", header)
        if not match:
            return False
        prefix = header[:match.start()].rstrip()
        if re.search(r"[,，、]$|\b(?:and|or)$|[和与]$", prefix, re.I):
            return False
        if prop is None:
            return True
        prefix = re.sub(r"\s*-\s*", "-", prefix)
        return bool(re.search(r"(?<!\w)" + re.escape(prop) + r"s?\s+(?:of|over|for)(?:\s+the)?$", prefix, re.I))

    explicit = _SEPARATOR.join(literal_name(n) for n in names)
    if complete(explicit):
        return True
    labels = [re.fullmatch(r"(.+?)(0|[1-9]\d*)", n) for n in names]
    if not all(labels) or len({m[1] for m in labels}) != 1:
        return False
    numbers = [int(m[2]) for m in labels]
    if numbers != list(range(numbers[0], numbers[0] + len(numbers))):
        return False
    # A range supplies the member order only when the author actually binds
    # that index variable in this exact printed object name.
    indexed = (literal_name(labels[0][1] + "INDEX").replace("INDEX", r"(?P<var>[a-zA-Z])")
               + r"\s*\(\s*(?P=var)\s*=\s*" + str(numbers[0]) + r"\s*[-–]\s*" + str(numbers[-1]) + r"\s*\)")
    return complete(indexed)


def _printed(text, *, name=False):
    """Keep lexical spaces in names while unwrapping printed math typography."""
    text = re.sub(r"\\(?:mathrm|mathbf)\s*\{([A-Za-z0-9/., -]+)\}", r"\1", text)
    text = text.replace("$","").replace(r"\%", "%")
    if name:
        return " ".join(re.sub(r"\s*([/(),.-])\s*",r"\1",text).split())
    return re.sub(r"\s+", "", text)


def _listed_property(field, prop, group):
    """Keep the entire source qualifier when the verified name includes it."""
    if not prop:
        return None
    key = field.rsplit(".", 1)[-1]
    target = key.replace("_", " ")
    printed = re.sub(r"\s*-\s*", "-", _math_names(prop))
    if not re.search(r"(?<!\w)" + re.escape(target) + r"s?(?!\w)", printed, re.I):
        return None
    # A phrase like "error in tensile strength" names a different quantity.
    # Accept one printed qualifier only, without dropping a governing metric.
    qualified = re.fullmatch(r"[\w./-]+\s+" + re.escape(target) + r"s?", printed, re.I)
    modifiers = re.sub(r"(?<!\w)" + re.escape(target) + r"s?(?!\w)", " ", printed, flags=re.I)
    if re.search(r"\b(?:errors?|uncertainty|changes?|differences?|loss(?:es)?|deviations?)\b", modifiers, re.I):
        return None
    for _, _, obs in group:
        if obs.get("target_match") != "supported":
            continue
        name = obs.get("property_name") or ""
        if name == key or (qualified and name.casefold() == printed.casefold()):
            return printed
    return None


def _ranked_pairs(quote, group, offset, unit):
    # Each complete term must consist of exactly this object and its own
    # parenthetical reading. A missing term or an extra qualifier breaks the chain.
    markers = list(re.finditer(r"\bin\s+the\s+order\s+", quote, re.I))
    if len(markers) != 1:
        return False
    marker = markers[0]
    field = group[0][2]["field"].rsplit(".", 1)[-1].replace("_", " ")
    verified = [o.get("property_name") or o.get("source_property") for _,_,o in group
                if o.get("target_match") == "supported"]
    verified = [p for p in verified if p and re.search(r"(?<!\w)" + re.escape(field) + r"s?(?!\w)", p, re.I)]
    if not any(p and re.search(r"(?<!\w)" + re.escape(p) + r"s?\s+(?:(?:increas|decreas)(?:e|es|ed)|"
                               r"(?:is|are|was|were)(?:\s+ranked)?|rank(?:s|ed)?)\s*$", quote[:marker.start()], re.I)
               for p in verified):
        return False
    tail = quote[marker.end():].strip().rstrip(".。").strip()
    terms = re.split(r"\s*[<>]\s*", tail)
    if len(terms) != len(group) or len(terms) < 2:
        return False
    for (start,end,obs), term in zip(group,terms,strict=True):
        reading = _printed(quote[start-offset:end-offset])
        if not reading.endswith(unit):
            reading += unit
        pair = re.fullmatch(r"(.*)\(([^()]*)\)",term.replace("$","").strip())
        if (not pair or _printed(pair[1],name=True) != _printed(obs["entity"],name=True)
                or _printed(pair[2]) != reading):
            return False
    return True


def _figure_context(source, left, field):
    """The paragraph's own figure/table introduction may describe the plotted quantity."""
    start = source.rfind("\n", 0, left) + 1
    intro = re.match(r"\s*(?:fig(?:ure)?\.?|table|图|表)\s*\d+[a-z]?\b[^\n!?。]*?(?:\.(?=\s)|[。!?])",
                     source[start:left], re.I)
    prop = field.rsplit(".",1)[-1].replace("_", " ")
    if not intro or not re.search(r"(?<!\w)" + re.escape(prop) + r"s?(?!\w)", intro[0], re.I):
        return None
    return {"start":start,"end":start+intro.end(),"quote":intro[0]}


def ordered_readings(data, source, excluded):
    groups = defaultdict(list)
    blocked = evidence_exclusions(data)
    for obs in data["observations"]:
        oid = obs["observation_id"]
        if (oid in excluded or obs.get("source_kind") != "prose" or not obs.get("entity")
                or not obs.get("unit") or not obs.get("numeric_value")
                or obs.get("formal_reason") != "field_fit_unresolved" or obs.get("field_excluded")
                or obs.get("field_type_status") != "compatible" or obs.get("filing_disagreement")
                or obs.get("projection_reason") or obs["field"] in data.get("identity_fields", ())
                or obs["field"] in data.get("formal_projection", {}).get("context_fields", ())
                or obs.get("measurement_use") not in {None, "unspecified", "measured", "table_reported"}
                or obs.get("target_match") == "unsupported" or obs.get("citation_status") != "located"
                or (obs.get("fit") or {}).get("status") == "contradicted"
                or any(b.get("code") not in {"proposal_rejected","value_body_location_unverified","body_evidence"}
                       for b in obs.get("blockers", ()))
                or set(obs.get("fit_blockers", ())) - {"original_check_blocked"}):
            continue
        refs = _spans(source, _field_refs(obs, {"value"}))
        if not any(re.search(r"\brespectively\b|分别|\bin the order\b", ref["quote"], re.I) for ref in refs):
            continue
        hits = verified_value_occurrences(source, obs)
        if len(hits) != 1:
            continue
        start, end = hits[0]
        sentence = reading_sentence(source, {"start": start, "end": end})
        if not sentence:
            continue
        windows = [r for r in refs if r["start"] <= start < end <= r["end"]
                   and re.search(r"\bin the order\b", r["quote"], re.I)]
        if len(windows) == 1:
            sentence = windows[0]
        if (_NEGATION.search(sentence["quote"])
                or not eligible_region(sentence["start"], sentence["end"], len(source), blocked)):
            continue
        key = (sentence["start"], sentence["end"], obs["field"], obs["unit"], obs.get("source_property"), obs.get("conditions"))
        groups[key].append((start, end, obs))
    records = {}
    for (left, right, field, unit, prop, _), group in groups.items():
        group.sort(key=lambda member: member[0])
        names = [obs["entity"] for _, _, obs in group]
        if len(names) < 2 or len(set(names)) != len(names) or len({a for a, _, _ in group}) != len(names):
            continue
        if not _ranked_pairs(source[left:right],group,left,unit):
            header = _math_names(source[left:group[0][0]]).strip().rstrip("$").rstrip()
            printed = _listed_property(field, prop, group)
            if not printed or not _listed_names(header, names, printed):
                continue
            between = [source[end:next_start].replace("$", "").strip()
                       for (_, end, _), (next_start, _, _) in zip(group, group[1:])]
            ending = source[group[-1][1]:right].replace("$", "").strip()
            suffix = r"(?:\\?" + re.escape(unit) + r")?\s*"
            if (not all(re.fullmatch(suffix + _SEPARATOR, item, re.I) for item in between)
                    or not re.fullmatch(suffix + r",?\s*respectively[.!]?", ending, re.I)):
                continue
        if any(check_reading(source, obs, allow_search=False)["citation_status"] != "located" for _, _, obs in group):
            continue
        proof = {"start": left, "end": right, "quote": source[left:right]}
        intro = _figure_context(source,left,field)
        if intro and not eligible_region(intro["start"],intro["end"],len(source),blocked):
            intro = None
        for _, _, obs in group:
            name = obs["entity"]
            key = "mention-" + digest([data["source_sha256"], left, name])[:24]
            records[obs["observation_id"]] = {"label": name, "id": key, "direct_id": key, "direct_label": name,
                "scope": None, "direct_scope": None, "notes": [], "route": "ordered_statement", "basis": "inferred",
                "evidence": [proof, intro] if intro else [proof],
                "condition_quote": proof["quote"] + ("｜同段图表说明（原文） " + intro["quote"] if intro else "")}
    return records
