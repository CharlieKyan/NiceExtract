"""Locate the words needed to distinguish a named reading from an ownership question."""

from bisect import bisect_right
import re

from .dataset_identity import literal_name
from .dataset_citation import reading_clause
from .dataset_resolution_table import valid_measurement_cell
from .dataset_subject_identity import _field_refs, _span
from .dataset_supplement_packs import _value_anchors
from .value_location import locate_value
from .verification_sources import eligible_region


_REFERENCE = re.compile(r"\b(?:former|latter|respectively|it|its|they|their|these|those)\b|前者|后者|分别|两者|二者|该样品|上述样品", re.I)


def disputed_owner(direct, offered, context):
    if context and _REFERENCE.search(context[-1]["quote"]):
        return True
    return any(e.get("id") and e.get("id") != direct.get("id") and e.get("label")
               and e.get("reason") not in {"different", "different_from", "name_overlap"}
               and e.get("status") not in {"contradicted", "unsupported"}
               and any(re.search(literal_name(e["label"]), s["quote"]) for s in context)
               for e in offered)


def reading_sentences(source, obs, sentences, starts, damaged):
    """Return the sentence containing the actual value and, for references, its antecedent context."""
    hits = set()
    for anchor in _value_anchors(source, obs):
        hit = locate_value(source, obs.get("value"), anchor["start"], anchor["end"])
        if hit:
            hits.add((hit["start"], hit["end"]))
    if len(hits) != 1:
        return [], False
    a, b = hits.pop()
    pos = bisect_right(starts, a) - 1
    if pos < 0 or b > sentences[pos]["end"]:
        return [], False
    current = sentences[pos]
    if not eligible_region(current["start"], current["end"], len(source), damaged):
        return [], False
    clause = reading_clause(source, current["start"], current["end"], {"start": a, "end": b, "quote": source[a:b]})
    refers = bool(_REFERENCE.search(clause["quote"]) or re.search(r"\brespectively\b|分别", current["quote"], re.I))
    if refers and pos:
        prior = sentences[pos - 1]
        gap = source[prior["start"] + len(prior["quote"].rstrip()):current["start"]]
        if (not gap.strip() and not re.search(r"\n\s*\n", gap)
                and eligible_region(prior["start"], current["end"], len(source), damaged)
                and not any(c in prior["quote"] for c in ("|", "<td", "<tr", "#"))):
            return [prior, current], True
    return [current], refers


def owner_case(source, obs, registry, sentences, starts, damaged):
    """Return a directly witnessed first reading, the offered owners, and local reference context."""
    direct = obs.get("direct") or {}
    ends = [direct, *direct.get("name_candidates", ()), *obs.get("candidates", ())]
    label = direct.get("label")
    if obs.get("source_kind") == "table":
        owner = _span(source, (obs.get("table_context") or {}).get("owner"))
        current = owner["quote"] if owner else ""
        refs, refers = ([owner] if owner else []), False
    else:
        refs, refers = reading_sentences(source, obs, sentences, starts, damaged)
        current = refs[-1]["quote"] if refs else ""
    if not refs:
        return False, ends, []
    ids = {e.get("id") for e in ends}
    for obj in registry.values():
        name = obj.get("name")
        if not name or obj["object_id"] in ids or (name == label and obj.get("scope") == direct.get("scope")):
            continue
        pattern = literal_name(name)
        mentions = [s for s in refs if re.search(pattern, s["quote"])]
        if mentions and (refers or name == label or not label or name not in label):
            ends.append({"id": obj["object_id"], "label": name, "scope": obj.get("scope"),
                         "evidence": mentions})
    # Filing or name resolution can replace the extractor's literal owner. Offer its
    # original name alongside the resolved candidates when its own citation is local.
    raw_name = obs.get("entity")
    if (isinstance(raw_name, str) and raw_name.strip() and raw_name != label
            and all(raw_name != end.get("label") for end in ends)):
        local = [_span(source, r) for r in _field_refs(obs, {"entity"})]
        named = [s for s in local if s and re.search(literal_name(raw_name), s["quote"])
                 and any(r["start"] <= s["start"] and s["end"] <= r["end"] for r in refs)]
        if named and (obs.get("source_kind") != "table" or raw_name == current.strip()):
            ends.append({"id": "source-owner-" + obs["observation_id"], "label": raw_name,
                         "scope": None, "evidence": named})
    if obs.get("source_kind") == "table":
        return bool(not disputed_owner(direct, ends, refs) and label == current.strip()
                    and valid_measurement_cell(source, obs)), ends, refs
    # Only a source-local assertion starting with the proposed subject can bypass
    # semantic review. A name somewhere else in a paragraph cannot attest the reading.
    clear = False
    if label and not refers:
        start, end = refs[-1]["start"], refs[-1]["end"]
        value = locate_value(source, obs.get("value"), start, end)
        if value:
            # Check the clause bounding this exact reading. Other subjects can
            # have separate assertions in the same sentence or table caption.
            clause = reading_clause(source, start, end, value)
            prefix = source[clause["start"]:value["start"]].strip()
            # When the originally named object is printed alongside the exact
            # reading, a name found only in a different clause supplies no
            # competing direct owner. Leave genuine references and ties to JEV.
            if re.search(literal_name(label), clause["quote"]):
                ends = [e for e in ends if e is direct or (e.get("label") and
                        re.search(literal_name(e["label"]), clause["quote"]))]
            if disputed_owner(direct, ends, [clause]):
                return False, ends, refs
            condition = obs.get("conditions")
            if isinstance(condition, str) and condition.strip():
                literal = re.sub(r"^(?:at\s+|在\s*)", "", condition.strip(), flags=re.I)
                prefix = re.sub(r"((?:" + literal_name(label) + r")\s*)(?:at\s+|在\s*)" +
                                re.escape(literal) + r"(?:下|时)?\s*", r"\1", prefix, count=1)
            parent = obs.get("target") or {}
            if obs.get("associated_row") and parent.get("label") and parent.get("relation_evidence"):
                prefix = re.sub(r"\s+in\s+" + literal_name(parent["label"]), "", prefix, count=1)
            names = [re.escape(v.strip()) for v in (obs.get("source_property"), obs.get("field"))
                     if isinstance(v, str) and v.strip()]
            field = "|".join(names) or r"(?!)"
            verb = r"(?:\b(?:is|was|were|had|has|reached|measured|made|of|at|a|an|the)\b|为|是|以|的|达|厚|长|[:：=])"
            # Do not jump over a free noun phrase: "A heated the oil to 60"
            # describes the oil even when it is absent from the object registry.
            clear = bool(re.fullmatch(literal_name(label) + rf"\s*(?:(?i:{field}|{verb})\s*)*", prefix))
    return clear, ends, refs
