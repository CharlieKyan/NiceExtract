"""Resolve the subjects of displayed observations using one document's frozen evidence."""

from bisect import bisect_right
from hashlib import sha256
import re

from .dataset_citation import _sentence_spans, occurrence_scope, point_condition, point_scope_status
from .dataset_identity import literal_name
from .execution import digest
from .normalization import evidence_quote
from .verification_sources import evidence_exclusions, eligible_region, touches_unread
from .value_location import locate_value


def _span(source, ref):
    if not isinstance(ref, dict):
        return None
    a, b = ref.get("start"), ref.get("end")
    if (type(a) is int and type(b) is int and 0 <= a < b <= len(source)
            and ref.get("quote") == source[a:b]):
        return {"start": a, "end": b, "quote": source[a:b]}
    return None


def _spans(source, refs):
    result = []
    for ref in refs:
        checked = _span(source, ref)
        if checked and checked not in result:
            result.append(checked)
    return result


def _field_refs(obs, fields):
    refs = []
    for entry in obs.get("source_evidence", []):
        if entry.get("span") and fields.intersection(entry.get("fields", [])):
            refs.append({**entry["span"], "quote": evidence_quote(entry)})
    return refs


def verified_value_occurrences(source, obs):
    """Positions inside this observation's assigned value references, checked against its citation."""
    cited = _spans(source, obs.get("citation_evidence", ()))
    positions = set()
    condition = point_condition(obs.get("conditions")) if obs.get("source_kind") == "prose" else None
    for entry in obs.get("source_evidence", ()):
        if ("value" not in entry.get("fields", ()) or len(entry.get("matches", ())) > 1
                or len(entry.get("source_matches", ())) > 1):
            continue
        ref = _span(source, {**(entry.get("span") or {}), "quote": evidence_quote(entry)})
        if not ref or point_scope_status(ref["quote"], condition, obs.get("unit")) is False:
            continue
        hit = locate_value(source, obs["value"], ref["start"], ref["end"])
        if hit and occurrence_scope(source, hit, condition, obs.get("unit")) is not False and (not obs.get("citation_evidence") or any(
                s["start"] <= hit["start"] and hit["end"] <= s["end"] for s in cited)):
            positions.add((hit["start"], hit["end"]))
    return sorted(positions)


def _mention(label, spans):
    occurrences = set()
    pattern = literal_name(label)
    for span in spans:
        for hit in re.finditer(pattern, span["quote"]):
            occurrences.add((span["start"] + hit.start(), span["start"] + hit.end()))
    return next(iter(occurrences)) if len(occurrences) == 1 else None


def _subject(source, end, entity_refs, registered):
    label = end.get("label")
    if (not isinstance(label, str) or not label.strip() or end.get("status") != "supported"
            or end.get("name_status") == "unresolved" or end.get("filing_citation_status") == "unverified"):
        return None
    proof = _spans(source, [*end.get("evidence", []), *end.get("identity_evidence", []), *entity_refs])
    if not proof:
        return None
    key = end.get("id")
    obj = registered.get(key)
    # Reuse a model's source-checked assignment of a pronoun or a registered alias.
    # Equal strings produced by different unbound calls are not a document-wide ID.
    basis = end.get("basis")
    resolved_alias = (basis == "scoped_name" and end.get("reason") in {"local_identity", "reusable_alias"}
                      or bool(_spans(source, end.get("identity_evidence", []))))
    if obj and (obj["name"] == label or resolved_alias):
        name = obj["name"] if resolved_alias else label
        identity = ["registered", key, obj.get("scope"), end.get("scope")]
    elif key and basis in {"table_anchor", "explicit_definition"}:
        name = label
        identity = [basis, key, label, end.get("scope")]
    else:
        mention = _mention(label, proof)
        if not mention:
            return None
        name = label
        identity = ["mention", mention, label, end.get("scope")]
    return identity, name, proof


_REFERENCE = re.compile(r"^\s*(?:it\b|its\b|this\b|that\b|该|它|其|上述|前述|此)", re.I)
_OTHER_SUBJECT = re.compile(r"\b(?:and|or|with|versus|beside|near|while)\b|[、,，;；与和及]|以及|或", re.I)


def _adjacent_antecedent(source, obs, refs, sentences, starts, names, table_fallbacks):
    """Recover the preceding mention of the owner already chosen by the extractor."""
    end = obs.get("direct") or {}
    label = end.get("label")
    if (not label or _REFERENCE.match(label) or obs.get("source_kind") != "prose"
            or (obs.get("name_review") or {}).get("candidate_count", 0) > 1):
        return None
    local = _spans(source, [*refs, *end.get("evidence", [])])
    use = {bisect_right(starts, s["start"]) - 1 for s in local}
    if len(use) != 1:
        return None
    pos = use.pop()
    if pos < 1:
        return None
    before, current = sentences[pos - 1], sentences[pos]
    if (not eligible_region(before["start"], current["end"], len(source), table_fallbacks)
            or not _REFERENCE.match(current["quote"]) or any(s["end"] > current["end"] for s in local)
            or "|" in before["quote"] or "|" in current["quote"]
            or not _mention(label, [before]) or _OTHER_SUBJECT.search(before["quote"])):
        return None
    others = [name for name in names if name != label and name not in label]
    if any(re.search(literal_name(name), before["quote"]) for name in others):
        return None
    return before


def _from_observation(source, obs, registered, document, sentences, starts, names, table_fallbacks):
    if (obs.get("filing_disagreement") or obs.get("direct_subject_status") == "conflicting_evidence"
            or obs.get("filing_suppressed")):
        return None
    direct = obs.get("direct") or {}
    options = obs.get("filing_subjects", [obs.get("target") or {}])
    if len(options) != 1:
        return None
    target = options[0]
    refs = _field_refs(obs, {"entity"})
    owner = _subject(source, direct, refs, registered)
    if not owner:
        prior = _adjacent_antecedent(source, obs, refs, sentences, starts, names, table_fallbacks)
        if prior:
            owner = _subject(source, direct, [*refs, prior], registered)
        if not owner:
            return None
    if (target.get("id") == direct.get("id") and target.get("label") == direct.get("label")
            and target.get("status") == "supported" and target.get("filing_citation_status") != "unverified"):
        placed = owner
    else:
        placed = _subject(source, target, [], registered)
        if not placed:
            return None
    # A sample filed under a station remains distinct from the station's own values,
    # and from another sample filed under that same station.
    key = digest([document, "subjects", placed[0], owner[0]])
    basis = target.get("statement_basis") or "unknown"
    return {"action": "identify", "key": key, "label": placed[1], "scope": target.get("scope"),
            "evidence": _spans(source, [*placed[2], *owner[2]]), "statement_basis": basis,
            "reason": "按原文对象位置或已有的具名对象绑定整理"}


def _ids(values, available, description):
    if (not isinstance(values, list) or not all(isinstance(x, str) and x in available for x in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"Invalid {description} in subject identity decision.")
    return values


def _apply_decisions(source, document, observations, decisions, result, *, unread=()):
    seen = set()
    for entry in decisions:
        if not isinstance(entry, dict) or set(entry) - {
                "action", "source_sha256", "observation_ids", "label", "reason", "evidence",
                "fixed_observation_ids", "statement_basis"}:
            raise ValueError("Unexpected key or structure in subject identity decision.")
        ids = _ids(entry.get("observation_ids"), observations, "observation_ids")
        fixed = _ids(entry.get("fixed_observation_ids", []), ids, "fixed_observation_ids")
        action = entry.get("action")
        basis = entry.get("statement_basis", "inferred")
        label, reason = entry.get("label"), entry.get("reason")
        if (entry.get("source_sha256") != document or not ids or seen.intersection(ids)
                or action not in {"identify", "withhold"} or not isinstance(reason, str) or not reason.strip()
                or basis not in {"inferred", "reported"} or action == "withhold" and (fixed or label is not None)):
            raise ValueError("Invalid or overlapping subject identity decision.")
        refs = entry.get("evidence")
        if not isinstance(refs, list) or not refs or any(not _span(source, r) for r in refs):
            raise ValueError("Subject identity decision requires exact source spans.")
        proof = _spans(source, refs)
        if action == "identify" and (not isinstance(label, str) or not label.strip()
                                     or not any(re.search(literal_name(label), r["quote"]) for r in proof)):
            raise ValueError("Subject identity label must occur in the supplied source evidence.")
        key = digest([document, action, sorted(ids), label])
        for oid in ids:
            obs = observations[oid]
            anchors = _spans(source, [*_field_refs(obs, {"entity", "value"}),
                                      *obs.get("citation_evidence", []), *(obs.get("direct") or {}).get("evidence", [])])
            if not any(a["start"] < r["end"] and r["start"] < a["end"] for a in anchors for r in proof):
                raise ValueError("Subject identity evidence does not cover this observation.")
            if unread and action == "identify" and touches_unread(proof, unread):
                continue
            result[oid] = {"action": action, "key": key, "label": label, "scope": None, "reason": reason,
                           "evidence": proof, "fixed": oid in fixed, "statement_basis": basis, "reviewed": True}
        seen.update(ids)


def subject_identities(dataset, source, *, decisions=()):
    """Map published observation IDs to evidence-backed row subjects within this document.

    Unresolved entries are absent. An explicit reviewed withhold removes only the
    observation's prior placement; the caller preserves the underlying observation.
    """
    document = sha256(source.encode("utf-8")).hexdigest()
    if dataset["source_sha256"] != document:
        raise ValueError("Subject organization source does not match the frozen dataset.")
    registered = {obj["object_id"]: obj for obj in dataset["lineage"].get("objects", [])}
    observations = {o["observation_id"]: o for o in dataset["observations"] if o.get("row_ids")}
    table_fallbacks = evidence_exclusions(dataset)
    sentences = list(_sentence_spans(source, table_fallbacks))
    starts = [s["start"] for s in sentences]
    names = {o["name"] for o in registered.values()} | {
        o["direct"]["label"] for o in dataset["observations"] if (o.get("direct") or {}).get("label")}
    result = {}
    for oid, obs in observations.items():
        item = _from_observation(source, obs, registered, document, sentences, starts, names, table_fallbacks)
        if item:
            result[oid] = item
    _apply_decisions(source, document, observations, decisions, result, unread=dataset.get("unread_ranges", ()))
    return result
