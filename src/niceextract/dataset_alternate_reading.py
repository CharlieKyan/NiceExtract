"""Keep an explicitly reported reading at a new occasion separate from a failed citation."""

import re

from .dataset_field_fit import field_policy_blockers
from .dataset_citation import point_condition, reading_clause, reading_sentence
from .dataset_identity import literal_name
from .dataset_reading_review import apply_reading_review
from .dataset_subject_identity import _field_refs, _spans, verified_value_occurrences
from .value_location import locate_value
from .verification_sources import evidence_exclusions, eligible_region


_POINT = r"[+−-]?\d+(?:\.\d+)?"


def _reported_point(obs, definition, text):
    """Read both the value and the occasion from a complete, named scalar statement."""
    prop = obs.get("source_property")
    if not isinstance(prop, str) or not isinstance(definition, str) or prop.casefold() != definition.strip().rstrip(".。").casefold():
        return None
    entity, unit = obs.get("entity"), obs.get("unit")
    old = point_condition(obs.get("conditions"))
    if not entity or not unit or not old or not re.fullmatch(_POINT, str(obs.get("value"))):
        return None
    condition = rf"(?P<condition>{_POINT}\s*{re.escape(old[2])})"
    result = rf"(?P<result>{_POINT})\s*{re.escape(unit)}"
    name, prop = re.escape(entity), re.escape(prop)
    # Full statements only. Additional products, objects, qualifiers and negations
    # need an independent semantic reread; finding the words in a sentence is insufficient.
    statements = (
        rf"{name}\s*(?:在|at\s+){condition}\s*(?:下|时)?\s*(?:的|had\s+)?{prop}\s*(?:为|是|was\s+|is\s+|of\s+|=|:|：)\s*{result}",
        rf"{name}(?:'s)?\s*(?:的)?{prop}\s*(?:在|at\s+){condition}\s*(?:下|时)?\s*(?:为|是|was\s+|is\s+|=|:|：)\s*{result}",
        rf"{name}\s*(?:的|had\s+)?{prop}\s*(?:为|是|was\s+|is\s+|of\s+|=|:|：)\s*{result}\s*(?:在|at\s+){condition}\s*(?:下|时)?",
    )
    for pattern in statements:
        match = re.fullmatch(pattern, text.strip().rstrip(".。").strip())
        if match:
            return match["condition"], match["result"]
    return None


def _independent_report(source, obs, definition, ref, hit):
    sentence = reading_sentence(source, hit)
    if not sentence:
        return None
    quote = sentence
    point = _reported_point(obs, definition, quote["quote"])
    if point is None:
        # Split only a list of standalone affirmative reports. An introductory
        # condition, negation or an exception may qualify the whole sentence.
        parts = re.split(r"[，；;]|,(?!\d)", sentence["quote"])
        if len(parts) < 2 or not all(_reported_point(obs, definition, part) for part in parts):
            return None
        quote = reading_clause(source, sentence["start"], sentence["end"], hit)
        point = _reported_point(obs, definition, quote["quote"])
    if not point or point[1] != obs["value"] or not (ref["start"] <= quote["start"] and quote["end"] <= ref["end"]):
        return None
    old = point_condition(obs["conditions"])
    if re.sub(r"\s+", "", point[0]) == old[1] + old[2]:
        return None
    return quote, point[0]


def alternate_readings(source, data, identity_fields, context_fields):
    """Use the citation checker's relocated sentence as a lead, never as the old reading's proof."""
    added = []
    occupied = set()
    candidates = []
    registered = {o["object_id"]: o for o in data["lineage"].get("objects", ())}
    for obs in data["observations"]:
        value_refs = _spans(source, _field_refs(obs, {"value"}))
        if obs.get("citation_status") == "located":
            for start, end in verified_value_occurrences(source, obs):
                occupied.add((obs["field"], obs.get("entity"), obs.get("unit"), start, end))
        if (obs.get("source_kind") != "prose" or not obs.get("conditions")
                or obs["field"] in identity_fields
                or obs["field"] in context_fields or obs.get("field_excluded") or obs.get("filing_suppressed")
                or obs.get("field_type_status") in {"excluded", "review"} or obs.get("filing_disagreement")
                or obs.get("row_relation_conflict") or obs.get("filing_target_missing")
                or obs.get("target_match") == "unsupported" or (obs.get("fit") or {}).get("status") == "contradicted"):
            continue
        direct, target = obs.get("direct") or {}, obs.get("target") or {}
        row_status = registered.get(target.get("id"), {}).get("is_table_subject")
        filed = obs.get("filing_subjects", ())
        label = direct.get("label")
        as_reported = (label and obs.get("name_handling") == "as_reported" and len(filed) == 1
                       and filed[0].get("id") == target.get("id") and target.get("label") == label
                       and target.get("status") == "supported" and any(
                           re.search(literal_name(label), ref["quote"]) for ref in
                           _spans(source, _field_refs(obs, {"entity"}))))
        if (row_status is False or (data.get("row_subject") and row_status is not True and not as_reported)
                or not direct.get("id") or direct["id"] != target.get("id") or direct.get("label") != obs.get("entity")
                or direct.get("scope") or target.get("scope") or target.get("field_applicability") in {"excluded", "uncertain"}
                or obs.get("direct_subject_status") == "conflicting_evidence"):
            continue
        proof = _spans(source, [*obs.get("citation_evidence", ()), *obs.get("citation_candidates", ())])
        if len(proof) != 1 or not value_refs:
            continue
        ref, = proof
        if not eligible_region(ref["start"], ref["end"], len(source), evidence_exclusions(data)):
            continue
        hit = locate_value(source, obs["value"], ref["start"], ref["end"])
        found = hit and _independent_report(source, obs, (data.get("field_definitions") or {}).get(obs["field"]), ref, hit)
        if found:
            quote, condition = found
            candidates.append((obs, quote, condition,
                               (obs["field"], obs["entity"], obs["unit"], hit["start"], hit["end"])))
    for obs, quote, condition, key in candidates:
        if key in occupied:
            continue
        created = []
        entry = {"field": obs["field"], "entity": obs["entity"], "value": obs["value"], "unit": obs["unit"],
                 "statement_basis": "reported", "reason": "Separate source occasion", **quote}
        apply_reading_review(source, created, {"source_sha256": data["source_sha256"], "reviewed_by": "explicit_statement",
                                               "readings": [entry]}, data["field_definitions"], {})
        new, = created
        new.update(conditions=condition, source_property=obs["source_property"], discovered_from=obs["observation_id"])
        new["source_evidence"][0]["fields"].append("conditions")
        # The new mention is proved at its own source position, independently of
        # the original candidate's proposed name, context or filing relation.
        new["direct"]["basis"] = "explicit_statement"
        new["fit_blockers"] = field_policy_blockers(new, data.get("field_policies", {}).get(new["field"], {}))
        if new["citation_status"] == "located" and not new["fit_blockers"]:
            occupied.add(key)
            added.append(new)
    return added
