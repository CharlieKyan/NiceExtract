"""Project source-backed observations onto the user's subject and result columns."""

from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import re

from .dataset import validate_dataset_options
from .dataset_alternate_reading import alternate_readings
from .dataset_annotations import finalize_annotations, filing_evidence
from .dataset_citation import _sentence_spans
from .dataset_identity import literal_name
from .dataset_owner_reading import disputed_owner, owner_case
from .dataset_resolution_table import incompatible_owner_axis, valid_measurement_cell
from .dataset_statistics import set_statistic_columns
from .dataset_subject_identity import _adjacent_antecedent, _field_refs, _span, _spans, _subject, verified_value_occurrences
from .evidence import is_missing
from .execution import digest
from .filing_evidence import filing_citation_problem
from .value_location import locate_value
from .verification_sources import evidence_exclusions, eligible_region, touches_unread


_PAIR_AXES = {"same_measurement", "shared_scope"}
_CHOICES = {"direct_owner": {"bind", "uncertain", "outside"}, "row_subject": {"bind", "uncertain", "outside"}, "field_fit": {"accept", "exclude"},
            "same_measurement": {"same", "separate"}, "shared_scope": {"shared", "not_shared"}}
_PRIOR_KEYS = ("rows", "subject_label_field", "identity_fields", "row_identity_location",
               "annotation_columns", "statistic_columns")


def _review_index(decisions, source, observations, source_hash, *, unread=()):
    indexed = defaultdict(dict)
    for decision in decisions:
        oid, axis = decision.get("observation_id"), decision.get("axis")
        if (decision.get("source_sha256") != source_hash or oid not in observations or axis not in _CHOICES
                or decision.get("choice") not in _CHOICES[axis] or not decision.get("job_id")):
            raise ValueError("Invalid evidence review decision for this document.")
        refs = decision.get("evidence")
        if not isinstance(refs, list) or not refs or any(not _span(source, r) for r in refs):
            raise ValueError("Evidence review decisions require exact source spans.")
        anchors = _spans(source, [*_field_refs(observations[oid], {"entity", "value"}),
                                  *observations[oid].get("citation_evidence", [])])
        if not _overlap(anchors, refs):
            raise ValueError("Evidence review citations do not cover this observation.")
        other = decision.get("other_observation_id") if axis in _PAIR_AXES else None
        if axis in _PAIR_AXES and (other not in observations or other == oid):
            raise ValueError("Invalid second observation in evidence review decision.")
        key = (axis, other)
        if key in indexed[oid]:
            raise ValueError("Repeated evidence review decision.")
        indexed[oid][key] = decision
    if unread:
        for oid, choices in indexed.items():
            indexed[oid] = {k: v for k, v in choices.items() if not touches_unread(v["evidence"], unread)}
    return indexed


def _overlap(left, right):
    return any(a["start"] < b["end"] and b["start"] < a["end"] for a in left for b in right)


def _selected(endpoints, decision, source):
    if not decision or decision["choice"] != "bind":
        return None
    matches = [e for e in endpoints if e.get("id") == decision.get("target_id")
               and e.get("label") == decision.get("label") and e.get("label")
               and e.get("status") != "contradicted" and e.get("field_applicability") != "excluded"
               and e.get("reason") not in {"name_overlap", "different", "different_from"}]
    for end in matches:
        proof = _spans(source, end.get("evidence", ()))
        if (end.get("scope") == decision.get("scope") and _overlap(proof, decision["evidence"])):
            return {**end, "status": "supported"}
    return None


def _names(spans, label):
    return bool(label and any(re.search(literal_name(label), r["quote"]) for r in spans))


def _owner_evidence(obs, direct, source, registry, local_context):
    sentences, starts, names, damaged = local_context
    path = obs.get("table_context") or {}
    fields = ([path.get("owner")] if obs.get("source_kind") == "table" else _field_refs(obs, {"entity"}))
    local = _spans(source, fields)
    if not local and obs.get("source_kind") == "prose":
        local = _spans(source, _field_refs(obs, {"value"}))
    owner = _subject(source, direct, local, registry)
    if not owner:
        return None
    canonical = owner[1]
    if _names(local, canonical):
        return owner
    alias_refs = _spans(source, direct.get("identity_evidence", []))
    for alias in [direct.get("label"), obs.get("entity"), *direct.get("alias_names", [])]:
        if alias != canonical and _names(local, alias):
            if any(_names([s], canonical) and _names([s], alias) for s in alias_refs):
                return owner
    # If the extraction uses a pronoun, recover only the source's unambiguous
    # adjacent antecedent, under the same document/table boundary rules.
    prior = _adjacent_antecedent(source, obs, local, sentences, starts, names, damaged)
    if prior and _names([prior], canonical):
        return owner[0], canonical, _spans(source, [*owner[2], prior])
    return None


def _disposition(obs, source, registry, review, human, context, identities, indexed_evidence, edges,
                 local_context, row_subject, subject_definition):
    """Return a supported direct/target pair or an explicit reason the fact stays in detail."""
    if is_missing(obs.get("value")):
        return "excluded", "missing_value", None
    if obs.get("field_excluded") or obs.get("target_match") == "unsupported":
        return "excluded", "field_mismatch", None
    if obs.get("filing_suppressed") or (human and human["action"] == "withhold"):
        return "excluded", "withheld", None
    if obs.get("corroborates"):
        return "duplicate", "corroborating_mention", None
    direct_vote = review.get(("direct_owner", None))
    row_vote = review.get(("row_subject", None))
    disagreement = obs.get("filing_disagreement") or {}
    direct_conflict = obs.get("direct_subject_status") == "conflicting_evidence"
    row_conflict = (obs.get("row_relation_conflict") or disagreement and
                    (not direct_conflict or any(k in disagreement for k in ("previous_target", "first_pass", "selected_target"))))
    if (disagreement.get("field_applicability") or direct_conflict and not direct_vote
            or row_conflict and not row_vote):
        return "pending", "conflicting_attribution", None
    value_refs = _spans(source, _field_refs(obs, {"value"}))
    damaged = local_context[3]
    if any(not eligible_region(r["start"], r["end"], len(source), damaged) for r in value_refs):
        return "pending", "damaged_table_evidence", None
    if obs.get("citation_status") == "unverified" or len(verified_value_occurrences(source, obs)) != 1:
        return "pending", "value_evidence_missing", None
    path = obs.get("table_context") or {}
    if obs.get("source_kind") == "table" and not valid_measurement_cell(source, obs):
        return "pending", "incomplete_cell_path", None
    fit = obs.get("fit") or {}
    field = review.get(("field_fit", None))
    jobs = []
    if fit.get("status") == "contradicted" or field and field["choice"] == "exclude":
        return "excluded", "field_mismatch", None
    if (obs.get("field_type_status") == "excluded" or obs.get("field_applicability") == "excluded"):
        return "excluded", "field_mismatch", None
    if (obs.get("fit_blockers") or obs.get("field_type_status") == "review" or fit.get("status") != "supported"):
        if (not field or field["choice"] != "accept" or not _overlap(value_refs, field["evidence"])
                or obs.get("fit_blockers") or obs.get("field_type_status") == "review"):
            return "pending", "field_fit_unresolved", None
        jobs.append(field["job_id"])
    direct = obs.get("direct") or {}
    sentences, starts, _, damaged = local_context
    explicit, offered, context_refs = owner_case(source, obs, registry, sentences, starts, damaged)
    owner = None
    if (not direct_vote and direct.get("status") == "supported" and
            (explicit or direct.get("basis") not in {None, "model_proposed", "extraction_assignment"}
             and obs.get("source_kind") != "table" and not disputed_owner(direct, offered, context_refs))):
        owner = _owner_evidence(obs, direct, source, registry, local_context)
    if not owner:
        selected_owner = _selected(offered, direct_vote, source)
        if selected_owner is None:
            return "pending", "direct_owner_unresolved", None
        direct = selected_owner
        jobs.append(review["direct_owner", None]["job_id"])
        owner = _owner_evidence(obs, direct, source, registry, local_context)
        if not owner and obs.get("source_kind") == "prose":
            # A referent can be named in the adjacent antecedent, outside the
            # extractor's entity quote. Require the reviewed original context.
            named = [s for s in context_refs if _names([s], direct["label"]) and _overlap([s], direct_vote["evidence"])]
            if named:
                owner = _subject(source, direct, named, registry)
        if not owner:
            return "pending", "direct_owner_unresolved", None
    options = obs.get("filing_subjects", [obs.get("target") or {}])
    if row_vote and row_vote.get("requires_direct_id"):
        parent = review.get(("direct_owner", None))
        if (not parent or row_vote["requires_direct_id"] != direct["id"]
                or row_vote.get("requires_direct_job_id") != parent["job_id"]):
            row_vote = None
    selected = None
    if row_vote:
        alternatives = [*options, direct, *obs.get("candidates", []), *obs.get("related", []), obs.get("target") or {}]
        for edge in edges.get(direct.get("id"), []):
            parent = registry.get(edge.get("target_id"))
            refs = [indexed_evidence[k] for k in edge.get("evidence_ids", []) if k in indexed_evidence]
            if parent and parent.get("is_table_subject") and refs:
                alternatives.append({"id": parent["object_id"], "label": parent["name"], "scope": parent.get("scope"),
                                     "evidence": refs, "relation_evidence": refs})
        selected = _selected(alternatives, row_vote, source)
        if selected:
            # A question may have reopened an explicit identifier definition outside the
            # extraction's short quote. Only the chosen option's cited passages travel here.
            links = [r for r in row_vote["evidence"]
                     if re.search(literal_name(selected["label"]), r["quote"])
                     and re.search(literal_name(direct["label"]), r["quote"])]
            if links:
                selected["relation_evidence"] = [*selected.get("relation_evidence", []), *links]
    if human and human["action"] == "identify":
        target = {"id": human["key"], "label": human["label"], "scope": human.get("scope"),
                  "status": "supported", "evidence": human["evidence"]}
    elif row_vote and not selected:
        return "pending", "row_subject_unresolved", None
    elif selected:
        target = selected
        jobs.append(row_vote["job_id"])
    elif len(options) == 1:
        target = options[0]
        if direct_vote and direct["id"] != (obs.get("direct") or {}).get("id"):
            if (target.get("id") == (obs.get("direct") or {}).get("id")
                    and target.get("label") == (obs.get("direct") or {}).get("label")
                    and registry.get(direct["id"], {}).get("is_table_subject") is True):
                target = direct
            else:
                return "pending", "row_subject_unresolved", None
    else:
        target = None
    if not target or not target.get("id") or not target.get("label") or obs.get("filing_target_missing") and not selected:
        return "pending", "row_subject_unresolved", None
    if target.get("field_applicability") == "excluded":
        return "excluded", "field_mismatch", None
    if target.get("field_applicability") == "uncertain" or target.get("filing_citation_status") == "unverified":
        return "pending", "row_subject_unresolved", None
    obj = registry.get(target["id"], {})
    collective = (path.get("scope") == "group" or target.get("members") or obs.get("purpose") == "aggregate"
                  or obj.get("kind") in {"group", "series", "type"})
    # An individual registered as a row subject does not turn a collective reading
    # into an individual result. A requested named group can retain its own statistic.
    if collective and not (obj.get("kind") in {"group", "series", "type"} and obj.get("is_table_subject")):
        return "group_only", "collective_scope", None
    if (obj.get("is_table_subject") is False and
            not (target is selected and obj.get("semantic_status") == "model_proposed")):
        return "pending", "row_subject_outside_task", None
    same = direct.get("id") == target["id"] and direct.get("label") == target["label"]
    if same and incompatible_owner_axis(path, row_subject, [subject_definition]):
        return "pending", "row_subject_outside_task", None
    refs = _spans(source, filing_evidence(target, indexed_evidence))
    if human:
        placed = (["reviewed", target["id"]], target["label"], refs)
    elif same:
        placed = owner
    else:
        placed = _subject(source, {**target, "evidence": refs}, (), registry)
        relation = _spans(source, target.get("relation_evidence", []))
        if not relation and (obs.get("associated_row") or target is selected):
            relation = refs
        if (not relation or not placed or filing_citation_problem(source, {
                "target": target["label"], "status": "located",
                "evidence": [r for r in target.get("relation_evidence", refs) if isinstance(r, dict)],
        }, {**obs, "entity": direct["label"]})):
            return "pending", "relation_unresolved", None
    if not placed or not _names(placed[2], placed[1]):
        return "pending", "row_subject_unresolved", None
    endpoint_refs = _spans(source, [*owner[2], *placed[2], *refs])
    if any(not eligible_region(r["start"], r["end"], len(source), damaged) for r in endpoint_refs):
        return "pending", "damaged_table_evidence", None
    row_subject = {"id": target["id"], "label": placed[1], "direct_id": direct.get("id"),
                   "direct_label": owner[1], "direct_scope": direct.get("scope"), "scope": target.get("scope"),
                   "key": digest([placed[0], owner[0]]), "target_key": digest(placed[0]),
                   "evidence": endpoint_refs, "route": "jev_decision" if jobs else
                   ("direct_source" if same and not human else "source_link"), "job_ids": jobs}
    if obs.get("field") in identities:
        return "identity", "identity_field", row_subject
    if obs.get("field") in context:
        return "context", "context_field", row_subject
    return "included", "supported_result", row_subject


def _restore(dataset):
    data = deepcopy(dataset)
    data.pop("research_projection", None)
    projection = data.pop("formal_projection", None)
    if projection:
        prior = projection["prior_projection"]
        for key in _PRIOR_KEYS:
            data.pop(key, None)
        data.update(prior["dataset"])
        data["lineage"]["rows"] = prior["lineage_rows"]
        added = set(projection.get("additional_readings", ()))
        if added:
            data["observations"] = [o for o in data["observations"] if o["observation_id"] not in added]
        for obs in data["observations"]:
            if "research_original_use" in obs:
                obs["measurement_use"] = obs.pop("research_original_use")
            obs.pop("research_use_evidence", None)
            for key in ("formal_status", "formal_reason", "formal_subject", "formal_duplicate_of", "formal_route",
                        "research_status", "research_reason", "research_subject", "research_duplicate_of"):
                obs.pop(key, None)
            obs["row_ids"], obs["delivery"] = prior["placement"][obs["observation_id"]]
    return data


def pre_formal_dataset(dataset):
    """Recover the original evidence view for a new review or a different row contract."""
    return _restore(dataset)


def _occasion(obs):
    return (obs.get("conditions"), obs.get("statistic"), obs.get("statistic_kind"),
            obs.get("measurement_use"), obs.get("purpose"))


def _same_target(a, b):
    return a["key"] == b["key"]


def _pair_decision(oid, other, axis, reviews, source, by_id):
    pair = reviews[oid].get((axis, other))
    if not pair and axis == "same_measurement":
        pair = reviews[other].get((axis, oid))
    if pair and all(_overlap(pair["evidence"], _spans(source, _field_refs(by_id[key], {"value", "entity"})))
                    for key in (oid, other)):
        return pair["choice"]
    return None


def _row_groups(by_id, subjects, reviews, source):
    detected = defaultdict(list)
    fixed, contextual = [], []
    for oid, subject in subjects.items():
        obs = by_id[oid]
        if obs["formal_status"] == "identity":
            continue
        if obs["formal_status"] == "context":
            contextual.append(oid)
            continue
        if (obs.get("property_scope") == "object" and not obs.get("conditions") and not obs.get("statistic")
                and obs.get("statistic_kind") in {None, "point", "value"}
                and obs.get("purpose") in {None, "unspecified"}):
            fixed.append(oid)
            continue
        # Only a structural source record permits automatic pairing of separate readings.
        group = obs.get("record_group")
        record = ("record", digest(group)) if group else ("reading", oid)
        # A subject mention can be reused within the same record, but identical names in
        # different source scopes are not evidence of the same subject.
        detected[(subject["key"], record, _occasion(obs))].append(oid)
    groups = []
    for members in detected.values():
        if (len({by_id[k]["field"] for k in members}) != len(members) or
                any(_pair_decision(a, b, "same_measurement", reviews, source, by_id) == "separate"
                    for i, a in enumerate(members) for b in members[i + 1:])):
            groups.extend([k] for k in members)
        else:
            groups.append(members)

    # A source-verified pair can join two records only if every cross-pair is
    # compatible; A~B and B~C do not by themselves establish A~C.
    merged = []
    merge_candidates = {k for oid, options in reviews.items() for (axis, other), verdict in options.items()
                        if axis == "same_measurement" and verdict["choice"] == "same" for k in (oid, other)}
    for group in groups:
        if merge_candidates.isdisjoint(group):
            merged.append(group)
            continue
        possible = [prior for prior in merged if
                    all(_same_target(subjects[a], subjects[b]) and by_id[a]["field"] != by_id[b]["field"]
                        and all(x == y or x in (None, "unspecified") or y in (None, "unspecified")
                                for x, y in zip(_occasion(by_id[a]), _occasion(by_id[b]), strict=True))
                        and _pair_decision(a, b, "same_measurement", reviews, source, by_id) == "same"
                        for a in prior for b in group)]
        if len(possible) == 1:
            possible[0].extend(group)
        else:
            merged.append(group)
    # Attach object-wide facts only on the identical attested owner and target. A
    # field name configured as fixed, on its own, is not a scope statement.
    bases = [tuple(group) for group in merged]
    fixed_counts = Counter((subjects[o]["key"], by_id[o]["field"]) for o in fixed)
    for oid in fixed:
        attached = False
        for base, members in zip(bases, merged, strict=True):
            if any(by_id[oid]["field"] == by_id[k]["field"] for k in members):
                continue
            same_owner = (fixed_counts[subjects[oid]["key"], by_id[oid]["field"]] == 1
                          and all(_same_target(subjects[oid], subjects[k]) for k in base))
            pair_choices = [_pair_decision(oid, k, "shared_scope", reviews, source, by_id) for k in base]
            shared_proof = (all(subjects[oid]["target_key"] == subjects[k]["target_key"] for k in base)
                            and all(c == "shared" for c in pair_choices))
            if (same_owner or shared_proof) and "not_shared" not in pair_choices:
                members.append(oid)
                attached = True
        if not attached:
            merged.append([oid])
            bases.append((oid,))
    # A contextual reading may lack its own condition columns or a measurement
    # statistic. Attach it only to one unambiguous source record with this owner.
    for oid in contextual:
        obs = by_id[oid]
        record = obs.get("record_group")
        if not record:
            continue
        matches = [group for group in merged if
                   all(by_id[k]["field"] != obs["field"] for k in group)
                   and any(by_id[k].get("record_group") == record
                           and _same_target(subjects[oid], subjects[k])
                           and (not obs.get("conditions") or obs["conditions"] == by_id[k].get("conditions"))
                           for k in group)]
        if len(matches) == 1:
            matches[0].append(oid)
    return merged


def _shared_groups(groups, by_id, subjects, reviews, source):
    """Present one explicitly distributed fact on the particular member rows it covers."""
    for oid, votes in reviews.items():
        obs = by_id[oid]
        if (obs["formal_status"] != "group_only" or obs.get("purpose") in {"aggregate", "reported_mean"}
                or obs.get("statistic") or obs.get("statistic_kind") not in {None, "value", "point"}
                or obs.get("property_scope") == "occasion"):
            continue
        for (axis, other), vote in votes.items():
            if axis != "shared_scope" or vote["choice"] != "shared" or other not in subjects:
                continue
            if _pair_decision(oid, other, axis, reviews, source, by_id) != "shared":
                continue
            # Require an original assertion mentioning this member alongside the
            # shared value. Separate mentions elsewhere in the packet do not suffice.
            owner = subjects[other]["direct_label"]
            refs = _spans(source, _field_refs(obs, {"entity", "value"}))
            if not any(re.search(literal_name(owner), ref["quote"]) and
                       locate_value(source, obs["value"], ref["start"], ref["end"]) for ref in refs):
                continue
            for group in groups:
                if other in group and all(by_id[k]["field"] != obs["field"] for k in group):
                    group.append(oid)


def project_formal_rows(dataset, source, *, subject_label_field, context_fields=(), decisions=()):
    """Build one evidence-linked view; preserve every observation and its previous placement."""
    source_hash = sha256(source.encode("utf-8")).hexdigest()
    if source_hash != dataset.get("source_sha256"):
        raise ValueError("Formal projection source differs from the frozen dataset.")
    data = _restore(dataset)
    identities = list(dict.fromkeys([subject_label_field, *data.get("identity_fields", [])]))
    validate_dataset_options(data["schema"], subject_label_field=subject_label_field, identity_fields=identities,
                             row_policy="formal", context_fields=context_fields)
    damaged = evidence_exclusions(data)
    sentences = list(_sentence_spans(source, damaged))
    additions = alternate_readings(source, data, identities, context_fields)
    data["observations"].extend(additions)
    prior = {"dataset": {k: data[k] for k in _PRIOR_KEYS if k in data},
             "lineage_rows": data["lineage"]["rows"],
             "placement": {o["observation_id"]: [o["row_ids"], o["delivery"]] for o in data["observations"]}}
    by_id = {o["observation_id"]: o for o in data["observations"]}
    if len(by_id) != len(data["observations"]):
        raise ValueError("Formal projection requires unique observation IDs.")
    unread = data.get("unread_ranges", ())
    reviews = _review_index(decisions, source, by_id, source_hash, unread=unread)
    from .dataset_subject_identity import _apply_decisions
    human = {}
    _apply_decisions(source, source_hash, by_id, data.get("subject_organization", {}).get("decisions", []),
                     human, unread=unread)
    registry = {o["object_id"]: o for o in data["lineage"].get("objects", [])}
    citations = {r["evidence_id"]: r for r in data["lineage"].get("evidence", [])}
    edges = defaultdict(list)
    for edge in data["lineage"].get("relations", []):
        if edge.get("predicate") in {"member_of", "sample_of", "part_of", "used_in", "alias_of", "same_as"}:
            edges[edge.get("source_id")].append(edge)
    subjects = {}
    occurrences = {}
    names = {o["name"] for o in registry.values()} | {
        o["direct"]["label"] for o in by_id.values() if (o.get("direct") or {}).get("label")}
    local_context = (sentences, [s["start"] for s in sentences], names, damaged)
    for oid, obs in by_id.items():
        state, reason, subject = _disposition(obs, source, registry, reviews[oid], human.get(oid), context_fields,
                                              identities, citations, edges, local_context, data.get("row_subject") or "",
                                              data["field_definitions"][subject_label_field])
        obs.update(formal_status=state, formal_reason=reason, row_ids=[], delivery="detail")
        if subject:
            if state == "included":
                key = digest([obs["field"], obs["value"], obs.get("unit"), obs.get("conditions"), obs.get("purpose"),
                              obs.get("statistic"), verified_value_occurrences(source, obs)])
                occurrence = (subject["key"], key)
                if occurrence in occurrences:
                    obs.update(formal_status="duplicate", formal_reason="same_source_occurrence",
                               formal_duplicate_of=occurrences[occurrence])
                    continue
                occurrences[occurrence] = oid
            obs["formal_subject"] = {k: v for k, v in subject.items() if k not in {"key", "target_key"}}
            obs["formal_route"] = subject["route"]
            subjects[oid] = subject
    data["rows"] = []
    data["lineage"]["rows"] = []
    data["subject_label_field"] = subject_label_field
    data["identity_fields"] = identities
    data["row_identity_location"] = "schema_columns"
    original_proofs = {p["row_id"]: p for p in prior["lineage_rows"]}
    groups = _row_groups(by_id, subjects, reviews, source)
    _shared_groups(groups, by_id, subjects, reviews, source)
    for members in groups:
        results = [k for k in members if by_id[k]["formal_status"] == "included"]
        if not results:
            continue
        row = dict.fromkeys(data["schema"])
        cells = {}
        subject = subjects[results[0]]
        for oid in members:
            obs = by_id[oid]
            row[obs["field"]] = obs["value"]
            cells[obs["field"]] = [oid]
        row[subject_label_field] = subject["label"]
        cells[subject_label_field] = list(results)
        for key in identities[1:]:
            alternatives = defaultdict(list)
            for oid in results:
                for rid in prior["placement"][oid][0]:
                    for witness in original_proofs[rid]["cells"].get(key, ()):
                        value = by_id[witness]
                        if (value["field"] == key and value["formal_status"] == "identity" and
                                _same_target(subjects[witness], subjects[oid])):
                            alternatives[value["value"]].append(witness)
            if len(alternatives) == 1:
                row[key], witnesses = next(iter(alternatives.items()))
                cells[key] = list(dict.fromkeys(witnesses))
        if any(is_missing(row[k]) for k in identities):
            continue
        ids = list(dict.fromkeys(k for values in cells.values() for k in values))
        row_id = "row-" + digest([source_hash, "formal-v1", subject["key"], ids])[:24]
        data["rows"].append(row)
        data["lineage"]["rows"].append({
            "row_id": row_id, "subject_label": subject["label"], "subject_id": subject["id"],
            "scope": subject["scope"], "cells": cells, "observations": ids, "status": "已确认", "delivery": "confirmed",
            "context": list(dict.fromkeys(by_id[k]["conditions"] for k in ids if by_id[k].get("conditions"))),
            "original_row_ids": list(dict.fromkeys(r for k in ids for r in prior["placement"][k][0])),
        })
        for oid in ids:
            by_id[oid]["row_ids"].append(row_id)
            by_id[oid]["delivery"] = "confirmed"
    for obs in by_id.values():
        if obs["formal_status"] == "group_only" and obs["row_ids"]:
            obs.update(formal_status="included", formal_reason="explicit_member_scope")
    for obs in by_id.values():
        if obs["formal_status"] == "included" and not obs["row_ids"]:
            obs.update(formal_status="pending", formal_reason="composite_identity_incomplete")
    set_statistic_columns(data)
    finalize_annotations(data)
    for proof in data["lineage"]["rows"]:
        subject_refs = []
        for oid in proof["cells"][subject_label_field]:
            endpoint = subjects[oid]
            subject_refs.append({"observation_id": oid, "subject_id": endpoint["id"], "value": endpoint["label"],
                                 "direct_subject_id": endpoint["direct_id"], "direct_label": endpoint["direct_label"],
                                 "statement_basis": by_id[oid].get("statement_basis", "unknown"),
                                 "citation_status": "located", "evidence": endpoint["evidence"]})
        proof["subject_annotations"] = subject_refs
        proof["cell_annotations"][subject_label_field] = subject_refs
    from .dataset_formal_routes import set_cell_routes
    set_cell_routes(data, source, by_id, decisions)
    # Raw-only archives may have no registered objects. Keep literal subject-column
    # mentions addressable even when a name is all the author reported.
    mentions = []
    for oid, obs in by_id.items():
        if obs["field"] != subject_label_field or is_missing(obs.get("value")):
            continue
        refs = [r for r in _spans(source, _field_refs(obs, {"value"}))
                if _names([r], obs["value"]) and eligible_region(r["start"], r["end"], len(source), damaged)]
        if refs:
            mentions.append({"label": obs["value"], "observation_id": oid, "evidence": refs})
    data["formal_projection"] = {"protocol": "formal-v1", "subject_label_field": subject_label_field,
                                 "context_fields": list(context_fields), "decisions": deepcopy(list(decisions)),
                                 "subject_mentions": mentions,
                                 "counts": dict(Counter(o["formal_status"] for o in by_id.values())),
                                 "prior_projection": prior}
    if additions:
        data["formal_projection"]["additional_readings"] = [o["observation_id"] for o in additions]
    return data
