"""Field interpretation and use of contextual readings in research tables."""

from collections import defaultdict
from os.path import commonprefix
import re

from .dataset_citation import reading_clause
from .dataset_field_fit import _requested_property
from .dataset_subject_identity import _field_refs, _spans, verified_value_occurrences


def compound_field_conflicts(source, observations):
    """Trace an unlabelled compound to its component fields and a conflicting field verdict."""
    phrases, excluded = defaultdict(list), defaultdict(list)
    for obs in observations:
        value = obs.get("value")
        if not isinstance(value, str) or not value.strip() or obs.get("source_kind") != "prose":
            continue
        fit = obs.get("fit") or {}
        refs = _spans(source, _field_refs(obs, {"value"}))
        if fit.get("status") == "contradicted" and obs.get("field_excluded") and refs:
            excluded[obs["field"]].append((value.casefold(), refs))
        prop = obs.get("source_property")
        if not prop or fit.get("status") != "supported" or obs.get("citation_status") != "located":
            continue
        # Only use an attribute/value phrase actually printed in the cited source.
        pattern = re.compile(re.escape(prop) + r"\s*(?:(?:is|was|are|were)\s+|为|是)?\s*" + re.escape(value), re.I)
        for ref in refs:
            for match in pattern.finditer(ref["quote"]):
                phrases[match[0].strip().casefold()].append((obs["field"], ref))
    conflicts = {}
    for obs in observations:
        field, value = obs["field"], obs.get("value")
        if (field not in excluded or obs.get("source_kind") != "prose" or obs.get("source_property") or obs.get("reading_review")
                or obs.get("value_role") != "description" or not isinstance(value, str)):
            continue
        parts = [p.strip().casefold() for p in re.split(r"并且|而且|且|\s+and\s+", value, flags=re.I)]
        if len(parts) < 2 or not all(parts):
            continue
        components = [phrases.get(part, []) for part in parts]
        if not all(components):
            continue
        current = _spans(source, _field_refs(obs, {"value"}))
        if not any(value.casefold() in ref["quote"].casefold() for ref in current):
            continue
        for rejected, refs in excluded[field]:
            if not all(p in rejected for p in parts):
                continue
            for ref in refs:
                if not all(p in ref["quote"].casefold() for p in parts):
                    continue
                fields = [{f for f, anchor in group if anchor["start"] < ref["end"] and ref["start"] < anchor["end"]}
                          for group in components]
                if all(len(group) == 1 and field not in group for group in fields) and len(set.union(*fields)) >= 2:
                    conflicts[obs["observation_id"]] = _spans(source, [*current, ref])
                    break
            if obs["observation_id"] in conflicts:
                break
    return conflicts


def _common_property(left, right):
    """A printed shared property can ground a note, never a promoted field decision."""
    if not left or not right:
        return ""
    if re.search(r"[\u3400-\u9fff]", left + right):
        shared = commonprefix([left[::-1], right[::-1]])[::-1]
        return shared if len(shared) >= 2 else ""
    words = commonprefix([left.casefold().split()[::-1], right.casefold().split()[::-1]])
    return " ".join(reversed(words))


def _qualifier_note(obs, definition):
    fit = obs.get("fit") or {}
    requested = fit.get("requested_property") or _requested_property(definition)
    prop = fit.get("reported_property") or obs.get("source_property")
    if not requested:
        return None
    if not prop:
        # Legacy records may have only a normalized property or a condition
        # naming the original property. Quote only wording present in the source.
        texts = [r["quote"].casefold() for r in fit.get("evidence", ())]
        for candidate in (obs.get("conditions"), obs.get("property_name")):
            shared = _common_property(requested, candidate)
            if not shared:
                continue
            if any(candidate.casefold() in text for text in texts):
                prop = candidate
                break
            if any(shared.casefold() in text for text in texts):
                prop = shared
                break
    if (prop and requested.casefold() != prop.casefold() and
            (fit.get("reason") == "field_qualifier_unverified" or _common_property(requested, prop))):
        return f"原文称“{prop}”，是否符合“{requested}”口径未说明"
    return None


def _excluded_use(obs, definition):
    measured = re.search(r"(?:仅|只)(?:采纳|收录|接受|限|要|取)?实测|实测(?:值)?(?:限定|专用)|"
                         r"\bmeasured(?: values?)? only\b|\bonly measured\b",
                         definition, re.I)
    if obs.get("measurement_use") in {"indirect", "table_reported"}:
        return bool(measured)
    observed = re.search(r"\bobserved(?: values?)? only\b|\bonly observed\b", definition, re.I)
    return bool((measured or observed) and obs.get("measurement_use") in {
        "model_input", "model_output", "process_setting", "derived_setting",
        "classification_threshold", "sensitivity_input_range"})


def _ratio_mismatch(obs, definition):
    """Two directional components of the requested quantity form a dimensionless ratio."""
    quantity = _requested_property(definition).casefold()
    prop = (obs.get("source_property") or obs.get("property_name") or "").casefold()
    parts = re.split(r"\s*[/／]\s*", prop)
    return (bool(quantity) and not obs.get("unit") and len(parts) == 2 and prop not in definition.casefold()
            and all(quantity in part for part in parts))


def _setting_mismatch(obs, definition):
    if obs.get("measurement_use") != "process_setting":
        return False
    requested = _requested_property(definition).casefold()
    prop = (obs.get("source_property") or obs.get("property_name") or "").partition("/")[0].strip().casefold()
    # If the source reports a distinct process control, attributing it to a
    # named subject cannot by itself turn it into the requested state variable.
    positive = re.split(r"[，,。.;；\n]", definition, maxsplit=1)[0].casefold()
    return bool(requested and prop and requested not in prop and prop not in positive
                and (obs.get("fit") or {}).get("status") == "supported"
                and obs.get("target_match") != "supported")


def _wrong_use(obs, definition):
    return _excluded_use(obs, definition) or _ratio_mismatch(obs, definition) or _setting_mismatch(obs, definition)


def _relative_difference(obs, definition, source):
    if not re.search(r"绝对|\babsolute\b", definition, re.I):
        return None
    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1:
        return None
    start, end = hits[0]
    for ref in _spans(source, _field_refs(obs, {"value"})):
        if not ref["start"] <= start < end <= ref["end"]:
            continue
        clause = reading_clause(source, ref["start"], ref["end"], {"start": start, "end": end})
        if (re.search(r"相比|相对|\b(?:relative to|compared (?:with|to))\b", ref["quote"], re.I)
                and re.search(r"高出|低于|升高了|降低了|\b(?:higher|lower|increased by|decreased by)\b",
                              source[clause["start"]:end], re.I)):
            return ref
    return None


def _qualifier_checks_only(obs):
    blockers = obs.get("blockers", ())
    return (obs.get("target_match") == "supported" and bool(blockers)
            and all(b.get("field") == "conditions" and b.get("code") in
                    {"evidence_unmatched", "evidence_matched"} for b in blockers))


def _eligible(obs, excluded_ids, *, source_override=False):
    if (obs["observation_id"] in excluded_ids or obs.get("filing_suppressed") or obs.get("field_excluded") and not source_override
            or obs.get("field_type_status") == "excluded"
            or not source_override and (obs.get("target_match") == "unsupported"
                    or (obs.get("fit") or {}).get("status") == "contradicted"
                    or obs.get("fit_blockers") and not _qualifier_checks_only(obs))):
        return False
    if obs["formal_reason"] == "conflicting_attribution":
        diff = obs.get("filing_disagreement") or {}
        # A previously unassigned target and a newly proposed named one are
        # compatible with showing the value at its source-local direct owner.
        if ((diff.get("previous_target") or {}).get("label") or not diff.get("selected_target")
                or diff.get("field_applicability") or obs.get("direct_subject_status") == "conflicting_evidence"):
            return False
    return obs["formal_status"] in {"pending", "group_only", "included"} or source_override and obs["formal_reason"] == "field_mismatch"
