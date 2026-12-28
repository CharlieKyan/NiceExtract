"""Publish a located process setting at its documented occasion and, when explicit, its participants."""

from collections import Counter, defaultdict
import re

from .dataset_citation import reading_sentence
from .dataset_identity import literal_name
from .dataset_subject_identity import _field_refs, _spans, verified_value_occurrences
from .execution import digest
from .verification_sources import evidence_exclusions, eligible_region


# A printed run identifier can be used as a cross-reference. A material,
# procedure name or shared input is not a unique identifier for a run.
_RUN = re.compile(r"\b(?i:run|trial|experiment|test)\s+(?:#\s*)?(?:[A-Z]{1,6}(?:[-.]\w+|\d+)?|\d+[A-Za-z]?)\b"
                  r"|(?:试验|实验|测次)\s*(?:编号\s*)?[A-Z0-9][A-Za-z0-9.-]*(?![A-Za-z0-9])")
_EXCEPTION = re.compile(r"\b(?:except\w*|instead|respectively|separately|whereas|unless|but|only|not|"
                        r"average|mean|total|combined|either|or|while|then|before|after|compared)\b|"
                        r"[;；]|除外|例外|仅|分别|平均|合计|总和|另行|但|随后", re.I)
_LIST = r"(?:\s*(?:,\s*(?:(?:and|与|和)\s*)?|、|，|与|和|及|\band\b)\s*)"
_GROUP_ACTION = (r"\s+(?:were\s+|was\s+)?(?:(?:both|all|each|also|further)\s+)*"
                 r"(?:tested|measured|evaluated|examined|used|applied|participated|underwent)\b"
                 r"|\s*(?:均|共同|都|分别)?(?:参加|参与|接受测试|进行了?试验|用于)")


def _named_participants(data, source):
    """Only original, cited row names can be propagated to a new setting."""
    names = defaultdict(set)
    subjects = {obj["object_id"] for obj in data["lineage"]["objects"] if obj.get("is_table_subject")}
    for obs in data["observations"]:
        label = obs.get("entity")
        if (not isinstance(label, str) or not label or obs.get("field_excluded") or obs.get("blockers")
                or obs.get("projection_reason") == "evidence_in_unread_source"):
            continue
        bound = obs.get("binding_status") == "supported" and obs.get("subject_id") in subjects
        identity = obs["field"] in data["identity_fields"] and label == obs["value"]
        if not (bound or identity):
            continue
        for ref in _spans(source, _field_refs(obs, {"entity"})):
            if re.search(literal_name(label), ref["quote"]):
                names[label].add(obs.get("subject_id") if bound else None)
    return {name: next(iter(ids - {None}), None) for name, ids in names.items()
            if len(ids - {None}) <= 1}


def _member_evidence(source, settings, names, blocked):
    if not names:
        return {}
    words = "|".join(literal_name(s) for s in sorted(names, key=len, reverse=True))
    one = "(?:" + words + ")"
    group = re.compile(r"^(?:(?i:the\s+)?(?i:samples?|specimens?|subjects?|devices?)\s+)?"
                       + "(?P<list>" + one + "(?:" + _LIST + one + ")*)" + "(?:" + _GROUP_ACTION + ")")
    named = re.compile(words)
    result = {}
    for sentence in settings:
        if _EXCEPTION.search(sentence["quote"]):
            continue
        offsets = {sentence["start"]}
        run = list(_RUN.finditer(sentence["quote"]))
        if len(run) == 1:
            # Inspect other mentions only for this exact printed identifier.
            # A second statement assigning a different setting is ambiguous.
            mentions = [reading_sentence(source, {"start": m.start(), "end": m.end()})
                        for m in re.finditer(literal_name(run[0][0]), source)]
            related = [s for s in mentions if s and s["start"] != sentence["start"]]
            if any(_EXCEPTION.search(s["quote"]) or not group.match(s["quote"].strip()) for s in related):
                related = []
            offsets.update(s["start"] for s in related
                           if eligible_region(s["start"], s["end"], len(source), blocked))
        members = {}
        for start in sorted(offsets):
            ref = reading_sentence(source, {"start": start, "end": start + 1})
            statement = ref["quote"].strip()
            match = group.match(statement)
            if not match:
                continue
            if named.search(statement, match.end()):
                continue
            if start != sentence["start"]:
                # The named subjects must actually be tested *in* this run.
                # A comparison with results from the run does not assign them.
                rest = statement[match.end():].strip().rstrip(".。")
                if not re.fullmatch(r"(?:(?i:in|under|during|using)\s+|于|在)?" + re.escape(run[0][0]), rest):
                    continue
            # A following qualification can override the list without repeating
            # the run name. Stop the transfer if this paragraph names an exception.
            following = re.split(r"\r?\n\s*\r?\n", source[ref["end"]:], maxsplit=1)[0]
            if _EXCEPTION.search(following):
                continue
            for name in named.findall(match["list"]):
                members[name] = ref, statement[match.end():].strip()
        result[sentence["start"]] = members
    return result


def _quantity(obs, printed):
    quantity = re.escape(printed)
    if obs.get("unit") and not printed.endswith(obs["unit"]):
        quantity += r"\s*" + re.escape(obs["unit"])
    return quantity


def _governs_setting(rest, obs, printed):
    """The test verb must govern this setting, including the particular value and unit."""
    prop, quantity = re.escape(obs.get("source_property") or ""), _quantity(obs, printed)
    english = (r"(?:at|under|with)\s+(?:(?:an?|the)\s+)?(?:" + prop + r"\s*(?:of|=|:)?\s*)?" + quantity)
    chinese = r"(?:在|采用)?\s*" + prop + r"\s*(?:为|为约|=|：)?\s*" + quantity + r"(?:下)?"
    return re.fullmatch("(?:" + english + "|" + chinese + r")[.。]?", rest, re.I) is not None


def _run_setting(sentence, run, obs, printed):
    """A run mention in a calibration, preparation or comparison is insufficient."""
    prop, occasion = re.escape(obs.get("source_property") or ""), re.escape(run)
    owner = (r"(?:(?:the\s+)?" + prop + r"\s+(?:in|of|during|for)\s+" + occasion +
             r"|(?:in|during|for)\s+" + occasion + r",?\s+(?:the\s+)?" + prop + ")")
    claim = owner + r"\s+(?:is|was|equals)\s+" + _quantity(obs, printed)
    zh = occasion + r"(?:中|期间)?(?:的)?\s*" + prop + r"\s*(?:为|=|：)\s*" + _quantity(obs, printed)
    return re.fullmatch("(?:" + claim + "|" + zh + r")[.。]?", sentence["quote"].strip(), re.I) is not None


def reread_procedure(data, source, obs, record, identities):
    """A procedure can bear a setting without being an individual in the identity column."""
    owner = record['label']
    if (not owner or not obs.get('reading_review') or obs.get('binding_status') != 'as_extracted'
            or obs.get('measurement_use') != 'process_setting' or obs.get('statement_basis') != 'reported'
            or len(data['identity_fields']) != 1 or record['direct_label'] != owner
            or any(owner in (name, alias) for name, alias, _ in identities)):
        return None
    # Verify the original occurrence in both claims. A matching string from a
    # different setting, or a procedure that is itself a declared row, will not do.
    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1:
        return None
    start, end = hits[0]
    sentence = reading_sentence(source, {'start': start, 'end': end})
    if not sentence or not re.fullmatch(r'(?:the\s+)?' + re.escape(owner)
            + r'\s+(?:was|were|is|are)\s+(?:performed|conducted|carried out|undertaken|executed)\s+'
              r'(?:in|at|under|using|with)\s+(?:a\s+|an\s+|the\s+)?',
            source[sentence['start']:start].strip() + ' ', re.I):
        return None
    subjects = {o['object_id'] for o in data['lineage']['objects'] if o.get('is_table_subject')}
    for other in data['observations']:
        if (other.get('value') != owner or other['field'] in {*data['identity_fields'], obs['field']}
                or other.get('subject_id') not in subjects or other.get('entity') == owner
                or other.get('binding_status') != 'supported' or other.get('target_match') != 'supported'
                or (other.get('fit') or {}).get('status') != 'supported' or other.get('field_excluded')):
            continue
        proofs = _spans(source, _field_refs(other, {'value'}))
        if any(r['start'] <= sentence['start'] < r['end'] and owner in r['quote'] for r in proofs):
            occasion = 'occasion-' + digest([data['source_sha256'], sentence['start'], sentence['end'], None])[:24]
            return {**record, 'label': None, 'id': occasion, 'direct_id': occasion, 'basis': 'reported',
                    'record_level': 'experiment', 'occasion': occasion, 'occasion_label': owner,
                    'route': 'experiment_setting', 'evidence': _spans(source, [sentence, *record['evidence']])}
    return None


def paired_names(label, names):
    members = re.split(r'\s+and\s+|\s*[与和及]\s*', label)
    return members if len(members) == 2 and len(set(members)) == 2 and all(m in names for m in members) else []


def member_mentions(data, source, rejected):
    mentions = defaultdict(list)
    if len(data['identity_fields']) != 1:
        return mentions
    for obs in data['observations']:
        name = obs.get('entity')
        if not name or obs['field'] not in data['identity_fields'] or obs['value'] != name:
            continue
        direct, target = obs.get('direct') or {}, obs.get('target') or {}
        eligible = (obs['observation_id'] not in rejected and obs.get('citation_status') == 'located'
                    and not obs.get('blockers') and not obs.get('field_excluded') and not obs.get('filing_suppressed')
                    and obs.get('target_match') != 'unsupported' and direct.get('status') == target.get('status') == 'supported'
                    and direct.get('label') == target.get('label') == name)
        for ref in _spans(source, _field_refs(obs, {'entity','value'})):
            if re.search(literal_name(name), ref['quote']):
                mentions[name].append((ref, eligible))
    return mentions


def shared_description(source, obs, record, members, mentions, subject_words):
    """Distribute an explicitly shared predicate to its two printed subjects."""
    label = record['direct_label']
    if (not members or record['label'] != label or obs.get('source_kind') != 'prose' or obs.get('entity') != label
            or obs.get('numeric_value') or obs.get('unit') or obs.get('statement_basis') != 'reported'):
        return []
    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1:
        return []
    start, end = hits[0]
    sentence = reading_sentence(source, {'start': start, 'end': end})
    if (not sentence or _EXCEPTION.search(sentence['quote']) or re.search(
            r'\b(?:together|jointly|collectively|mixture|joint|mixed|may|might|could|possibly|hypothesis|assum\w*|'
            r'if|whether|no|neither|never|without|unclear|unknown|uncertain|doubt\w*)\b|[?？]|混合|联合|可能|是否|假设|未|不',
            sentence['quote'], re.I)):
        return []
    for member in members:
        located = [ok for ref, ok in mentions[member] if ref['start'] < sentence['end'] and ref['end'] > sentence['start']]
        if not located or not all(located):
            return []
    # Match the predicate through the start of this value. A qualifier for a
    # neighbouring verb, another clause, or a different value cannot distribute it.
    pair = literal_name(label)
    verb = r'(?:follow(?:ed|s)?|use[ds]?|under(?:go|went)|show(?:ed|s)?|exhibit(?:ed|s)?|contain(?:ed|s)?|receiv(?:ed|e)|had|have|produce[ds]?)'
    direct = r'(?:both\s+' + pair + r'|' + pair + r'\s+(?:both|each))'
    # A pronoun after "indicates that" may introduce different objects. It
    # must repeat the participant class in the task's identity definition.
    indirect = (r'(?:the\s+)?(?:results?|measurements?|observations?|formation|data|responses?|readings?)\b'
                r'[^.;!?]*?\s+(?:over|for|from|on|of)\s+' + pair + r'\s+(?:indicates?|shows?|demonstrates?)\s+that\s+'
                r'both\s+(?P<kind>[A-Za-z]+)')
    lead = r'(?:(?:thus|therefore|accordingly),\s*)?(?:' + direct + '|' + indirect + r')\s+' + verb + r'\s+(?:the\s+|an?\s+)?'
    zh = pair + r'\s*(?:均|都|各自)\s*(?:采用|使用|遵循|含有|表现为|得到|接受)\s*'
    prefix = source[sentence['start']:start].lstrip()
    claim = re.fullmatch('(?:'+lead+'|'+zh+')', prefix, re.I)
    suffix = source[end:sentence['end']]
    if (not claim or claim['kind'] and claim['kind'].casefold().removesuffix('s') not in subject_words
            or not re.fullmatch(r'\s*(?:[.。]|(?:through|in|at|on|under|with)\s+[^;!?]+)?\s*',suffix,re.I)):
        return []
    occasion = 'occasion-' + digest([sentence['start'], sentence['end'], label])[:24]
    return [{**record, 'label': member, 'id': 'mention-' + digest([record['direct_id'], member])[:24],
             'route': 'shared_statement', 'record_level': 'subject', 'occasion': occasion,
             'occasion_label': label, 'evidence': _spans(source, [sentence, *record['evidence']])}
            for member in members]


def experiment_settings(data, source, excluded, uncertain_rows):
    """Return one or more row placements per reading without changing its original owner."""
    blocked = evidence_exclusions(data)
    restricted = {oid for action in (data.get("subject_organization") or {}).get("decisions", ())
                  for oid in action.get("observation_ids", ())}
    settings = {}
    for obs in data["observations"]:
        oid = obs["observation_id"]
        field = obs["field"]
        prop = obs.get("source_property") or ""
        literal_field = (prop and prop.casefold() == field.casefold()
                         and data["field_definitions"][field].casefold() in {"", prop.casefold()}
                         and (obs.get("fit") or {}).get("reason") == "field_definition_unresolved")
        if (not obs.get("missing_setting_owner") or oid in excluded or oid in restricted
                or obs.get("row_ids") or obs["field"] in data["identity_fields"]
                or obs.get("source_kind") != "prose" or obs.get("target_match") == "unsupported"
                or not literal_field and obs.get("target_match") != "supported"
                or obs.get("measurement_use") != "process_setting" or obs.get("statement_basis") != "reported"
                or obs.get("blockers") or obs.get("fit_blockers") or obs.get("field_excluded")
                or obs.get("row_relations") or obs.get("filing_disagreement") or obs.get("projection_reason")
                or obs.get("statistic_kind") not in {None, "value", "point", "range"}
                or obs.get("field_type_status") in {"review", "excluded"}
                or not literal_field and (obs.get("fit") or {}).get("status") != "supported"
                or obs.get("citation_status") != "located"):
            continue
        hits = verified_value_occurrences(source, obs)
        if len(hits) != 1:
            continue
        start, end = hits[0]
        sentence = reading_sentence(source, {"start": start, "end": end})
        refs = _spans(source, _field_refs(obs, {"value", "unit", "conditions"}))
        if (not sentence or not refs or not any(r["start"] <= start < end <= r["end"] for r in refs)
                or literal_field and not re.search(literal_name(prop), sentence["quote"], re.I)
                or any(not eligible_region(r["start"], r["end"], len(source), blocked) for r in [sentence, *refs])):
            continue
        settings[oid] = sentence, _spans(source, [sentence, *refs]), obs, source[start:end]
    if not settings:
        return {}
    names = _named_participants(data, source) if len(data["identity_fields"]) == 1 else {}
    statements = {s["start"]: s for s, _, _, _ in settings.values()}
    participants = _member_evidence(source, statements.values(), names, blocked)
    repeated = {start for (start, _), n in Counter((s["start"], o["field"]) for s, _, o, _ in settings.values()).items()
                if n > 1}
    result = {}
    for oid, (sentence, refs, obs, printed) in settings.items():
        run = list(_RUN.finditer(sentence["quote"]))
        ambiguous = sentence["start"] in repeated or len(run) > 1 or _EXCEPTION.search(sentence["quote"])
        occasion = "occasion-" + digest([data["source_sha256"], sentence["start"], sentence["end"],
                                         oid if ambiguous else None])[:24]
        label = run[0][0] if len(run) == 1 else None
        direct = label or f'原文 [{sentence["start"]},{sentence["end"]})'
        placements = []
        members = {} if ambiguous or oid in uncertain_rows else participants.get(sentence["start"], {})
        for member, (proof, rest) in members.items():
            if proof["start"] == sentence["start"] and not _governs_setting(rest, obs, printed):
                continue
            if proof["start"] != sentence["start"] and not _run_setting(sentence, label, obs, printed):
                continue
            placements.append((member, names[member] or "mention-" + digest([occasion, member])[:24],
                               _spans(source, [*refs, proof])))
        result[oid] = [
            {"label": member, "id": mid, "direct_id": occasion, "direct_label": direct, "direct_scope": None,
             "scope": None, "notes": [], "route": "experiment_setting", "basis": "inferred" if member else "reported",
             "record_level": "subject" if member else "experiment", "occasion": occasion,
             "occasion_label": direct, "evidence": evidence}
            for member, mid, evidence in placements or [(None, occasion, refs)]]
    return result
