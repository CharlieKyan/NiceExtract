"""Select existing literal spans for disputed formulas and table units before grounding."""

from typing import Literal

from pydantic import Field

from .coverage_claims import assemble
from .coverage_spans import positions
from .evidence_options import value_options
from .models import ContractModel
from .observation_grounding import _ask, _SOURCE
from .observation_integrity import _locations, _member_source


class Selection(ContractModel):
    id: str
    option: str
    kind: Literal["same_expression", "header_unit", "unresolved"]
    reason: str = Field(min_length=1)


class Selections(ContractModel):
    answers: list[Selection]


class HeaderCheck(ContractModel):
    id: str
    role: Literal["separator", "division", "unclear"]
    reason: str = Field(min_length=1)


class HeaderChecks(ContractModel):
    answers: list[HeaderCheck]


_HEADER = _SOURCE + """
Classify the FIRST slash of the indicated cell from the table alone. Does it split a
property name from its COMPLETE unit including any factor or subsequent denominator?
Use separator ONLY for that case. Use division for a ratio or division within an
expression, property or compound unit. If the text before the slash already ends in a
unit, or the purpose is ambiguous, do not use separator. Use unclear if uncertain.
{"answers":[{"id":"q1","role":"division","reason":"brief evidence"}]}"""


_SELECT = _SOURCE + """
Resolve only a transcription or location problem. Choose an option id, never recopy text.
same_expression: the COMPLETE printed formula means exactly the proposed value for the
same subject, property, event, sign, precision, scale, uncertainty and units. Only harmless
typesetting may differ. Never substitute another occurrence with a different meaning.
header_unit: the ENTIRE proposed unit is explicitly separated from a property label in
the indicated cell, and applies to the indicated data cell at their intersection.
Require a property label BEFORE the separator. Reject a denominator, ratios, a partial unit,
or ambiguity between a label and a unit product. Check the actual subject and both axes.
If uncertain or multiple options fit, return unresolved with option "". Use the exact schema:
{"answers":[{"id":"q1","kind":"same_expression","option":"v1","reason":"brief evidence"}]}"""


def _symbols(value):
    # Veto only. Ignore an isolated control word's optional wrapper, never
    # exponent groups, arguments, fractions, signs or numerical grouping.
    tokens = value.replace("{", " { ").replace("}", " } ").split()
    result = []
    for token in tokens:
        if (token == "}" and len(result) >= 3 and result[-2] == "{"
                and result[-1].startswith("\\") and result[-1][1:].isalpha()
                and not result[-3].endswith(("^", "_")) and "\\" not in result[-3]):
            result.pop(-2)
        else:
            result.append(token)
    return result


def _options(item, claim, member, refs, text):
    key = claim.value.ref
    ref = refs[key]
    if item["status"] == "unlocated_value":
        target = claim.value.text
        if claim.unit or target in ref["quote"] or not target.strip():
            return
        for a, b in value_options(ref):
            raw = text[a:b]
            if not raw.startswith(("$", r"\(", r"\[")) or _symbols(raw) != _symbols(target):
                continue
            if positions(text, ref, raw, claim.value.within, role="value") == [a]:
                yield dict(kind="same_expression", ref=key, start=a, end=b, text=raw)
    elif item["status"] == "unlocated_unit" and member and len(member.parts) == 1:
        header = refs[claim.unit_ref]
        if ("column" not in ref or "column" not in header or claim.unit_ref == key
                or not claim.unit or claim.unit != claim.unit.strip()):
            return
        label, sep, unit = header["quote"].partition("/")
        # Limit the exception to an independently selectable, whole table suffix.
        # Ordinary prose and partial compound units retain their normal edge checks.
        if not sep or unit.strip() != claim.unit or member.parts[0].text not in label:
            return
        if not label.replace(member.parts[0].text, "").strip():
            return
        offsets = positions(text, header, claim.unit, "", role="context")
        if len(offsets) == 1 and offsets[0] >= header["start"] + len(label) + 1:
            yield dict(kind="header_unit", ref=claim.unit_ref, start=offsets[0],
                       end=offsets[0] + len(claim.unit), text=claim.unit)


def _assemble_option(attempt, choice, claim, member, fields, parents, refs, layouts, text, parent):
    member, claim = _member_source(member, claim, refs, text)
    if choice["kind"] == "same_expression":
        value = claim.value.model_copy(update={"text": choice["text"]})
        claim = claim.model_copy(update={"value": value})
    attempt.update(proposed=claim.model_dump(exclude={"members"}),
                   member=member.model_dump() if member else None)

    def locate(gap, parts, sources, original, anchor):
        if choice["kind"] != "header_unit":
            return _locations(gap, parts, sources, original, anchor)
        # Skip only the veto for a unit starting after the header separator.
        point = gap.model_copy(update={"unit": ""})
        issue, spans = _locations(point, parts, sources, original, anchor)
        if not issue:
            spans.insert(1, dict(role="unit", ref=choice["ref"], start=choice["start"], end=choice["end"]))
        return issue, spans

    assemble(attempt, claim, member, fields, parents, refs, layouts, text, parent, locate=locate)


def _check_headers(pending, passages, ask):
    headers = {}
    for item, question in pending:
        if item["status"] == "unlocated_unit":
            ref = item["proposed"]["unit_ref"]
            table = passages[ref]["table"]
            headers.setdefault(ref, dict(ref=ref, context=[k for k, v in passages.items()
                                                          if v.get("table") == table]))
    answers = _ask("header", list(headers.values()), passages, ask, spec=(HeaderChecks, _HEADER))
    return dict(zip(headers, answers, strict=True))


def select_locations(items, inputs, fields, parents, passages, layouts, text, anchors, ask):
    pending = []
    for item in items:
        if item["status"] not in ("unlocated_value", "unlocated_unit") or item["id"] not in inputs:
            continue
        claim, member, refs = inputs[item["id"]]
        options = {f"v{i}": option for i, option in enumerate(_options(item, claim, member, refs, text), 1)}
        if not options:
            continue
        sources = [claim.value.ref, *(o["ref"] for o in options.values()), *claim.support]
        if member:
            sources.extend([*member.proof, *(p.ref for p in member.parts)])
        if claim.event_ref:
            sources.append(claim.event_ref)
        context = list(dict.fromkeys(sources))
        question = dict(context=context, proposed=item["proposed"], member=item["member"], options=options)
        pending.append((item, question))
    headers = _check_headers(pending, passages, ask)
    pending_review = []
    for item, question in pending:
        if item["status"] == "unlocated_unit":
            key, check = headers[item["proposed"]["unit_ref"]]
            if check.role != "separator":
                yield dict(id="locate-" + item["id"], original=item["id"], recovery="reconciliation",
                           parent=item["parent"], action="add", relation=item["relation"],
                           header=check.model_dump(), header_request=key, status="unresolved_header")
                continue
        pending_review.append((item, question))
    replies = _ask("select", [q for _, q in pending_review], passages, ask, spec=(Selections, _SELECT))
    for (item, question), (key, answer) in zip(pending_review, replies, strict=True):
        attempt = dict(id="locate-" + item["id"], original=item["id"], recovery="reconciliation",
                       parent=item["parent"], action="add", relation=item["relation"],
                       selection=answer.model_dump(), selection_request=key, options=question["options"])
        if item["status"] == "unlocated_unit":
            key, check = headers[item["proposed"]["unit_ref"]]
            attempt.update(header=check.model_dump(), header_request=key)
        choice = question["options"].get(answer.option)
        if not choice or answer.kind != choice["kind"]:
            attempt["status"] = "unresolved_selection"
        else:
            claim, member, refs = inputs[item["id"]]
            _assemble_option(attempt, choice, claim, member, fields, parents, refs, layouts, text,
                             anchors.get(claim.parent))
        yield attempt
