"""A research view of original readings, including qualified and contextual uses."""

from collections import Counter, defaultdict
import re

from .dataset_annotations import finalize_annotations
from .dataset_citation import reading_clause, reading_sentence
from .dataset_experiment_settings import experiment_settings, member_mentions, paired_names, reread_procedure, shared_description
from .dataset_ordered_readings import ordered_readings
from .dataset_table_notes import displayed_conditions
from .dataset_field_fit import _requested_property, reference_only_setting
from .dataset_formal import project_formal_rows
from .dataset_formal_routes import set_cell_routes
from .dataset_identity import literal_name
from .dataset_research_fit import (_eligible, _qualifier_checks_only, _qualifier_note, _relative_difference,
                                   _wrong_use, compound_field_conflicts)
from .dataset_research_table import ResearchTables
from .dataset_research_context import add_scenario_context
from .dataset_research_use import simulated_reading, simulation_sections
from .dataset_statistics import set_statistic_columns
from .dataset_subject_identity import _field_refs, _spans, verified_value_occurrences
from .execution import digest
from .verification_sources import evidence_exclusions, eligible_region, touches_unread


def _note(obs, reason, text, evidence):
    return {key: obs.get(key) for key in
            ("observation_id", "field", "value", "unit", "source_property", "conditions")} | {
                "reason": reason, "text": text, "evidence": evidence}


def _property_label(obs, label):
    properties = (obs.get("source_property"), obs.get("property_name"), obs.get("field"))
    return bool(label and any(label.casefold() == str(p or "").casefold() for p in properties))


def _name_only(obs):
    """A substring of a proposed object's name alone cannot supply a second attribute."""
    name, value = obs.get("entity"), obs.get("value")
    if (obs.get("source_kind") != "prose" or not isinstance(name, str) or not isinstance(value, str)
            or not value or value not in name or obs.get("source_property")):
        return False
    if name != value:
        identifier = re.search(r"(?:^|[._-])(?:name|label|id)(?:$|[._-])|所属|名称|编号", obs["field"], re.I)
        if not identifier or re.search(r"\d|(?<![A-Za-z])[A-Z](?![a-z])", value):
            return False
    quotes = [r.get("quote", "") for r in obs.get("source_evidence", ()) if "value" in r.get("fields", ())]
    return bool(quotes) and all(name in q and value not in q.replace(name, "") for q in quotes)


def _printed_description_subject(obs, prefix, suffix):
    """Recover the printed subject of a direct description, at its printed specificity."""
    if obs.get("value_role") != "description" or obs.get("numeric_value") or obs.get("unit"):
        return None
    # Allow a figure pointer after a completed statement, never a trailing
    # question, exception, negation or a qualification of unknown scope.
    if not re.fullmatch(r"\s*(?:[（(](?:图|Fig\.?|Figure)\s*\d+[a-zA-Z]?[）)])?[.。]?\s*", suffix, re.I):
        return None
    condition = obs.get("conditions") or ""
    if re.search(r"[，,；;。.!?]|\b(?:except|unless|not|without|but|while)\b|并非|除外|而非", condition, re.I):
        return None
    modifier = ""
    if condition:
        modifier = r"(?:在|于|\s+(?:under|at|in)\s+)?" + re.escape(condition)
    predicate = r"\s*(?:呈现|表现为|显示出|呈|为|是|\b(?:shows?|showed|exhibits?|exhibited|is|was)\b)\s*"
    for name in (obs.get("direct") or {}).get("alias_names", ()):
        if isinstance(name, str) and name.strip() and re.fullmatch(re.escape(name) + modifier + predicate, prefix.strip(), re.I):
            return prefix.strip()[:len(name)]
    return None


def _prose_owner(source, obs):
    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1 or obs.get("citation_status") != "located":
        return None
    start, end = hits[0]
    sentence = reading_sentence(source, {"start": start, "end": end})
    if not sentence:
        return None
    direct = obs.get("entity") or (obs.get("direct") or {}).get("label")
    if not direct or _property_label(obs, direct):
        return None
    refs = _spans(source, _field_refs(obs, {"value", "entity"}))
    local = [r for r in refs if r["start"] <= start < end <= r["end"]]
    if not local or reference_only_setting(obs, local):
        return None
    # Restrict to the proposition of this reading. A name in a distant
    # paragraph, a previous list item or an independently reported value is
    # insufficient to attach the reading to the proposed owner.
    preceding = source[sentence["start"]:start]
    prefix = re.split(r"[;；]", preceding)[-1]
    # Preserve the printed identifier when the model truncates a variant label.
    # A parent name from a different sentence does not establish this subject.
    if direct in prefix and direct[-1].isascii() and direct[-1].isalnum():
        standalone = literal_name(direct) + r"(?!\s*(?:[-‐‑‒–—−_./]\s*[\w]|\(\s*\d+\s*\)|\[\w))"
        if not re.search(standalone, prefix):
            # A comparison can explicitly measure the same quantity of a named
            # substance for both objects, with a different number for each.
            suffix = source[end:sentence['end']]
            shared_quantity = (not obs.get('numeric_value') and not obs.get('unit')
                and not re.search(r'\d', obs.get('conditions') or '') and re.search(r'\bof\s*$', prefix, re.I)
                and re.match(r'\s+(?:reached|was|is|amounted to)\s+\$?\d', suffix, re.I)
                and re.search(r'\bthan that (?:of|(?:\w+ )?by|for)\s+' + standalone, suffix, re.I))
            if not shared_quantity:
                return None
    property_name = obs.get("source_property") or ""
    if obs.get("numeric_value") and property_name:
        # A source-property proposal may omit a possessive between object and
        # attribute. Original offsets and returned quotations stay unchanged.
        text = re.sub(r"的|'s\b", "", sentence["quote"], flags=re.I)
        if not any(re.sub(r"的|'s\b", "", p, flags=re.I) in text
                   for p in (property_name, obs.get("property_name")) if p):
            return None
    clause = reading_clause(source, sentence["start"], sentence["end"], {"start": start, "end": end})
    if (obs.get("numeric_value") and property_name and direct != property_name and direct.endswith(property_name)
            and clause and direct in clause["quote"]):
        name = direct.removesuffix(property_name).removesuffix("的").strip()
        if name and name in clause["quote"]:
            return name, [*local, clause], "inferred"
    # A modifier can interrupt the proposed object label, e.g. a site's
    # initial material pressure. Require both components in this exact
    # proposition and the independently checked object/property binding.
    prop = obs.get("property_name")
    if (prop and property_name.endswith(prop) and property_name in clause["quote"]
            and obs.get("binding_status") == "supported"):
        site = property_name.removesuffix(prop)
        material = direct.removeprefix(site)
        if site and direct.startswith(site) and material and material in prop:
            return direct, [*local, clause], "inferred"
    if direct in prefix and direct not in clause["quote"]:
        # A separate clause explicitly naming another candidate has its own subject.
        others = [*obs.get("candidates", ()), *obs.get("related", ()), obs.get("direct") or {}]
        if any(e.get("label") and e["label"] != direct and e["label"] in clause["quote"] for e in others):
            return None
        prior = source[sentence["start"]:clause["start"]].rsplit(direct, 1)[-1]
        unit = obs.get("unit")
        if unit and re.search(r"\d(?:[\d.]*\d)?\s*" + re.escape(unit) + r"(?!\w)", prior, re.I):
            return None
    if (direct in prefix or obs.get("value") == direct and direct in sentence["quote"]
            or any(direct in r["quote"] and obs["value"] in direct for r in local)):
        return direct, [*local, sentence], "inferred"
    printed = _printed_description_subject(obs, preceding, source[end:sentence["end"]])
    if printed:
        return printed, _spans(source, [*local, sentence]), "printed_subject"
    # A model's qualified label can contain a place or catalog prefix that
    # the sentence never asserted. Return only the actual printed noun.
    for ref in local:
        for prop in (obs.get("source_property"), obs.get("property_name")):
            if not prop or prop not in ref["quote"]:
                continue
            noun = ref["quote"].split(prop, 1)[0].strip()
            if 2 <= len(noun) < len(direct) and direct.endswith(noun):
                return noun, local, "reported"
    return None


def _names_appear_separately(quote, direct, parent):
    longer, shorter = sorted((direct, parent), key=len, reverse=True)
    rest, count = re.subn(literal_name(longer), " ", quote)
    return count > 0 and re.search(literal_name(shorter), rest) is not None


def _parent(obs, direct_label, source, evidence):
    """Use a named parent with a source-backed relation, retain the actual measured object."""
    options = [e for e in obs.get("filing_subjects", []) if e.get("label")
               and e.get("status") != "contradicted" and e.get("field_applicability") != "excluded"]
    target = obs.get("target") or {}
    competing = sorted({e["label"] for e in options if e["label"] != direct_label})
    if len(competing) > 1:
        return direct_label, "unknown", competing, evidence
    name = target.get("label")
    if not name or name == direct_label or _property_label(obs, name):
        return direct_label, None, [], evidence
    if obs.get("numeric_value") and target.get("field_applicability") != "included":
        return direct_label, None, [], evidence
    relations = _spans(source, target.get("relation_evidence", ()))
    paired = [r for r in relations if _names_appear_separately(r["quote"], direct_label, name)]
    if name in direct_label and obs.get("value_role") == "description":
        return direct_label, None, [], evidence
    # A compound name can attest membership only when the archived model
    # actually identifies that relationship; mere overlap is insufficient.
    role = target.get("reason")
    related = role in {"part_of", "member_of", "sample_of", "used_in", "contains", "linked"} or (
        target.get("target_contains_direct") is True and target.get("filing_citation_status") == "located")
    if (paired and target.get("status") == "supported" and related
            and target.get("field_applicability") != "excluded"):
        return name, "inferred", [], _spans(source, [*evidence, *paired])
    return direct_label, None, [], evidence


def _research_record(obs, data, source, tables, excluded_ids, named_at, uncertain_rows):
    printed_subject = False
    field = obs["field"]
    if field in data["identity_fields"] or field in data["formal_projection"]["context_fields"] or _name_only(obs):
        return None
    prop = obs.get("source_property")
    definition = data["field_definitions"][field]
    # The user may explicitly allow a named threshold within a field. Require
    # both the exact published property and requested role in the same instruction.
    use = obs.get("measurement_use")
    permitted = bool(prop and use == "classification_threshold" and any(
        prop in clause and use in clause and not re.search(r"排除|仅作备注|仅备注|\bexclude|\bnotes? only", clause, re.I)
        for clause in re.split(r"[。；;\n]", definition)))
    requested = _requested_property(definition)
    raw_fit = obs.get("fit") or {}
    named_property = bool(requested and any(requested.casefold() in r["quote"].casefold()
                          for r in _spans(source, _field_refs(obs, {"value"}))))
    local_fit = named_property and raw_fit.get("reason") == "field_definition_unresolved"
    grid = tables.evidence(obs) if obs.get("source_kind") == "table" else None
    rejected_proposal = bool(grid and grid[2] == "merged_header" and obs.get("blockers")
                             and all(b.get("code") == "proposal_rejected" for b in obs["blockers"]))
    data_type = data.get("field_types", {}).get(field, {})
    descriptive = (not obs.get("numeric_value") and not obs.get("unit") and data_type.get("source") != "user"
                   and (obs.get("value_role") == "description" or local_fit
                        or named_property and raw_fit.get("status") == "supported"))
    if (not _eligible(obs, excluded_ids, source_override=permitted or rejected_proposal)
            or _wrong_use(obs, definition) or _relative_difference(obs, definition, source)
            or obs.get("field_type_status") == "review" and not descriptive):
        return None
    if obs.get("source_kind") == "table":
        found = grid
        if not found:
            return None
        owner, evidence, route = found
        # Special grid repairs verify the value, property column, unit and
        # reading scope independently. Other rows still require field support.
        fit = obs.get("fit") or {}
        if (not rejected_proposal and fit.get("status") != "supported" and fit.get("reason") not in
                {"merged_value_scope_requires_review", "qualifier_scope_unconfirmed"}):
            return None
        label = owner["quote"].strip()
        if _property_label(obs, label):
            return None
        if route == "group":
            # A table subtotal is a group, not a geological or material name.
            label = "本表总体（" + label + "）"
        basis = "reported"
    else:
        fit = obs.get("fit") or {}
        if (not permitted and not local_fit and fit.get("status") != "supported" and fit.get("reason") != "field_qualifier_unverified"
                and not (fit.get("reason") == "field_definition_unresolved" and prop
                         and prop.casefold() == _requested_property(definition).casefold())
                and not _qualifier_checks_only(obs)):
            return None
        if (not local_fit and obs.get("target_match") == "unknown" and fit.get("basis") == "extraction_field_selection"
                and not (prop or obs.get("property_name"))):
            return None
        found = _prose_owner(source, obs)
        if not found:
            return None
        label, evidence, basis = found
        printed_subject = basis == "printed_subject"
        if printed_subject:
            basis = "reported"
        name_refs = [] if printed_subject else _spans(source, _field_refs(obs, {"entity"}))
        for ref in name_refs:
            alternatives = {n for n in named_at.get(ref["start"], ()) if n != label and n.startswith(label)
                            and n.removeprefix(label).lstrip("的 ") != (obs.get("source_property") or "")}
            if len(alternatives) == 1:
                label = alternatives.pop()
                evidence = _spans(source, [*evidence, ref])
        route = "printed_subject" if printed_subject else "prose"
    # Membership can explain a lookup by parent without making a description
    # of the child a property of that parent. A relation's object in the
    # value column is especially important to keep distinct from its subject.
    if printed_subject:
        target, parent_basis, alternatives = label, None, []
    elif obs["observation_id"] in uncertain_rows:
        target, parent_basis, alternatives = label, "unknown", []
    else:
        target, parent_basis, alternatives, evidence = _parent(obs, label, source, evidence)
    parent_option = obs.get("target") or {}
    parent_label = parent_option.get("label")
    disputed_scope = (parent_option.get("field_applicability") != "included"
                      and (obs.get("formal_reason") == "conflicting_attribution" or obs.get("numeric_value")))
    describes_direct = (parent_label and parent_label != label
                        and not alternatives and label == (obs.get("direct") or {}).get("label")
                        and (disputed_scope or not obs.get("numeric_value") and obs["value"] == parent_label))
    if describes_direct and target != label:
        target, parent_basis = label, None
    related_parent_id = None
    if (describes_direct and obs["observation_id"] not in uncertain_rows
            and parent_option.get("status") == "supported"
            and (parent_option.get("target_contains_direct") is True
                 or parent_option.get("reason") in {"part_of", "member_of", "located_in"})
            and any(_names_appear_separately(ref["quote"], label, parent_label)
                    for ref in _spans(source, parent_option.get("relation_evidence", ())))):
        related_parent_id = parent_option.get("id")
    blocked = evidence_exclusions(data)
    if blocked and any(not eligible_region(r["start"], r["end"], len(source), blocked) for r in evidence):
        return None
    basis = parent_basis or basis
    notes = []
    if obs["observation_id"] in uncertain_rows:
        notes.append(_note(obs, "row_attribution_unconfirmed", "整篇复核未确认候选行，展示原文直接对象", evidence))
    if local_fit:
        notes.append(_note(obs, "source_property_match", f"原文在读数处写明“{requested}”，据此推断字段归属", evidence))
    if permitted:
        notes.append(_note(obs, "permitted_threshold", f"按字段说明单列“{prop}”为条件阈值", evidence))
    if _qualifier_checks_only(obs):
        notes.append(_note(obs, "conditions_unconfirmed", "直接读数可定位，抽取时给出的条件未完全核实", evidence))
    if alternatives:
        notes.append(_note(obs, "alternative_subjects", "候选归属：" + "、".join(alternatives), evidence))
    if label != target:
        notes.append(_note(obs, "related_subject", f"原文直接对象：{label}；归属推断：{target}", evidence))
    if not permitted and (qualification := _qualifier_note(obs, definition)):
        notes.append(_note(obs, "scope_unconfirmed", qualification, evidence))
    direct = {} if printed_subject else obs.get("direct") or {}
    direct_id = direct.get("id") if label == direct.get("label") else None
    owner_start = owner["start"] if obs.get("source_kind") == "table" else evidence[0]["start"]
    direct_id = direct_id or "mention-" + digest([data["source_sha256"], label, owner_start])[:24]
    value_cell = ((obs.get("table_context") or {}).get("value") or {}).get("ref")
    target_id = (obs.get("target") or {}).get("id") if label != target else direct_id
    return {"direct_id": direct_id, "id": target_id, "direct_label": label, "label": target,
            "source_property": prop, "basis": basis, "direct_scope": direct.get("scope"),
            "scope": ((obs.get("target") or {}).get("scope") if target != label else direct.get("scope")),
            "associated_parent_id": related_parent_id,
            "evidence": evidence, "route": route, "alternatives": alternatives, "alias_names": [], "notes": notes,
            "table_row": value_cell.rsplit("-c", 1)[0] if value_cell else None}


def _note_only(obs, data, source):
    definition = data["field_definitions"][obs["field"]]
    if _name_only(obs):
        refs = _spans(source, _field_refs(obs, {"value", "entity"}))
        if refs:
            return _note(obs, "name_only", "这段文字只在对象名称中出现，属性归属待核", refs)
    relative = _relative_difference(obs, definition, source)
    if relative and len(verified_value_occurrences(source, obs)) == 1:
        return _note(obs, "relative_difference", "原文为相对基准的差值：" + relative["quote"], [relative])
    if obs.get("formal_reason") != "field_mismatch" and not _wrong_use(obs, definition):
        return None
    if not obs.get("source_property"):
        return None
    refs = _spans(source, _field_refs(obs, {"entity", "value", "unit", "conditions"}))
    if len(verified_value_occurrences(source, obs)) != 1 or not refs:
        return None
    prop = obs["source_property"]
    if not any(prop in r["quote"] for r in refs):
        return None
    return _note(obs, "field_mismatch", f"原文报告{prop} {obs['value']} {obs.get('unit') or ''}，该读数不适用于此字段", refs)


def _note_owner(source, obs, note):
    owner = obs.get("entity") or ""
    if not owner or _property_label(obs, owner):
        return None
    refs = _spans(source, _field_refs(obs, {"entity"}))
    if any(owner in r["quote"] for r in refs):
        return owner
    if obs.get("source_kind") == "table":
        path = obs.get("table_context") or {}
        row = _spans(source, [path.get("owner") or {}])
        head = _spans(source, [path.get("owner_role") or {}])
        if row and head and owner == head[0]["quote"].strip() + row[0]["quote"].strip():
            note["evidence"] = _spans(source, [*note["evidence"], *row, *head])
            return owner
    # The first pass may append a class after a possessive location printed
    # by the source. Retain the exact printed site when that is all it supports.
    for end in range(len(owner) - 1, 1, -1):
        prefix = owner[:end]
        if any(re.search(re.escape(prefix) + r"(?:的|['’]s\b)", r["quote"], re.I) for r in refs):
            return prefix
    return None


def _review_note(source, obs, decisions, axis):
    """An adverse vote rejects the proposed assignment, not the printed observation."""
    if len(verified_value_occurrences(source, obs)) != 1:
        return None
    cited = _spans(source, _field_refs(obs, {"value"}))
    evidence = _spans(source, [*cited, *(r for decision in decisions for r in decision.get("evidence", ()))])
    if not cited:
        return None
    judgment = "复核未支持原直接对象，原文归属待定" if axis == "direct_owner" else "复核未支持拟填字段"
    return _note(obs, "review_disagreement", judgment + "；原文：" + cited[0]["quote"], evidence)


def _reuse_of(source, obs, prior):
    """A calculation explicitly reusing a nearby reported value contributes a second citation."""
    use = obs.get("measurement_use")
    if use not in {"model_input", "derived_setting", "unspecified"} or not obs.get("numeric_value"):
        return None
    here = verified_value_occurrences(source, obs)
    if len(here) != 1:
        return None
    candidates = []
    for other in prior:
        if use == "unspecified":
            same_owner = (obs.get("direct") or {}).get("id")
            equation = any("=" in r["quote"] for r in _spans(source, _field_refs(obs, {"value"})))
            if not equation or not same_owner or same_owner != (other.get("direct") or {}).get("id"):
                continue
        there = verified_value_occurrences(source, other)
        if len(there) != 1 or not 0 < here[0][0] - there[0][1] < 650:
            continue
        between = source[there[0][1]:here[0][0]]
        if re.search(r"\n\s*\n|</?table", between, re.I):
            continue
        reading = reading_sentence(source, {"start": here[0][0], "end": here[0][1]})
        if (obs.get("entity") and obs["entity"] != other.get("entity") and reading
                and obs["entity"] in source[reading["start"]:here[0][0]]):
            continue
        if re.search(r"上(?:述)?公式中|将(?:该|此|上述)(?:值|读数)代入|used (?:this|that) value|substitut(?:ed|ing) (?:this|that)", between, re.I):
            candidates.append(other)
    return candidates[0] if len(candidates) == 1 else None


def _proof(data, names, obs, record, *, note_only=False):
    oid, field = obs["observation_id"], obs["field"]
    name = record["label"]
    rid = "row-" + digest([data["source_sha256"], "research-v1", oid, name, note_only])[:24]
    row = dict.fromkeys(data["schema"])
    if name:
        row[names] = name
    cells = {names: [oid]} if name else {}
    if not note_only:
        row[field] = obs["value"]
        cells[field] = [oid]
    conditions = obs.get("conditions")
    if record.get("route") == "ordered_statement":
        conditions = displayed_conditions({**obs, "research_subject": record})
    return row, {"row_id": rid, "subject_id": record.get("id"), "subject_label": name, "scope": record["scope"], "cells": cells,
                 "observations": [oid], "status": "仅作备注" if note_only else "研究表展示", "delivery": "provisional",
                 "context": [conditions] if conditions else [], "original_row_ids": [],
                 "research_notes": list(record["notes"])}


def _place_table_pair(record, obs, table_rows, row, proof, data):
    # Values in different physical source records, different uses or different
    # statistics stay separate. No alignment is inferred from identical values.
    group = obs.get("record_group")
    if obs.get("source_kind") == "table" and group and record["route"] != "note_only":
        key = (record["table_row"], group, record["label"], record["direct_label"], obs.get("conditions"),
               obs.get("statistic_kind"), obs.get("measurement_use"))
        prior = table_rows.get(key)
        if prior and obs["field"] not in prior[1]["cells"]:
            old_row, old_proof = prior
            oid = obs["observation_id"]
            old_row[obs["field"]] = obs["value"]
            old_proof["cells"][obs["field"]] = [oid]
            old_proof["cells"][data["subject_label_field"]].append(oid)
            old_proof["observations"].append(oid)
            old_proof["research_notes"].extend(record["notes"])
            return old_proof
        table_rows[key] = row, proof
    data["rows"].append(row)
    data["lineage"]["rows"].append(proof)
    return proof


def _place_experiment_settings(data, obs, placements, occasion_rows):
    """Keep row-specific member evidence when one original reading fills several rows."""
    oid, field = obs["observation_id"], obs["field"]
    label = data["subject_label_field"]
    for record in placements:
        group = record["occasion"], record["id"]
        prior = occasion_rows.get(group)
        if prior and field not in prior[1]["cells"]:
            row, proof = prior
            row[field] = obs["value"]
            proof["cells"][field] = [oid]
            proof["observations"].append(oid)
            if record["label"]:
                proof["cells"][label].append(oid)
            if obs.get("conditions") and obs["conditions"] not in proof["context"]:
                proof["context"].append(obs["conditions"])
        else:
            row, proof = _proof(data, label, obs, record)
            data["rows"].append(row)
            data["lineage"]["rows"].append(proof)
            occasion_rows[group] = row, proof
            proof.update(record_level=record["record_level"], occasion=record["occasion"],
                         occasion_label=record["occasion_label"], research_subjects={})
        proof["research_subjects"][oid] = record
        obs["row_ids"].append(proof["row_id"])
    direct = placements[0]
    level = "group" if direct["route"] == "shared_statement" else "experiment"
    obs["research_subject"] = {**direct, "id": direct["direct_id"], "label": direct["direct_label"],
                               "record_level": level, "basis": "reported", "evidence": [direct["evidence"][0]]}
    obs.update(delivery="provisional", research_status="displayed", research_reason=direct["route"])


def _retain_formal_cells(data, proof, row, by_id, source, conflicts):
    """A rejected use affects its own reading, including any identity cells it supplied."""
    rejected = set()
    for field, ids in proof["cells"].items():
        if field in data["identity_fields"]:
            continue
        for oid in ids:
            obs = by_id[oid]
            definition = data["field_definitions"][field]
            if (obs.get("filing_suppressed") or oid in conflicts or _name_only(obs)
                    or _property_label(obs, proof["subject_label"]) or _wrong_use(obs, definition)
                    or _relative_difference(obs, definition, source)):
                rejected.add(oid)
    if not rejected:
        return True
    for oid in rejected:
        obs = by_id[oid]
        obs["row_ids"].remove(proof["row_id"])
        if not obs["row_ids"]:
            obs["delivery"] = "detail"
    for field, ids in list(proof["cells"].items()):
        remaining = [i for i in ids if i not in rejected]
        if remaining:
            proof["cells"][field] = remaining
        else:
            del proof["cells"][field]
            row[field] = None
    proof["observations"] = [i for i in proof["observations"] if i not in rejected]
    proof["subject_annotations"] = [s for s in proof["subject_annotations"] if s["observation_id"] not in rejected]
    proof["context"] = list(dict.fromkeys(by_id[i]["conditions"] for i in proof["observations"] if by_id[i].get("conditions")))
    return any(field not in data["identity_fields"] for field in proof["cells"])


def project_research_rows(dataset, source, *, subject_label_field, context_fields=(), decisions=()):
    """Show source-traceable readings and their qualified uses without upgrading their formal status."""
    data = project_formal_rows(dataset, source, subject_label_field=subject_label_field,
                               context_fields=context_fields, decisions=decisions)
    unread = data.get("unread_ranges", ())
    if unread:
        decisions = [vote for vote in decisions if not touches_unread(vote["evidence"], unread)]
    tables = ResearchTables(source)
    by_id = {o["observation_id"]: o for o in data["observations"]}
    conflicts = compound_field_conflicts(source, data["observations"])
    named_at = defaultdict(set)
    identities = []
    for obs in by_id.values():
        for ref in _spans(source, _field_refs(obs, {"entity"})):
            name = obs.get("entity")
            if (obs["field"] == subject_label_field and isinstance(name, str) and isinstance(obs.get("value"), str)
                    and obs["value"] in name and name in ref["quote"] and not obs.get("field_excluded")):
                identities.append((name, obs["value"], ref))
            if name and ref["quote"].startswith(name):
                named_at[ref["start"]].add(name)
    declined = defaultdict(list)
    for vote in decisions:
        if (vote["axis"], vote["choice"]) in {("direct_owner", "outside"), ("field_fit", "exclude")}:
            declined[vote["observation_id"]].append(vote)
    uncertain_rows = {v["observation_id"] for v in decisions if v["axis"] == "row_subject" and v["choice"] in {"outside", "uncertain"}}
    scopes = simulation_sections(source)
    for obs in by_id.values():
        use_evidence = simulated_reading(source, obs, scopes) if scopes else None
        if use_evidence:
            if unread and touches_unread(use_evidence, unread):
                obs.update(filing_suppressed=True, projection_reason="evidence_in_unread_source")
                continue
            obs["research_original_use"] = obs.get("measurement_use")
            obs["measurement_use"] = "model_output"
            obs["research_use_evidence"] = use_evidence
    proofs = data["lineage"]["rows"]
    formal_receipts = {}
    retained_rows, retained_proofs = [], []
    for row, proof in zip(data["rows"], proofs, strict=True):
        if not _retain_formal_cells(data, proof, row, by_id, source, conflicts):
            continue
        retained_rows.append(row)
        retained_proofs.append(proof)
        for field, ids in proof["cells"].items():
            if field not in data["identity_fields"]:
                for oid in ids:
                    obs = by_id[oid]
                    qualification = _qualifier_note(obs, data["field_definitions"][field])
                    if qualification:
                        proof.setdefault("research_notes", []).append(_note(
                            obs, "scope_unconfirmed", qualification, proof["cell_routes"][field]["evidence"]))
        formal_receipts[proof["row_id"]] = proof["subject_annotations"]
    data["rows"] = retained_rows
    proofs[:] = retained_proofs
    table_rows = {}
    by_reading = defaultdict(list)
    receipt_by_id = {oid: p for p in proofs for oid in p["observations"]}
    placements = experiment_settings(data, source, set(declined) | conflicts.keys(), uncertain_rows)
    listed = ordered_readings(data, source, set(declined) | conflicts.keys() | uncertain_rows)
    occasion_rows = {}
    mentions = member_mentions(data, source, set(declined) | uncertain_rows)
    subject_words = {token.casefold().removesuffix('s') for field in data['identity_fields']
                     for token in re.findall(r'[A-Za-z]+', field)} - {'name','id','label','node'}
    ordered = sorted(by_id.items(), key=lambda item: min(
        (r["start"] for r in _spans(source, _field_refs(item[1], {"value"}))), default=len(source)))
    for oid, obs in ordered:
        key = (obs["field"], obs["value"], obs.get("unit"))
        if obs["row_ids"]:
            by_reading[key].append(obs)
            continue
        if oid in placements and not _wrong_use(obs, data["field_definitions"][obs["field"]]):
            _place_experiment_settings(data, obs, placements[oid], occasion_rows)
            continue
        if obs.get("formal_status") == "duplicate" or obs.get("filing_suppressed") or obs.get("formal_reason") == "withheld":
            continue
        reused = _reuse_of(source, obs, by_reading[key]) if oid not in declined else None
        if reused:
            refs = _spans(source, _field_refs(obs, {"entity", "value", "conditions"}))
            note = _note(obs, "formula_reuse", "同一读数另用于计算", refs)
            earlier = receipt_by_id[reused["observation_id"]]
            earlier.setdefault("research_notes", []).append(note)
            obs["research_status"] = "corroboration"
            obs["research_duplicate_of"] = reused["observation_id"]
            continue
        record = None if oid in conflicts else _research_record(obs, data, source, tables, declined, named_at, uncertain_rows)
        if record and oid not in uncertain_rows:
            procedure = reread_procedure(data, source, obs, record, identities)
            if procedure:
                _place_experiment_settings(data, obs, [procedure], occasion_rows)
                continue
            members = paired_names(record['direct_label'], mentions)
            if members and record['label'] == record['direct_label']:
                record['record_level'] = 'group'
                shared = shared_description(source, obs, record, members, mentions, subject_words)
                if shared:
                    _place_experiment_settings(data, obs, shared, occasion_rows)
                    continue
        if record is None and oid in listed:
            definition = data["field_definitions"][obs["field"]]
            if not _wrong_use(obs, definition) and not _relative_difference(obs, definition, source):
                record = listed[oid]
        only = record is None
        if only:
            votes = declined.get(oid, ())
            direct_declined = any(v["axis"] == "direct_owner" for v in votes)
            if votes:
                note = _review_note(source, obs, votes, "direct_owner" if direct_declined else "field_fit")
            elif oid in conflicts:
                note = _note(obs, "compound_field_conflict", "原文分别描述其他属性，同篇复核将这些描述排除在此字段之外", conflicts[oid])
            else:
                note = _note_only(obs, data, source)
            if not note:
                continue
            label = _note_owner(source, obs, note)
            if direct_declined:
                label = f"{label}（候选，归属未定）" if label else "归属未定"
            if not label:
                # An out-of-field value without an identifiable owner remains
                # visible in the original evidence ledger. It has no main row.
                continue
            id_ = (obs.get("direct") or {}).get("id") if label and label == (obs.get("direct") or {}).get("label") else None
            record = {"label": label, "direct_label": label, "id": id_, "direct_id": id_,
                      "scope": None, "direct_scope": None, "source_property": obs.get("source_property"), "basis": "unknown",
                      "notes": [note], "evidence": note["evidence"], "route": "note_only"}
        # A composite identity must stay complete. Independent original rows
        # cannot supply missing components merely by sharing a label.
        if len(data["identity_fields"]) > 1:
            continue
        row, proof = _proof(data, subject_label_field, obs, record, note_only=only)
        if obs.get("research_use_evidence"):
            proof["research_notes"].append(_note(obs, "model_output", "模拟情景读数，保留原文状态与条件",
                                                 obs["research_use_evidence"]))
        proof = _place_table_pair(record, obs, table_rows, row, proof, data)
        original = data["formal_projection"]["prior_projection"]["placement"][oid][0]
        proof["original_row_ids"] = list(dict.fromkeys([*proof["original_row_ids"], *original]))
        receipt_by_id[oid] = proof
        obs["row_ids"] = [proof["row_id"]]
        obs["delivery"] = "provisional"
        obs["research_status"] = "note_only" if only else "displayed"
        obs["research_subject"] = {k: v for k, v in record.items() if k != "notes"}
        obs["research_reason"] = record["route"]
        if not only:
            by_reading[key].append(obs)
    set_statistic_columns(data)
    finalize_annotations(data)
    set_cell_routes(data, source, by_id, decisions)
    for proof in proofs:
        if proof["row_id"] in formal_receipts:
            proof["subject_annotations"] = formal_receipts[proof["row_id"]]
            proof["cell_annotations"][subject_label_field] = proof["subject_annotations"]
            continue
        subjects = []
        for oid in proof["observations"]:
            obs = by_id[oid]
            record = proof.get("research_subjects", {}).get(oid, obs["research_subject"])
            if record.get("label"):
                subjects.append({"observation_id": oid, "subject_id": record.get("id"),
                                 "direct_subject_id": record.get("direct_id"), "direct_label": record["direct_label"],
                                 "value": record["label"], "statement_basis": record["basis"],
                                 "citation_status": "located", "evidence": record["evidence"]})
            if obs["research_status"] != "note_only":
                proof["cell_routes"][obs["field"]].update(route="research_source", evidence=record["evidence"])
                for part in proof["cell_annotations"][obs["field"]]:
                    part.update(citation_status="located", evidence=record["evidence"], research_subject=record)
        if subjects:
            proof["subject_annotations"] = subjects
            proof["cell_annotations"][subject_label_field] = subjects
            proof["cell_routes"][subject_label_field].update(route="research_source", evidence=_spans(
                source, [s for entry in subjects for s in entry["evidence"]]))
    data["formal_projection"]["row_policy"] = "research"
    for proof in proofs:
        if "record_level" not in proof:
            proof["record_level"] = "group" if any(
                any((by_id[oid].get("research_subject") or {}).get(key) == "group" for key in ("route", "record_level"))
                for oid in proof["observations"]) else "subject"
    add_scenario_context(data, source)
    data["research_projection"] = {"protocol": "research-v1", "record_levels": True,
                                   "counts": dict(Counter(o.get("research_status", o["formal_status"]) for o in by_id.values()))}
    return data
