"""Check qualifications explicitly named by the task against local property evidence."""

import re
from collections import defaultdict
from functools import lru_cache
from html import unescape

from .dataset_statistics import _numbers, value_statistic
from .table_notation import _UNIT as _KNOWN_UNIT, header_labels
from .value_location import _math_spelling, locate_value


POLICY_COLUMNS = {"allowed_units": "unit", "allowed_purposes": "purpose",
                  "allowed_statistics": "statistic", "required_conditions": "conditions"}
VALUE_FORMS = {"description", "number", "quantity"}
_PRINTED_UNIT = re.compile(rf"(?:{_KNOWN_UNIT}|ppm|ppb|rpm|dB)(?:[/·](?:{_KNOWN_UNIT}|L))?$")


def _printed_unit(value, unit, *, quantity=False):
    if unit:
        return unit.strip()
    if _numbers(value, ""):
        return ""
    match = _PRINTED_UNIT.search(value)
    if match and match.start() and value[match.start() - 1] in "0123456789) \t⁰¹²³⁴⁵⁶⁷⁸⁹":
        return match[0]
    # An extraction that explicitly identifies a quantity can name an unfamiliar unit.
    if quantity and (match := re.search(r"(?<=\d)\s*([A-Za-zµμ°%‰Ω][\wµμ°%‰·/^⁻⁺+-]*)$", value)):
        return match[1]
    return ""


def value_form(value, unit):
    """Classify the entire value, keeping codes and descriptions containing digits intact."""
    spelling = str(value).strip()
    if spelling.startswith("$") and spelling.endswith("$"):
        spelling = spelling.strip("$").strip()
    spelling = spelling.replace(r"\%", "%").replace(r"\~", "~")
    spelling = re.sub(r"^(?:[<>]=?|[≤≥≈~])\s*", "", spelling)
    observed_unit = _printed_unit(spelling, unit)
    parts = spelling.replace(r"\pm", "±").split("±")
    if len(parts) <= 2 and all(_numbers(part, observed_unit) for part in parts):
        return "quantity" if observed_unit else "number"
    # Judge a shared scale on the complete printed expression, keeping the stored value and unit intact.
    magnitude = spelling.removesuffix(observed_unit).strip() if observed_unit else spelling
    normalized = _math_spelling(magnitude)
    if normalized and (scaled := re.fullmatch(r"(.+)×10\^[+-]?\d+", normalized)):
        if _numbers(scaled[1].strip("()"), observed_unit):
            return "quantity" if observed_unit else "number"
    return "description"


def field_policy_blockers(observation, policy):
    reasons = []
    for key, allowed in policy.items():
        actual = (_policy_form(observation, allowed) if key == "allowed_value_forms"
                  else observation.get(POLICY_COLUMNS[key]))
        if actual not in allowed and not (key == "allowed_value_forms" and actual is None):
            reasons.append(key)
    return reasons


def _policy_form(obs, allowed):
    role = obs.get("value_role")
    value = str(obs.get("value", "")).strip()
    form = value_form(value, obs.get("unit"))
    if role in {"label", "description"}:
        return "description"
    if role == "quantity":
        return "quantity" if obs.get("unit") or _printed_unit(value, None, quantity=True) else (
            "number" if form == "number" else None)
    if form == "number" and "description" in allowed and "number" not in allowed:
        # A digit-only spelling could be a categorical label or a dimensionless reading.
        return None
    if form == "description" and "description" not in allowed and re.match(r"^[<>≤≥≈~+−-]?\s*\d", value):
        return None
    return form


def _reading_kind(kind, role, raw, unit):
    form = value_form(raw, unit)
    if role in {"label", "description"}:
        return "text"
    if role == "quantity" or form == "quantity" or kind == "numeric" and form == "number":
        return "numeric"
    if form == "number" or (re.search(r"\d", raw) and (kind == "numeric" or re.match(r"^[<>≤≥≈~+−-]?\s*\d", raw))):
        return "unknown"
    return "text"


def _typed_measurement(source, obs, raw, unit):
    # The bound/mean detector still reads the original occurrence and its context.
    # Only the numeric spelling is simplified when a whole expression has a shared scale.
    numeric_spelling, scale = None, ""
    expression = raw.strip("$").strip().removesuffix(unit).strip()
    scaled = re.fullmatch(r"(.+)(×10\^[+−-]?\d+)", _math_spelling(expression) or "")
    if scaled and _numbers(scaled[1].strip("()"), ""):
        numeric_spelling, scale = scaled[1].strip("()"), scaled[2]
    statistic, parts = value_statistic(source, {**obs, "unit": unit}, obs.get("table_context"),
                                      numeric_spelling=numeric_spelling)
    shape = {"value": "scalar", "avg": "scalar", "min": "scalar", "max": "scalar",
             "range": "range", "bound": "bound"}.get(statistic)
    if not shape:
        return None, {}
    statistic_parts = {k: v + scale if k in {"value", "min", "max", "avg", "lower_bound", "upper_bound"} else v
                       for k, v in parts.items()}
    obs.update(statistic_kind=statistic, statistic_parts=statistic_parts)
    numeric_parts = {"value": parts["value" if statistic == "value" else statistic]} if shape == "scalar" else dict(parts)
    if shape == "scalar" and "qualifier" in parts:
        numeric_parts["qualifier"] = parts["qualifier"]
    if scale:
        numeric_parts["scale"] = scale
    return shape, numeric_parts


def apply_value_type(source, obs, contract, legacy_forms):
    """Use the model's semantic role separately from the shape of the printed measurement."""
    if not contract:
        if legacy_forms and _policy_form(obs, legacy_forms) is None:
            obs.update(field_type_status="review", field_type_reason="值的写法不足以确认是否符合字段要求", eligible=False)
        return
    kind, role = contract["kind"], obs.get("value_role", "unknown")
    raw = unescape(str(obs["value"])).strip()
    unit = _printed_unit(raw, obs.get("unit"), quantity=role == "quantity")
    reading = _reading_kind(kind, role, raw, unit)
    role_conflict = (role in {"label", "description"} and bool(obs.get("unit"))
                     and value_form(raw, unit) == "quantity")

    shape, parts = None, {}
    if reading == "numeric":
        shape, parts = _typed_measurement(source, obs, raw, unit)
    else:
        # A material grade may have a numeric spelling. Its digits must not create numeric statistics.
        obs.update(statistic_kind=None, statistic_parts={})
    obs.update(numeric_shape=shape, numeric_value=parts, numeric_unit=(unit or None) if reading == "numeric" else None)

    status, reason = "compatible", ""
    if role_conflict:
        status, reason = "review", "模型将值解释为名称或描述，同时又为这个数报告了单位"
    elif kind == "unknown":
        status, reason = "unspecified", "任务尚未确定字段类型"
    elif reading == "unknown":
        status, reason = "review", "尚不能判明是名称、描述还是测量值"
    elif kind not in {reading, "mixed"}:
        decisive = role in {"quantity", "label", "description"} or reading == "numeric" and bool(unit)
        status = "excluded" if contract["source"] == "user" and decisive else "review"
        reason = "原读数的含义与任务字段类型有分歧"
    elif reading == "numeric" and not shape:
        status, reason = "review", "保留原值，数值形式尚未可靠辨认"
    elif shape and shape not in contract.get("shapes", ("scalar", "range", "bound")):
        status = "excluded" if contract["source"] == "user" else "review"
        reason = "原数值形式不在字段要求的范围内"
    obs.update(field_type_status=status, field_type_reason=reason)
    if status == "review":
        obs["eligible"] = False
    elif status == "excluded":
        obs.update(field_excluded=True, eligible=False)
        obs.setdefault("projection_reason", "task_field_type")


def _requested_property(definition):
    # Only use a short, literal property label. Arbitrary instructions require semantic review.
    head = re.split(r"[，,。.;；\n]", definition, maxsplit=1)[0].strip()
    if re.search(r"[\u3400-\u9fff]", head):
        head = head.rsplit("的", 1)[-1]
        head = re.sub(r"^(?:各类|各种|各项|所有|任意)", "", head)
        return head if re.fullmatch(r"[\u3400-\u9fff]{2,16}", head) and not re.search(r"或|以及|包括|和|及", head) else ""
    head = re.sub(r"^(?:the\s+)?(?:reported\s+)?(?:(?:all|any)\s+(?:types\s+of\s+)?)?", "", head, flags=re.I)
    head = re.split(r"\s+(?:of|for)\s+", head, maxsplit=1, flags=re.I)[0].strip()
    return head if re.fullmatch(r"[a-zA-Z]+(?:[ -][a-zA-Z]+){0,4}", head) else ""


def _excluded_properties(definition):
    # All property names come from the user's definition, including exclusions.
    patterns = (r"只有([^，。；;]+?)的表述时[，,]\s*不(?:改称|视为|作为)",
                r"(?:^|[.;]\s*)exclude(?:s)?\s+([^.;]+)")
    for pattern in patterns:
        for match in re.finditer(pattern, definition, re.I):
            for term in re.split(r"、|或者|或|,|\s+and\s+|\s+or\s+", match[1], flags=re.I):
                if term.strip():
                    yield term.strip()


@lru_cache(maxsize=256)
def _conditional_properties(definition):
    """Read the *named* exception and its target from an explicit conditional field definition."""
    if not any(term in definition.casefold() for term in ("只有", "仅当", "only if", "only when", "unless")):
        return ()
    rules = []
    sentences = re.split(r"[。；;]|\.(?=\s|$)", definition)
    attribution = (r"(?:the\s+)?(?:authors?|source|paper)\s+(?:(?:also|explicitly)\s+)*"
                   r"(?:says?|states?|shows?|confirms?)\s+(?:that\s+)?")
    relation = r"\s+(?:also\s+)?(?:represents?|is equivalent to)\s+(?:the\s+)?"
    directive = r"(?:use|accept|include|record|report)\s+(?:the\s+)?([a-z][a-z -]{0,60}?)\s+"
    for index, sentence in enumerate(sentences):
        gate = re.search(r"(?:只有|仅当)(?:作者|原文|文中|文献)?(?:另行|明确|另外|特别)*(?:说明|表明|指出|证实|注明)"
                         r"([^，,。；;]{0,32}?)(?:也|亦|同时)?(?:代表|等同于|用作)"
                         r"([^，,。；;]{1,32}?)时[，,]?\s*才", sentence)
        if gate and gate[1] not in {"", "它", "其", "该值", "这一数值", "这些值"}:
            rules.append((gate[1].strip(), gate[2].strip()))
        elif gate and index:
            # An anaphoric "it" qualifies only the enumerated properties in the preceding clause.
            antecedent = re.search(r"(?:^|[，,])\s*([^，,。；;]+?)"
                                    r"(?:有各自的|各有其|分别具有不同的|具有不同的)(?:直接对象|含义|用途)", sentences[index-1])
            if antecedent:
                rules.extend((s.strip(), gate[2].strip()) for s in re.split(r"、|和|与|及|或", antecedent[1]) if s.strip())
        # "Do not use X unless ..." and "Use X only if ..." have the same gate.
        statement = sentence.strip()
        negative = re.match(r"do\s+not\s+", statement, re.I)
        connective = r"unless\s+" if negative else r"only\s+(?:if|when)\s+"
        gate = re.fullmatch(directive + connective + attribution + r"(?:it|this value)" + relation
                            + r"([a-z][a-z -]{0,60})", statement[negative.end() if negative else 0:], re.I)
        if gate:
            rules.append((gate[1].strip(), gate[2].strip()))
        # Inverted instruction: "Only when ... X represents Y should X be included".
        gate = re.fullmatch(r"\s*only\s+(?:when|if)\s+" + attribution + r"(?:the\s+)?"
                            r"(?P<prop>[a-z][a-z -]{0,60}?)" + relation
                            + r"(?P<target>[a-z][a-z -]{0,60}?)\s*,?\s*(?:may|should|can)\s+(?:the\s+)?"
                            r"(?P=prop)\s+be\s+(?:accepted|recorded|included|used)\s*", sentence, re.I)
        if gate:
            rules.append((gate["prop"].strip(), gate["target"].strip()))
    return tuple(dict.fromkeys((prop, target) for prop, target in rules if prop and target))


def _equivalence_statement(text, prop, target):
    source_name, wanted = re.escape(prop), re.escape(target)
    subject = "(?:" + source_name + r"|该值|此值|这一数值|该读数|其|它)"
    cn = (r"(?:本文|本实验|此处)?(?:中)?\s*(?:(?:将|把|取)" + subject + r"(?:也|亦|同时)?(?:用作|视为|作为)"
          + "|" + subject + r"(?:也|亦|同时|即)?(?:代表|等同于|用作|视为|作为|即为))\s*" + wanted)
    en = (r"(?:(?:the\s+)?" + source_name + r"|this (?:value|reading)|it)\s+(?:also\s+)?"
          r"(?:represents|is equivalent to|is used as)\s+(?:the\s+)?" + wanted)
    return re.fullmatch(cn + "|" + en, text.strip().rstrip(".。"), re.I) is not None


def _conditional_source(source, obs):
    from .dataset_citation import reading_clause, reading_sentence
    from .dataset_subject_identity import _spans, verified_value_occurrences

    if obs.get("source_kind") == "table":
        table = obs.get("table_context") or {}
        if not table.get("gap") and not table.get("qualifier_gap"):
            return ([s["quote"] for s in _spans(source, table.get("headers", ()))], None,
                    _spans(source, table.get("condition_context", ())))
        return [], None, []
    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1:
        return [], None, []
    start, end = hits[0]
    hit = {"start": start, "end": end}
    sentence = reading_sentence(source, hit)
    if not sentence:
        return [], None, []
    clause = reading_clause(source, sentence["start"], sentence["end"], hit)
    if not clause:
        return [], None, []
    # "This value" refers to the just-reported quantity. Do not cross another
    # assertion, a paragraph, a sample name or a second reading to resolve it.
    unit = re.escape(str(obs.get("unit") or ""))
    # Keep the remainder of the assertion: a comma may introduce an exception
    # to an otherwise affirmative statement ("..., except for A").
    link = re.match(r"[ \t]*(?:" + unit + r")?[ \t]*[，,。.;；][ \t]*([^。.!！?？\r\n]+)", source[end:])
    refs = [{"start": end + link.start(1), "end": end + link.end(1), "quote": link[1]}] if link else []
    prefix = source[clause["start"]:start].rstrip()
    return [re.sub(r"(?:为|是|[:=：]|\b(?:is|was|of))\s*$", "", prefix, flags=re.I).rstrip()], clause, refs


def _printed_alternative(text, prop, target, owner):
    # Check the occurrence's own property even if a model renamed it. Allow
    # intervening subject/condition phrases without crossing a second assertion.
    prop_pattern = re.escape(prop)
    if prop.isascii() and prop[0].isalnum():
        prop_pattern = r"(?<!\w)" + prop_pattern + r"(?!\w)"
    for match in re.finditer(prop_pattern, text, re.I):
        tail = text[match.end():].strip()
        if not tail:
            return True
        if target.casefold() in tail.casefold():
            continue
        if owner and re.fullmatch(r"(?:(?:which|that) we (?:measured|observed|reported) )?"
                                  r"(?:of|for)\s+" + re.escape(owner), tail, re.I):
            return True
        if re.fullmatch(r"(?:(?:measured|reported|observed)\s+)?(?:at|under)\s+[\w°%-]+(?:\s+[\w°%-]+){0,4}", tail, re.I):
            return True
        if re.fullmatch(r"在[^，,；;。！？\s]{1,16}(?:时|下)(?:测得)?", tail):
            return True
    return False


def apply_conditional_property(source, obs, definition):
    rules = _conditional_properties(definition)
    if not rules:
        return
    printed, local, following = _conditional_source(source, obs)
    reported = (obs.get("source_property") or obs.get("property_name") or "").casefold()
    matches = []
    for prop, target in rules:
        if (reported == prop.casefold()
                or any(_printed_alternative(s, prop, target, obs.get("entity")) for s in printed)):
            matches.append((prop, target))
    if not matches:
        return
    proof = []
    if len(matches) == 1:
        prop, target = matches[0]
        proof = [s for s in following if _equivalence_statement(s["quote"], prop, target)]
        if proof and local:
            proof.insert(0, local)
    prior = obs["fit"]
    if proof:
        obs["field_equivalence_evidence"] = proof
        if (not obs.get("field_excluded") and not obs.get("fit_blockers") and not obs.get("blockers")
                and (prior["status"] == "supported" or prior.get("reason") in {"field_definition_unresolved", "field_qualifier_unverified"})):
            obs["fit"] = {**prior, "status": "supported", "reason": "source_property_equivalence",
                          "evidence": proof, "prior_decision": prior}
    else:
        obs.update(eligible=False, filing_suppressed=True, projection_reason="property_equivalence_unverified")
        obs["fit"] = {**prior, "status": "unknown", "reason": "property_equivalence_unverified", "prior_decision": prior}


_CLAUSE_BREAK = re.compile(r"[，,；;。！？!?\n]|(?<!\d)\.(?=\s)")
_MEASUREMENT = re.compile(r"\b(?:measured|observed|(?:determined|obtained) by (?:physical |experimental )?testing)\b|"
                          r"实测|(?:实验|试验|实际|现场)测得|(?:实验|试验)测量", re.I)
_TARGET_LABEL = r"\b(?:design target|specified target|planned value)\b|设计目标|设定目标|目标值"
_OTHER_USE = re.compile(r"\b(?:planned|targets?|design|unmeasured|estimated|predicted|simulated|modeled|modelled|"
                        r"computed|calculated)\b|计划|目标|设计|模拟|估算|模型|计算值|预测", re.I)


def _admits_other_uses(text):
    for clause in re.split(r"[，,。.;；\n]", text):
        if (_OTHER_USE.search(clause) and not re.search(
                r"\b(?:exclude\w*|without|omit|not)\b|排除|不含|不收|不接受|剔除", clause, re.I)):
            return True
    return False


def _measurement_field(definition):
    head = re.split(r"[，,。.;；\n]", definition, maxsplit=1)[0].strip()
    return bool(_MEASUREMENT.search(head) and not _admits_other_uses(definition)
                and not re.search(r"\bor\b|或", head, re.I)
                and not re.search(r"\b(?:not|exclude|unmeasured)\b|不含|不收|排除|非实测", head, re.I))


def _measurement_task(description):
    # A restriction on a single named property is not a restriction on every column.
    # Match a complete instruction about the results to collect. Other task wording
    # remains available to the semantic extractor in the original task description.
    if _admits_other_uses(description):
        return False
    clauses = re.split(r"[。.!！；;\n]+", description)
    return any(re.fullmatch(
        r"(?:(?:请)?(?:只|仅)?(?:整理|抽取|提取|收录|记录|收)(?:本次|本项|本)?(?:实验|试验|研究)?(?:的)?"
        r"(?:实测(?:的)?|测量(?:的)?|实验测得的)(?:结果|数值|数据|值)|"
        r"(?:collect|extract|record|report) (?:only )?(?:the )?(?:measured (?:results|values)|measurement results)"
        r"(?: (?:of|from|for) (?:this|the) (?:study|experiment|test))?)(?: only)?[。.!！]?",
        clause.strip(), re.I) for clause in clauses)


def _planned_reading(clauses, value_pattern):
    """Distinguish an explicitly attributed design value from a requested measurement."""
    pairing = re.compile(r"(?P<label>" + _TARGET_LABEL + ")"
                         r"\s*(?:(?:of|was|is|为|[=:：])\s*)?" + value_pattern.pattern, re.I)
    result = None
    for clause in clauses:
        pair = pairing.search(clause)
        if pair is None:
            # A separate explicit measurement of this same value is compatible.
            if re.search(r"\b(?:measured|observed)\b|实测", clause, re.I):
                return None
            continue
        if re.search(r"\b(?:not|met|matched|attained|achieved|measured|observed)\b|并非|不是|达到|测得|实测", clause[:pair.start()], re.I):
            return None
        result = pair["label"]
    return result


def _local_reading_use(source, obs):
    """Recognize the purpose stated at this value's own occurrence, including in an old answer."""
    from .dataset_citation import reading_clause, reading_sentence
    from .dataset_subject_identity import verified_value_occurrences

    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1:
        return None
    start, end = hits[0]
    hit = {"start": start, "end": end}
    sentence = reading_sentence(source, hit)
    if not sentence:
        return None
    clause = reading_clause(source, sentence["start"], sentence["end"], hit)
    prefix = source[clause["start"]:start]
    if _planned_reading([source[clause["start"]:end]], re.compile(re.escape(source[start:end]) + "$")):
        return "design_target", clause
    local_measure = re.search(r"(?:\b(?:measured|observed)(?: [a-z]+)? (?:of |was |is |at |as )?|"
                              r"(?:实测|测得)(?:的)?(?:[\u3400-\u9fff]{1,6}[为是])?)\s*$", prefix, re.I)
    if local_measure and not re.search(r"\b(?:not|never|expected|predicted)\b|(?:未|非|并非)实测", prefix, re.I):
        return "measured", clause
    return None


def apply_requested_use(source, obs, definition, *, measurement_task=False):
    """Keep the original use on the reading; restrict delivery only on an explicit request."""
    required = measurement_task or _measurement_field(definition)
    if not obs.get("unit") and not obs.get("numeric_value") and not _numbers(obs.get("value"), ""):
        return
    use = obs.get("measurement_use") or "unspecified"
    evidence = []
    supported_measure = bool(obs.get("measurement_use_evidence") or obs.get("measurement_method_local"))
    if obs.get("source_kind") == "prose":
        local = _local_reading_use(source, obs)
        supported_measure = bool(local and local[0] == "measured")
        if local and (local[0] == "design_target" or use == "unspecified"):
            use, ref = local
            evidence.append(ref)
    elif required and use == "measured":
        path = obs.get("table_context") or {}
        supported_measure = supported_measure or any(_measurement_field(h["quote"]) for h in path.get("headers", ()))
    if evidence:
        obs.update(measurement_use=use, measurement_use_evidence=evidence)
    if required and (use != "measured" or not supported_measure):
        unresolved = use in {"unspecified", "table_reported", "measured"}
        reason = "requested_measurement_unverified" if unresolved else "nonmeasurement_in_measurement_field"
        obs.update(eligible=False, filing_suppressed=True, projection_reason=reason)
        if not unresolved:
            obs["field_excluded"] = True
        if obs["fit"]["status"] != "contradicted":
            prior = obs["fit"]
            obs["fit"] = {**prior, "status": "unknown" if unresolved else "contradicted",
                          "reason": reason, "evidence": evidence or prior.get("evidence", []), "prior_decision": prior}


def reference_only_setting(item, spans):
    """Flag an assignment citing its claimed owner solely as the basis of the setting.

    This check never infers the actual target or selects a replacement field.
    """
    owner, value = item.get("entity"), item.get("value")
    if not isinstance(owner, str) or not owner.strip() or value is None:
        return False
    for span in spans:
        text = span["quote"]
        for match in re.finditer(
            r"(?:根据|依据)(?P<reference>[^。；;\n]+?)[，,]?\s*(?:将|把)(?P<assignment>[^。；;\n]+)"
            r"|(?:\bbased on\b|\busing\b)(?P<basis>[^,;\n]+),\s*(?P<setting>[^;\n]+)",
            text, re.I,
        ):
            basis = match["reference"] or match["basis"]
            assignment = match["assignment"] or match["setting"]
            if (owner in basis and owner not in assignment
                    and not re.search(r"\b(?:its|their|this|the same)\b|其|该|本身", assignment, re.I)
                    and re.search(r"设[置定]为|\b(?:was |is )?(?:set|configured) to\b", assignment, re.I)
                    and locate_value(assignment, value, 0, len(assignment))):
                return True
    return False


def checked_field_fit(definition, item, fit, fact_evidence):
    """Return a stricter field decision only when the local evidence explains the change."""
    if not isinstance(definition, str) or not fact_evidence or fit["status"] == "contradicted":
        return fit
    if item.get("target_match") == "unsupported":
        return {**fit, "status": "contradicted", "reason": "legacy_field_mismatch"}
    if fit["status"] == "unknown" and fit["reason"] not in {"field_definition_unresolved", "extraction_checks_unresolved"}:
        return fit
    if any(b.get("code") != "target_field_unknown" for b in item.get("blockers", [])):
        return fit

    requested = _requested_property(definition)
    raw_value = item.get("value")
    value = "" if raw_value is None else str(raw_value).strip()
    if not value:
        return fit
    quotes = [s["quote"] for s in fact_evidence]
    value_pattern = re.compile(r"(?<!\d)" + re.escape(value) + r"(?!\d)")
    local = [clause.strip().casefold() for q in quotes for clause in _CLAUSE_BREAK.split(q)
             if value_pattern.search(clause)]
    if not local:
        return fit
    if item.get("source_kind") != "table" and _measurement_field(definition):
        planned = _planned_reading(local, value_pattern)
        if planned:
            return {**fit, "status": "contradicted", "reason": "planned_value_in_measurement_field",
                    "requested_property": requested, "reported_property": planned, "evidence": fact_evidence}
    if not requested:
        return fit
    # The value and the explicit absence of the requested property must belong to
    # the same statement, without a new subject between the delimiter and denial.
    denial = re.compile(r"^\s*(?:(?:but|whereas)\s+|但|而)?(?:the\s+)?"
                        + re.escape(requested) + r"\s*(?:(?:was|is)\s+)?(?:not (?:measured|reported)\b|未测|未报告)",
                        re.I)
    for quote in quotes:
        for sentence in re.split(r"[。!?！？\n]|(?<!\d)\.(?=\s)", quote):
            clauses = re.split(r"[,，;；]", sentence)
            if any(value_pattern.search(left) and denial.match(right) for left, right in zip(clauses, clauses[1:])):
                return {**fit, "status": "contradicted", "reason": "requested_property_unreported",
                        "requested_property": requested, "evidence": fact_evidence}
    # A grid's property and value can occupy distinct cells. Only use headings on the
    # verified path supplied by the table resolver, never an arbitrary nearby passage.
    headings = {label.casefold() for q in quotes for label in header_labels(q)} if item.get("source_kind") == "table" else set()
    def reported(term):
        name = term.casefold()
        pattern = re.escape(name)
        if term.isascii():
            pattern = r"(?<!\w)" + pattern + r"(?!\w)"
        return name in headings or any(re.search(pattern, clause) for clause in local)

    def paired_with_value(term):
        # An assertion can report two properties with distinct values in one clause.
        prefix = r"(?<!\w)" if term.isascii() else ""
        connector = r"\s*(?:(?:was|is|of|为|约为|为约|约|最高达|最高可达|均为|[=:：])\s*)?"
        paired = re.compile(prefix + re.escape(term) + connector + value_pattern.pattern, re.I)
        return term.casefold() in headings or any(paired.search(c) for c in local)

    exclusions = list(_excluded_properties(definition))
    for term in exclusions:
        if paired_with_value(term):
            return {**fit, "status": "contradicted", "reason": "explicit_property_exclusion",
                    "reported_property": term, "requested_property": requested, "evidence": fact_evidence}

    if exclusions and item.get("name_handling") == "as_reported" and item.get("source_kind") != "table":
        # If the task distinguishes e.g. "usable length" from "total length", a sentence
        # reporting just "length" supplies the measurement but leaves that qualifier open.
        words = re.findall(r"[A-Za-z]+|[\u3400-\u9fff]", requested.casefold())
        short_names = set()
        for i in range(1, len(words)):
            suffix = (" " if requested.isascii() else "").join(words[i:])
            boundary = r"(?<![A-Za-z])" if requested.isascii() else ""
            if len(suffix) >= 2 and any(re.search(boundary + re.escape(suffix) + "$", excluded, re.I)
                                        for excluded in exclusions):
                short_names.add(suffix)
        for quote in quotes:
            # A comma can separate a property label from its verb and value.
            for clause in re.split(r"[。！？!?；;\n]|(?<!\d)\.(?=\s)", quote):
                if not value_pattern.search(clause):
                    continue
                for base_name in sorted(short_names, key=len, reverse=True):
                    connector = r"[\s,，]*(?:(?:was|is|of|为|约为|约|[=：:])\s*)?"
                    match = re.search(boundary + re.escape(base_name) + connector + value_pattern.pattern, clause, re.I)
                    if match and not clause[:match.start() + len(base_name)].casefold().endswith(requested.casefold()):
                        return {**fit, "status": "unknown", "reason": "field_qualifier_unverified",
                                "reported_property": base_name, "requested_property": requested}

    prop = str(item.get("property_name") or "").strip()
    if not prop and item.get("name_handling") == "as_reported":
        # The simple extraction may quote the reported property in its condition
        # (e.g. "mean length"). It still has to occur in the measured clause below.
        prop = str(item.get("conditions") or "").strip()
    base = re.sub(r"^(?:(?:mean|average|minimum|maximum)\s+|平均|最小|最大)", "", prop, flags=re.I)
    if len(base) < 2 or not reported(base) or paired_with_value(requested):
        return fit
    suffix = requested.casefold().removesuffix(base.casefold())
    if (suffix == requested.casefold() or not suffix
            or (base.isascii() and not suffix.endswith((" ", "-")))):
        return fit
    return {**fit, "status": "unknown", "reason": "field_qualifier_unverified",
            "reported_property": prop, "requested_property": requested}


def _table_label(source, header, prop, table_fallbacks):
    """A literal heading or its explicit property/symbol definition before this local table."""
    if not prop:
        return None
    if any(label.casefold() == prop.casefold() for label in header_labels(header["quote"])):
        return header
    symbol = re.fullmatch(r"\s*([A-Za-zα-ωΑ-Ω]{1,3})\s*(?:[/／].+)?", header["quote"])
    if not symbol:
        return None
    # Stop at a previous table or section. A symbol can have other meanings elsewhere.
    start = header["start"]
    lower = max([0, start - 3500, *(t["end"] for t in table_fallbacks if t["end"] <= start)])
    preceding = source[lower:start]
    boundary = max((m.end() for m in re.finditer(r"</table>|^#{1,6}[ \t].*$", preceding, re.I | re.M)), default=0)
    before = preceding[boundary:].split("<table", 1)[0]
    prefix = r"(?<![A-Za-z])" if prop.isascii() else ""
    definition = prefix + re.escape(prop) + r"\s*[（(]?\s*" + re.escape(symbol[1]) + r"(?![A-Za-z0-9])"
    matches = list(re.finditer(definition, before))
    if len(matches) != 1:
        return None
    match = matches[0]
    # A negated symbol definition cannot select a winning field.
    clause = re.split(r"[，,。;；.!?\n]", before[:match.start()])[-1]
    if re.search(r"\b(?:not|except|unlike)\b|并非|不是|不代表", clause, re.I):
        return None
    left = lower + boundary + match.start()
    return {"start": left, "end": left + len(match[0]), "quote": match[0]}


def _measured_target(text):
    if not text or re.search(r"无需|不必|无论|不限|不限于|\b(?:not|without|regardless|independent)\b", text, re.I):
        return False
    return bool(re.search(r"(?:该|此|本|相应|对应)(?:项|次)?(?:性能|指标|结果|读数|测量|测试|观测|测定)"
                          r"(?:直接)?(?:针对|所测|的对象)|\b(?:(?:target|subject|object|label|analyte) of|"
                          r"(?:targeted|measured) by) (?:this|each|the corresponding) (?:measurement|reading|result)\b",
                          text, re.I))


def _label_anchor(table):
    owner = (table.get("owner") or {}).get("ref")
    if owner and table.get("record_group"):
        return table.get("table_start"), table["record_group"], owner
    return None


def check_dependent_table_labels(observations, fields, types, identities):
    """A label explicitly requested *for a reading* needs evidence of that reading."""
    quantities = {field for field, spec in types.items() if spec.get("kind") == "numeric"}
    if not quantities:
        return
    dependent = {
        field for field, definition in fields.items()
        if field not in identities and types.get(field, {}).get("kind") == "text"
        and _measured_target(definition)
    }
    if not dependent:
        return
    records, cited = defaultdict(set), defaultdict(set)
    for obs in observations:
        table = obs.get("table_context") or {}
        if (obs["field"] not in quantities or not table.get("value") or table.get("gap") or table.get("qualifier_gap")
                or obs.get("filing_suppressed") or obs.get("citation_status") == "unverified"
                or obs.get("field_excluded") or obs.get("fit_blockers") or obs.get("blockers")
                or obs.get("target_match") == "unsupported" or obs["fit"]["status"] != "supported"
                or obs.get("field_type_status") != "compatible"):
            continue
        labels = {obs["field"].rsplit(".", 1)[-1].replace("_", " ").casefold(),
                  (obs.get("source_property") or "").casefold()}
        if anchor := _label_anchor(table):
            records[anchor].update(labels)
        for ref in [*table.get("headers", []), *table.get("context", []), table.get("owner")]:
            if ref and ref.get("ref"):
                cited[table.get("table_start"), ref["ref"]].update(labels)
    for obs in observations:
        table = obs.get("table_context") or {}
        cell = table.get("value") or {}
        if (obs["field"] not in dependent or not cell or obs.get("target_match") == "supported"
                or obs.get("field_excluded") or obs["fit"]["status"] == "contradicted"
                or any(_measured_target(h.get("quote")) for h in table.get("headers", []))):
            continue
        matches = cited.get((table.get("table_start"), cell.get("ref")), set()) | records.get(_label_anchor(table), set())
        required = re.search(r"\b(?:measurement|reading|result) of ([^.,;]+)", fields[obs["field"]], re.I)
        if matches and (not required or required[1].strip().casefold() in matches):
            continue
        reason = "measurement_for_label_unresolved"
        obs["fit"] = {**obs["fit"], "status": "unknown", "reason": reason, "prior_decision": obs["fit"]}
        obs["fit_blockers"].append(reason)
        obs["eligible"] = False


def check_competing_cell_fields(source, observations, fields, identities, table_fallbacks=()):
    """One located value occurrence with competing field meanings needs a source discriminator."""
    groups = defaultdict(list)
    for obs in observations:
        cell = (obs.get("table_context") or {}).get("value")
        if not cell or obs["field"] in identities or obs["fit"]["status"] != "supported":
            continue
        value = locate_value(source, obs["value"], cell["start"], cell["end"])
        if value:
            groups[(cell["ref"], value["start"], value["end"])].append(obs)
    for members in groups.values():
        names = {o["field"] for o in members}
        if len({fields[n] for n in names}) < 2:
            continue
        proof = {}
        for obs in members:
            field = obs["field"]
            prop = _requested_property(fields[field])
            for header in obs["table_context"].get("headers", []):
                matched = _table_label(source, header, prop, table_fallbacks)
                if matched:
                    proof[field] = [header] if matched == header else [header, matched]
        for obs in members:
            obs["competing_fields"] = sorted(names)
            if len(proof) == 1 and obs["field"] in proof:
                obs["field_discriminator"] = proof[obs["field"]]
                continue
            prior = obs["fit"]
            obs["fit"] = {**prior, "status": "unknown", "reason": "competing_fields_for_source_cell",
                          "prior_decision": prior}
            obs["fit_blockers"].append("competing_fields_for_source_cell")
            obs["eligible"] = False
