"""Build closed questions about frozen observations using original, addressable evidence."""

from collections import defaultdict
from bisect import bisect_right
from functools import lru_cache
from hashlib import sha256
import json
import re

from .dataset_citation import _sentence_spans
from .dataset_identity import literal_name
from .dataset_owner_reading import disputed_owner, owner_case
from .dataset_resolution_table import incompatible_owner_axis, valid_measurement_cell
from .dataset_subject_identity import _field_refs, _span
from .dataset_supplement_packs import _value_anchors
from .execution import digest
from .value_location import locate_value
from .verification_sources import evidence_exclusions, eligible_region


PROTOCOL = "jev-evidence-questions-v2.3"
DISPATCH_REVISION = "evidence-dispatch-v4"
AXES = ("direct_owner", "row_subject", "field_fit", "same_measurement", "shared_scope")
_ASK = {
    "direct_owner": ("Read the original clause or table path at value_locations. Which object bears this exact "
                     "reading there? Compare all offered names against the source, distinguishing settings, "
                     "responses and comparators. Choose outside when the source assigns the value elsewhere, "
                     "or uncertain when it does not distinguish the owners."),
    "row_subject": "Which requested row subject is explicitly connected to this reading? Trace the unique identifier through cited definitions or table headers. Keep the measured object and its level distinct from the filing subject.",
    "field_fit": "Does this literal reading answer the requested field definition? Check the measured property, unit, denominator, statistic and conditions. A related value or a component measurement cannot establish an overall average.",
    "same_measurement": "Do these two reports describe the same individual measurement occasion? Matching labels or values are insufficient. Compare the instance, sample, time, conditions and table row or column.",
    "shared_scope": "Does the original statement explicitly apply this first property to the second observation's instance and conditions? A group average, comparison or a general description without stated coverage does not establish individual coverage.",
}
_OUTCOMES = {
    "field_fit": {"accept": "The original source explicitly supports the requested field.", "exclude": "The literal reading represents another property, role or statistic."},
    "same_measurement": {"same": "Both readings are from the same measured instance and conditions.", "separate": "The measurements are distinguished by their instance, time or conditions."},
    "shared_scope": {"shared": "The property explicitly applies to this other instance and scope.", "not_shared": "The statement is an aggregate, gives an exception, or explicitly excludes this scope."},
}
_NO_ANSWER = {"uncertain": "The source does not establish a unique answer.",
              "outside": "The offered assignments fall outside the task or source."}


def _spans(source, refs):
    spans = {}
    for ref in refs:
        checked = _span(source, ref)
        if checked:
            spans[checked["start"], checked["end"]] = checked
    return [spans[key] for key in sorted(spans)]


def _evidence(source, obs, sentences, starts):
    table = obs.get("table_context") or {}
    value_refs = _value_anchors(source, obs)
    if table.get("value"):
        value_refs.append(table["value"])
    refs = [*value_refs, *_field_refs(obs, {"entity", "unit", "conditions"}),
            *obs.get("citation_evidence", []), *obs.get("evidence", []),
            table.get("owner"), table.get("owner_role"), *table.get("headers", []),
            *table.get("context", [])]
    anchors = [s for s in _spans(source, value_refs)
               if locate_value(source, obs.get("value"), s["start"], s["end"])]
    if obs.get("source_kind") == "prose":
        for anchor in anchors:
            pos = bisect_right(starts, anchor["start"]) - 1
            if pos >= 0 and anchor["end"] <= sentences[pos]["end"]:
                refs.append(sentences[pos])
    return _spans(source, refs), anchors


def _index(data, sentences):
    lineage = data["lineage"]
    objects = {o["object_id"]: o for o in lineage.get("objects", [])}
    citations = {s["evidence_id"]: s for s in lineage.get("evidence", [])}
    edges = defaultdict(list)
    for edge in lineage.get("relations", []):
        if edge.get("predicate") in {"member_of", "sample_of", "part_of", "used_in", "same_as", "alias_of"}:
            edges[edge.get("source_id")].append(edge)
    @lru_cache(maxsize=512)
    def paired_mentions(first, second):
        # Reopen a definition or cross-reference about two already proposed names. The scorer
        # still has to decide what relationship the passage expresses. Do not select the first hit.
        names = [re.compile(literal_name(name)) for name in (first, second)]
        found = []
        for sentence in sentences:
            if "|" not in sentence["quote"] and all(p.search(sentence["quote"]) for p in names):
                found.append(sentence)
                if len(found) > 3:
                    return []
        return found
    return objects, citations, edges, paired_mentions


def _endpoints(source, obs, axis, refs, index, *, chosen=None):
    objects, citations, edges, paired_mentions = index
    direct = chosen or obs.get("direct") or {}
    role = obs.get("target") or {}
    if axis == "direct_owner":
        ends = obs.get("_offered_owners", [direct, *direct.get("name_candidates", []), *obs.get("candidates", [])])
    else:
        ends = [role, *obs.get("filing_subjects", []), *obs.get("candidates", []), *obs.get("related", [])]
        registered = objects.get(direct.get("id"), {})
        if registered.get("is_table_subject") and registered.get("name") == direct.get("label"):
            ends.append(direct)
        # A cited document relation can bridge an observed ID and a separately defined row subject.
        for edge in edges.get(direct.get("id"), []):
            obj = objects.get(edge["target_id"])
            links = [citations[k] for k in edge.get("evidence_ids", []) if k in citations]
            if obj and obj.get("is_table_subject") and _spans(source, links):
                ends.append({"id": obj["object_id"], "label": obj["name"], "scope": obj.get("scope"),
                             "evidence": [*links, *(citations[k] for k in obj.get("mention_evidence_ids", []) if k in citations)]})
    options = {}
    incompatible = {e.get("id") for e in ends if (e.get("reason") in {"different", "different_from"}
                    or e.get("status") in {"unsupported", "contradicted"} or e.get("field_applicability") == "excluded")}
    for end in ends:
        name, key = end.get("label"), end.get("id")
        if (not isinstance(name, str) or not name.strip() or not isinstance(key, str)
                or not key or key in incompatible):
            continue
        if axis == "row_subject" and obs.get("_excluded_row_axis") and key == direct.get("id"):
            continue
        evidence = _spans(source, [*end.get("evidence", []), *end.get("relation_evidence", []),
                                    *end.get("identity_evidence", [])])
        intermediate = direct.get("label")
        if (axis == "row_subject" and intermediate and intermediate != name and
                any(re.search(literal_name(intermediate), s["quote"]) for s in refs) and
                not any(re.search(literal_name(intermediate), s["quote"]) and re.search(literal_name(name), s["quote"])
                        for s in evidence)):
            evidence = _spans(source, [*evidence, *paired_mentions(intermediate, name)])
        pattern = literal_name(name)
        named = [s for s in evidence if re.search(pattern, s["quote"])]
        if not named and key == direct.get("id"):
            named = [s for s in refs if re.search(pattern, s["quote"])]
        if not named or end.get("reason") == "name_overlap":
            continue
        if chosen and chosen["id"] != key and not any(
                re.search(literal_name(chosen["label"]), s["quote"]) for s in named):
            continue
        # A name mentioning only itself elsewhere in the document is no connecting evidence.
        if not any(s["start"] < r["end"] and r["start"] < s["end"] for s in named for r in refs):
            if (axis != "row_subject" or not intermediate or
                    not any(re.search(literal_name(intermediate), s["quote"]) for s in named) or
                    not any(re.search(literal_name(intermediate), s["quote"]) for s in refs)):
                continue
        scope = end.get("scope")
        option_id = "subject_" + digest([key, name, scope])[:16]
        prior = options.get(option_id, {}).get("evidence", [])
        options[option_id] = {"choice": "bind", "target_id": key, "label": name, "scope": scope,
                              "description": name + (f" ({scope})" if scope else ""),
                              "evidence": _spans(source, [*prior, *evidence, *named])}
    return options


def _reading(obs):
    return {key: obs[key] for key in ("observation_id", "field", "value", "unit", "conditions", "statistic", "entity")
            if obs.get(key) is not None}


def _packet(data, source, obs, axis, refs, anchors, options, *, other=None, dependency=None, chosen=None):
    oid = obs["observation_id"]
    other_id = other and other["observation_id"]
    evidence = _spans(source, [*refs, *(s for o in options.values() for s in o.get("evidence", []))])
    labelled = [{**s, "evidence_id": "e_" + digest([data["source_sha256"], s["start"], s["end"]])[:16]} for s in evidence]
    guards = []
    if not anchors:
        guards.append("missing_value_span")
    if any(not eligible_region(s["start"], s["end"], len(source), evidence_exclusions(data))
           for s in labelled):
        guards.append("damaged_table_evidence")
    if len(options) > 6:
        guards.append("too_many_candidates")
    if not options:
        guards.append("no_supported_candidates")
    direct = obs.get("direct") or {}
    if (axis == "direct_owner" and options and direct.get("id") and direct.get("status") == "supported"
            and not any(o.get("target_id") == direct["id"] for o in options.values())):
        guards.append("missing_proposed_owner_evidence")
    if axis == "direct_owner" and len(options) < 2 and any(
            re.search(r"\b(?:former|latter|respectively)\b|前者|后者|分别", s["quote"], re.I) for s in refs):
        guards.append("missing_reference_alternative")
    if axis in {"direct_owner", "row_subject"}:
        for option in options.values():
            scope = option.get("scope")
            if (scope and sum(o["label"] == option["label"] for o in options.values()) > 1
                    and not any(str(scope) in s["quote"] for s in option["evidence"])):
                guards.append("unwitnessed_scope")
                break
    if any(measured and measured.get("source_kind") == "table" and not valid_measurement_cell(source, measured)
           for measured in (obs, other)):
        guards.append("incomplete_cell_path")
    subject_field = data.get("subject_label_field")
    evidence_ids = {(s["start"], s["end"]): s["evidence_id"] for s in labelled}
    state = {"task": data.get("row_subject"), "subject_field": subject_field,
             "subject_definition": data["field_definitions"][subject_field],
             "field_definition": data["field_definitions"][obs["field"]], "reading": _reading(obs),
             "evidence": labelled}
    if chosen:
        state["measured_object"] = {"id": chosen["id"], "name": chosen["label"], "scope": chosen["scope"],
                                    "references": [evidence_ids[s["start"], s["end"]] for s in chosen["evidence"]]}
    if axis in {"row_subject", "direct_owner"}:
        # Neither the proposed owner nor the extractor's prose about conditions
        # is independent source material for this ownership question.
        state["reading"].pop("entity", None)
        state["reading"].pop("conditions", None)
        readings = _spans(source, [hit for a in anchors
                          if (hit := locate_value(source, obs["value"], a["start"], a["end"]))])
        state["value_locations"] = readings
        state["subject_candidates"] = {
            k: {"name": o["label"], "id": o["target_id"], "scope": o["scope"],
                "references": [evidence_ids[s["start"], s["end"]] for s in o["evidence"]]}
            for k, o in sorted(options.items())}
        if axis == "direct_owner":
            # Decide who bears this occurrence before asking where to file it.
            # A proposed field (e.g. outlet pressure) can itself suggest the wrong owner.
            state = {"reading": {k: obs[k] for k in ("value", "unit") if obs.get(k) is not None},
                     "value_locations": readings, "evidence": labelled,
                     "subject_candidates": state["subject_candidates"]}
    for measured, path_name in ((obs, "cell_path"), (other, "other_cell_path")):
        table = (measured or {}).get("table_context")
        if not table:
            continue
        state[path_name] = {k: table[k] for k in ("axis", "scope", "table_start") if k in table}
        for k in ("owner", "owner_role", "value", "headers", "context"):
            raw = table.get(k)
            selected = _spans(source, raw if isinstance(raw, list) else [raw])
            ids = [evidence_ids[v["start"], v["end"]] for v in selected]
            if ids:
                state[path_name][k] = ids
    if other:
        state["other_reading"] = _reading(other)
        state["other_field_definition"] = data["field_definitions"][other["field"]]
    serialized = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf8")) > 6400:
        guards.append("evidence_exceeds_prompt_limit")
    qid = "q_" + digest([PROTOCOL, data["source_sha256"], axis, oid, other_id, dependency, list(evidence_ids.values()),
                         sorted(options), data["field_definitions"][obs["field"]]])[:24]
    criteria = {k: o["description"] for k, o in sorted(options.items())}
    criteria.update(_NO_ANSWER)
    if axis == "direct_owner":
        criteria["outside"] = "The excerpt attributes this reading to an object outside the offered names."
    request = {"state": serialized, "questions": {"disposition": {
        "type": "choice", "instructions": _ASK[axis], "criteria": criteria}}}
    return {"observation_id": oid, "other_observation_id": other_id, "axis": axis, "question_id": qid,
            "dispatch_revision": DISPATCH_REVISION,
            "evidence": labelled, "reading_evidence_ids": [evidence_ids[s["start"], s["end"]] for s in refs],
            "options": options, "request": request, "guards": guards, "depends_on": dependency}


def _competing_choices(options):
    return len({(v["target_id"], v.get("scope")) for v in options.values()}) > 1


def _individual_questions(data, source, obs, refs, anchors, index, axes, doubts):
    reason = obs.get("formal_reason")
    if reason in {"value_evidence_missing", "composite_identity_incomplete", "collective_scope"}:
        return
    direct = obs.get("direct") or {}
    direct_settled = (obs.get("_explicit_owner") and direct.get("status") == "supported" or
                      reason in {"row_subject_unresolved", "relation_unresolved"} or
                      reason != "direct_owner_unresolved" and direct.get("status") == "supported"
                      and direct.get("basis") not in {None, "model_proposed", "extraction_assignment"})
    if obs.get("direct_subject_status") == "conflicting_evidence":
        direct_settled = False
    parent = None
    if axes.intersection({"direct_owner", "row_subject"}) and (not direct_settled or doubts["direct_owner"]):
        options = _endpoints(source, obs, "direct_owner", refs, index)
        parent = _packet(data, source, obs, "direct_owner", refs, anchors, options)
        yield parent
    if "row_subject" in axes:
        target = obs.get("target") or {}
        if parent and parent["guards"]:
            yield _packet(data, source, obs, "row_subject", refs, anchors, {}, dependency={
                "question_id": parent["question_id"], "choice": None})
        elif parent:
            for key, option in parent["options"].items():
                if (target.get("id") == direct.get("id") and target.get("label") == direct.get("label")
                        and target.get("status") == "supported"
                        and not doubts["row_subject"] and not obs.get("filing_target_missing")
                        and (option["target_id"] == direct.get("id") or
                             index[0].get(option["target_id"], {}).get("is_table_subject") is True)):
                    continue
                chosen = {"id": option["target_id"], "label": option["label"], "scope": option["scope"],
                          "evidence": option["evidence"]}
                branch_refs = _spans(source, [*refs, *chosen["evidence"]])
                branches = _endpoints(source, obs, "row_subject", refs, index, chosen=chosen)
                yield _packet(data, source, obs, "row_subject", branch_refs, anchors, branches, chosen=chosen,
                              dependency={"question_id": parent["question_id"], "choice": key})
        elif (target.get("status") != "supported" or reason in {"row_subject_unresolved", "relation_unresolved", "conflicting_attribution", "row_subject_outside_task"}
              or doubts["row_subject"]):
            options = _endpoints(source, obs, "row_subject", refs, index)
            yield _packet(data, source, obs, "row_subject", refs, anchors, options)
    fit = (obs.get("fit") or {}).get("status")
    research_use = ("research_projection" in data and obs.get("row_ids") and
                    (obs.get("field_type_status") == "review" or
                     obs.get("measurement_use") in {"process_setting", "derived_setting", "model_input"}))
    unresolved_field = (reason not in {"row_subject_unresolved", "relation_unresolved", "direct_owner_unresolved"}
                        and (fit != "supported" or reason == "field_fit_unresolved"))
    if "field_fit" in axes and fit != "contradicted" and (research_use or unresolved_field):
        options = {k: {"choice": k, "description": v} for k, v in _OUTCOMES["field_fit"].items()}
        yield _packet(data, source, obs, "field_fit", refs, anchors, options)


def _pair_keys(obs, refs):
    group = obs.get("record_group")
    if group:
        yield ("record", digest(group))
    # A shared passage proposes a pair for review; proximity alone cannot authorize merging.
    for s in refs:
        yield ("span", s["start"], s["end"])
    for name in ("direct", "target"):
        end = obs.get(name) or {}
        if end.get("id"):
            yield (name, end["id"])


def _dispatch_evidence(source, obs, refs, index):
    direct, target = (obs.get(k) or {} for k in ("direct", "target"))
    alternatives = {
        "direct_owner": obs["_offered_owners"],
        "row_subject": [target, *obs.get("filing_subjects", []), *obs.get("related", []), *obs.get("candidates", [])],
    }
    alternatives["row_subject"].extend({"id": edge["target_id"]} for edge in index[2].get(direct.get("id"), []))
    doubts = {}
    for axis, ends in alternatives.items():
        distinct = {(end["id"], end.get("scope")) for end in ends if end.get("id")}
        end = ends[0]
        evidence = _spans(source, [*refs, *end.get("evidence", []), *end.get("relation_evidence", [])])
        label = end.get("label")
        witnessed = label and any(re.search(literal_name(label), s["quote"]) for s in evidence)
        ungrounded = end.get("status") == "supported" and (not witnessed or end.get("basis") in {None, "model_proposed"})
        doubts[axis] = ungrounded or (len(distinct) > 1 and _competing_choices(_endpoints(source, obs, axis, refs, index)))
    if obs["_explicit_owner"] and direct.get("status") == "supported":
        doubts["direct_owner"] = False
    elif obs["_referential_owner"]:
        doubts["direct_owner"] = True
    if (direct.get("id") and target.get("id") == direct["id"] and target.get("label") == direct.get("label")
            and target.get("status") == "supported"
            and not obs.get("filing_disagreement") and not obs.get("filing_target_missing")
            and len({x.get("id") for x in obs.get("filing_subjects", [])}) <= 1):
        doubts["row_subject"] = False
    # Printing a subject in a formal row does not witness the directly measured individual.
    identity = None
    if all(end.get("id") and end.get("status") == "supported" and end.get("basis") not in {None, "model_proposed"}
           for end in (direct, target)) and not any(doubts.values()):
        identity = (direct["id"], direct.get("scope"), target["id"], target.get("scope"))
    return doubts, identity


def _simple_object_statement(source, obs, refs):
    """Recognize a complete unqualified owner/property/value statement, or defer to review."""
    anchors = _spans(source, _field_refs(obs, {"value"}))
    containing = [s for s in refs if any(s["start"] <= a["start"] and a["end"] <= s["end"] for a in anchors)]
    whole = [s for s in containing if not any(t != s and t["start"] <= s["start"] and s["end"] <= t["end"]
                                               for t in containing)]
    names = [re.escape(v.strip()) for v in (obs.get("field"), obs.get("source_property"), obs.get("property_name"))
             if isinstance(v, str) and v.strip()]
    field = "|".join(names) or r"(?!)"
    owner = re.escape(obs["direct"]["label"].strip())
    value = re.escape(str(obs["value"]).strip())
    statement = re.compile(rf"\s*{owner}\s*(?:的\s*)?(?:(?:{field})\s*)?"
                           rf"(?:(?:is|was|are|were|has|had)\s+|[为是=:：]\s*)(?:(?:a|an|the)\s+)?"
                           rf"{value}(?:\s+(?:{field}))?\s*[。.!！]?\s*", re.I)
    return bool(whole) and all(statement.fullmatch(s["quote"]) for s in whole)


def _needs_pair_question(source, obs, other, shared, first, second, refs):
    if not first or not second:
        return True
    group = obs.get("record_group")
    same_record = bool(group) and group == other.get("record_group")
    if shared:
        if (obs.get("property_scope") != "object" or first != second or obs.get("conditions")
                or obs.get("statistic") or obs.get("statistic_kind") not in {None, "value", "point"}
                or obs.get("purpose") not in {None, "unspecified"}):
            return True
        # A source restricted to one setting need not contain the word "only".
        return not _simple_object_statement(source, obs, refs)
    condition_fields = ("conditions", "statistic", "statistic_kind", "measurement_use", "purpose")
    disagreements = any(obs.get(k) != other.get(k) and obs.get(k) is not None and other.get(k) is not None
                        for k in condition_fields)
    if same_record:
        if first != second or any(obs.get(k) != other.get(k) for k in condition_fields):
            return True
        # A condition and its value can be cited jointly. Different condition
        # passages leave the occasion unresolved even if the value slot is blank.
        condition_proofs = [{s["quote"] for e in item.get("source_evidence", [])
                             if "conditions" in e.get("fields", [])
                             for s in _spans(source, [{**(e.get("span") or {}), "quote": e.get("quote")}])}
                            for item in (obs, other)]
        return bool(all(condition_proofs) and condition_proofs[0].isdisjoint(condition_proofs[1]))
    # Distinct attested individuals or incompatible explicit conditions already separate
    # two independent records. A shared ID alone cannot prove they measured one occasion.
    return first == second and not disagreements


def prepare_questions(dataset, source, *, subject_label_field, context_fields=(), observation_ids=None, axes=None):
    """Prepare the same unanswered questions for disabled, control and model-enabled replays."""
    if dataset.get("dataset_version") != "2" or dataset.get("source_sha256") != sha256(source.encode()).hexdigest():
        raise ValueError("Expected the byte-identical source of a version 2 dataset.")
    data = {**dataset, "subject_label_field": subject_label_field}
    if subject_label_field not in data["schema"] or set(context_fields).difference(data["schema"]):
        raise ValueError("Unknown subject or context field.")
    axes = set(AXES if axes is None else axes)
    if axes.difference(AXES):
        raise ValueError("Unknown evidence question axis.")
    rows = data["observations"]
    by_id = {o["observation_id"]: o for o in rows}
    if len(by_id) != len(rows) or not all(by_id):
        raise ValueError("Observations must have distinct nonempty IDs.")
    selected = set(by_id if observation_ids is None else observation_ids)
    if selected.difference(by_id):
        raise ValueError("Unknown observation IDs.")
    if not selected:
        return []
    sentences = list(_sentence_spans(source, evidence_exclusions(data)))
    index = _index(data, sentences)
    starts = [s["start"] for s in sentences]
    proofs = {}
    for oid, original in list(by_id.items()):
        explicit, offered, context = owner_case(source, original, index[0], sentences, starts, evidence_exclusions(data))
        by_id[oid] = {**original, "_explicit_owner": explicit, "_offered_owners": offered,
                      "_excluded_row_axis": incompatible_owner_axis(original.get("table_context"), data.get("row_subject") or "",
                                                                   [data["field_definitions"][subject_label_field]]),
                      "_referential_owner": disputed_owner(original.get("direct") or {}, offered, context)}
        refs, anchors = _evidence(source, original, sentences, starts)
        proofs[oid] = _spans(source, [*refs, *context]), anchors
    @lru_cache(maxsize=None)
    def dispatch(oid):
        return _dispatch_evidence(source, by_id[oid], proofs[oid][0], index)
    pair_index = defaultdict(set)
    for oid, obs in by_id.items():
        for key in _pair_keys(obs, proofs[oid][0]):
            pair_index[key].add(oid)
    packets = []
    for oid, obs in by_id.items():
        if oid not in selected or obs["field"] in {subject_label_field, *context_fields}:
            continue
        status = obs.get("formal_status")
        if status in {"excluded", "duplicate", "identity", "context"} or obs.get("field_excluded") or obs.get("corroborates"):
            continue
        refs, anchors = proofs[oid]
        doubts, identity = dispatch(oid)
        packets.extend(_individual_questions(data, source, obs, refs, anchors, index, axes, doubts))
        if not axes.intersection(AXES[3:]):
            continue
        neighbors = set()
        for key in _pair_keys(obs, refs):
            ids = pair_index[key]
            # A broad index entry cannot support a per-pair question. Narrow record or passage keys still work.
            if len(ids) <= 7:
                neighbors.update(ids)
        for other_id in sorted(neighbors - {oid}):
            other = by_id[other_id]
            if (other["field"] in {obs["field"], subject_label_field} or other.get("field_excluded") or
                    other.get("formal_status") in {"excluded", "duplicate", "identity"}):
                continue
            shared = obs.get("property_scope") in {"object", "fixed", "shared"} or status == "group_only"
            axis = "shared_scope" if shared else "same_measurement"
            if axis not in axes:
                continue
            if not shared and (other.get("property_scope") == "object" or other.get("formal_status") == "group_only"):
                continue
            if (not shared and other["field"] not in context_fields and other_id in selected and other_id < oid):
                continue
            if not _needs_pair_question(source, obs, other, shared, identity, dispatch(other_id)[1], refs):
                continue
            additional, other_anchors = proofs[other_id]
            options = {k: {"choice": k, "description": v} for k, v in _OUTCOMES[axis].items()}
            if shared and (obs.get("purpose") == "aggregate" or
                           obs.get("statistic_kind") not in {None, "point", "value"}):
                options.pop("shared")
            packets.append(_packet(data, source, obs, axis, refs + additional, anchors and other_anchors,
                                   options, other=other))
    return packets
