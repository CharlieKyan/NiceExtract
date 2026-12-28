"""Review only disputed applications with selectable, position-bound original evidence."""

from collections import defaultdict
from typing import Literal

from pydantic import Field

from .coverage_claims import table_safe
from .coverage_review import _key, _prepare, _questions, _select
from .coverage_spans import positions
from .evidence_options import quote_options
from .models import ContractModel
from .observation_grounding import (
    Assessments, Choices, Reading, Readings, _FIELD_RULES, _MAP, _SOURCE, _ask, _assessment,
    _covered, _printed_names, _witness, ground,
)
from .observation_selection import select_locations


class Resolution(ContractModel):
    id: str
    kind: Literal["each", "each_group", "alias", "omitted", "group", "proof", "unresolved"]
    pieces: list[str]
    reason: str = Field(min_length=1)


class Resolutions(ContractModel):
    answers: list[Resolution]


_RESOLVE = _SOURCE + """
Resolve only the indicated discrepancy from ORIGINAL evidence. A previous reading and
a proposed row are hypotheses, not proof. Use ONLY an allowed kind, or unresolved.
each or each_group: the printed subject names EXACTLY the listed separate participants.
The SAME observation explicitly applies to EACH. The task permits separate rows.
Use each for individual subjects, each_group if the subjects are themselves classes or
categories and the task permits reporting each class as such. Never split a
mixture, assembly, pooled statistic, comparison, respective pairing or list with exceptions.
alias: the two full expressions in ONE selected piece explicitly identify the same participant, not a subgroup,
part, abbreviated series pattern, incomplete identifier or related entity.
omitted: the independent answer omitted this actual participant. Require direct proof in
the same statement that this EXACT participant has this value at this point. Exclude
nearby names, components, instruments, ranks, indirect associations and preparation lists.
group: the printed subject itself is the entire named class. The task permits reporting
this class at group level. Do not attach a group result to a member, or invent a label.
proof: the observation and relationship are unchanged, the literal citation needs repair.
Select the fewest piece ids that JOINTLY establish the subject, event and value, covering
all marked name parts and the exact occurrence. For separate clauses require explicit
continuity of the same event. Never combine separate observations just to cover spans.
Return unresolved with [] for any uncertainty. Answer JSON, no additional keys:
{"answers":[{"id":"q1","kind":"proof","pieces":["p1"],"reason":"how these pieces prove the link"}]}"""

_CONFIRM = _MAP + """
The proposed row was revised. Independently reject unsupported revisions. Read the raw
evidence at the given positions. Selected pieces are literal citations, not proof by
themselves. Do these exact clauses prove the relationship, with the requested subject
role and purpose? Check the original independent reading for contrary evidence. Where
a name was split require that EACH participant separately receives the value, never
a joint or respectively paired result. Do not transfer a class property to an individual.
A row revised to group requires the whole named class and task permission for this level.
If the task requires individuals only, reject group rows. Check for duplication against
the same subject, not just the presence of an earlier combined label. Check any header
separator versus a unit denominator. A named class may be an exact match to a group
row. For a group row use exact if it fits the task at that level. Do not copy quotes.
For fits, evidence must include EVERY required id, even a heading that establishes
context, along with any extra ids relied on. Include every requested participation
reference and all selected piece sources in participation."""


def _shared_names(row, spans, link, passages, text):
    if link.extent != "shared" or len(set(link.subjects)) < 2 or len(set(link.subjects)) != len(link.subjects):
        return []
    # Only partition an explicitly printed list. Never infer members from a connector.
    names = [s for s in spans if s["role"] == "name"]
    if len(names) != 1:
        return []
    source = names[0]
    ref = passages[source["ref"]]
    members = []
    for name in link.subjects:
        matches = [a for a in positions(text, ref, name, "", role="name")
                   if source["start"] <= a and a + len(name) <= source["end"]]
        if len(matches) != 1:
            return []
        a = matches[0]
        if any(a < s["end"] and s["start"] < a + len(name) for s in members):
            return []
        members.append({**source, "start": a, "end": a + len(name)})
    return members


def _dispute(item, passages, text):
    status = item["status"]
    if status not in ("unproven_scope", "unconfirmed_subject", "incomplete_link", "unlocated_witness"):
        return
    row = item["candidate"]
    if row["scope"] != "individual" or not row["subject"]:
        return
    reading = Reading.model_validate(item.get("alignment", item["reading"]))
    links = reading.links
    if status != "unconfirmed_subject":
        names = _printed_names(row, item["spans"], passages)
        links = [link for link in links if names.intersection(link.subjects)]
    if len(links) != 1:
        return
    link = links[0]
    if link.extent not in ("shared", "direct") or not link.subjects:
        return
    proof = set(link.evidence)
    binding = row["bindings"]
    if (not proof <= set(item["context"]) or link.witness not in proof
            or not set(binding["entity"] + binding["value"]) <= proof):
        return
    spans = item["spans"]
    members = []
    kinds = []
    if status == "unconfirmed_subject":
        if any(s["role"] == "part" or (s["role"] == "name" and s["start"] < row["end"]
                                      and row["start"] < s["end"]) for s in spans):
            return
        members = _shared_names(row, spans, link, passages, text)
        if members:
            kinds.extend(["each", "each_group"])
        elif link.extent == "direct" and len(link.subjects) == 1:
            if any(positions(text, passages[k], link.subjects[0], "", role="name") for k in binding["entity"]):
                kinds.append("alias")
        partial = any(name in row["subject"] or row["subject"] in name for name in link.subjects)
        if not partial and binding["entity"] == binding["value"] == [link.witness]:
            kinds.append("omitted")
    elif status == "unproven_scope":
        result = item.get("review", {})
        if (result.get("decision") == "fits" and result["level"] == "group"
                and result["applicability"] in ("group_only", "exact")
                and item["relation"] == "individual" and len(link.subjects) == 1):
            kinds.append("group")
    elif (status == "unlocated_witness" or item.get("review", {}).get("decision") == "fits"):
        kinds.append("proof")
    if not kinds:
        return
    pieces = {}
    required = list(dict.fromkeys([*binding["entity"], *binding["value"], link.witness]))
    for key in required:
        ref = passages[key]
        ranges = quote_options(ref)
        witness = _witness(ref, link.quote) if key == link.witness else None
        if "proof" in kinds and witness and witness not in ranges and len(link.quote) <= 320:
            ranges.append(witness)
        for a, b in ranges:
            if (a, b) != witness and not any(
                    s["ref"] == key and a <= s["start"] < s["end"] <= b for s in spans):
                continue
            if text[a:b] != ref["quote"][a - ref["start"]:b - ref["start"]]:
                continue
            pieces[f"p{len(pieces)+1}"] = dict(ref=key, start=a, end=b, text=text[a:b])
    if not _complete_proof(required, spans, list(pieces.values())):
        return
    if "omitted" in kinds and not any(_complete_proof(required, spans, [p]) for p in pieces.values()):
        kinds.remove("omitted")
    if "alias" in kinds and not _alias_cited(list(pieces.values()), link, spans, passages, text):
        kinds.remove("alias")
    if kinds:
        yield reading, link, members, kinds, pieces, required


def _alias_cited(pieces, link, spans, passages, text):
    alias = link.subjects[0]
    for name in spans:
        if name["role"] != "name":
            continue
        key = name["ref"]
        for offset in positions(text, passages[key], alias, "", role="name"):
            if any(p["ref"] == key and p["start"] <= min(offset, name["start"])
                   and max(offset + len(alias), name["end"]) <= p["end"] for p in pieces):
                return True
    return False


def _relative(spans, passages):
    return [{**s, "start": s["start"] - passages[s["ref"]]["start"],
             "end": s["end"] - passages[s["ref"]]["start"]} for s in spans]


def _complete_proof(required, spans, selections):
    for ref in required:
        ranges = [(piece["start"], piece["end"]) for piece in selections if piece["ref"] == ref]
        if not ranges or not _covered(spans, ref, ranges):
            return False
    return True


def _revisions(items, passages, text, task, ask):
    pending = []
    questions = []
    for item in items:
        for reading, link, members, kinds, pieces, required in _dispute(item, passages, text):
            row = item["candidate"]
            context = list(dict.fromkeys([*row["refs"], *link.evidence]))
            options = dict(zip(pieces, _relative(pieces.values(), passages), strict=True))
            q = dict(context=context, observation={k: row[k] for k in (
                "field", "subject", "value", "unit", "conditions", "occasion", "scope")},
                independent=reading.model_dump(), allowed=kinds, pieces=options,
                positions=_relative(item["spans"], passages))
            questions.append(q)
            pending.append((item, link, members, required, q, pieces))
    answers = _ask("resolve", questions, passages, ask, task=task, spec=(Resolutions, _RESOLVE))
    for (item, link, members, required, q, pieces), (key, answer) in zip(pending, answers, strict=True):
        row = item["candidate"]
        attempt = dict(original=item["id"], id="revise-" + item["id"], action="add",
                       recovery="reconciliation", parent=item["parent"], relation=item["relation"],
                       resolution=answer.model_dump(), resolution_request=key, options=pieces)
        selected = [pieces[p] for p in answer.pieces if p in pieces]
        if (answer.kind not in q["allowed"] or len(selected) != len(answer.pieces)
                or len(set(answer.pieces)) != len(selected)
                or not _complete_proof(required, item["spans"], selected)
                or (answer.kind == "alias" and not _alias_cited(selected, link, item["spans"], passages, text))
                or (answer.kind == "omitted" and len(selected) != 1)):
            yield {**attempt, "status": "unresolved_relation"}, None
            continue
        for i, name in enumerate(members or [None], 1):
            revised = {**attempt, "member": item["member"], "proposed": item["proposed"],
                       "spans": item["spans"], "selected": selected, "independent": q["independent"]}
            candidate = dict(row)
            if answer.kind in ("group", "each_group"):
                candidate["scope"] = "group"
                revised["relation"] = "group"
            if name:
                revised.update(id=f"{attempt['id']}-{i}", relation="shared")
                candidate["subject"] = text[name["start"]:name["end"]]
                revised["spans"] = [s for s in item["spans"] if s["role"] != "name"] + [name]
                revised["member"] = dict(parts=[dict(text=candidate["subject"], ref=name["ref"])],
                                         proof=item["member"]["proof"])
            revised["candidate"] = {**candidate, "id": revised["id"]}
            yield revised, link


def _confirm(task, pending, links, rows, parents, passages, layouts, ask, *, stage="confirm"):
    checks = []
    for item, question in zip(pending, _questions(pending, rows, parents, passages), strict=True):
        link = links[item["id"]]
        row = item["candidate"]
        required = list(dict.fromkeys([*row["refs"], *link.evidence]))
        if not table_safe({**row["bindings"], "reading": required}, passages, layouts):
            item["status"] = "table_scope"
            continue
        check = {**question, "context": list(dict.fromkeys(question["context"] + required)),
                 "required": required, "positions": _relative(item["spans"], passages),
                 "independent": item["independent"], "revision": item.get("revision", item["resolution"]["kind"]),
                 "selected": _relative(item["selected"], passages)}
        checks.append((item, check, link))
    answers = _ask(stage, [q for _, q, _ in checks], passages, ask, task=task, spec=(Assessments, _CONFIRM))
    for (item, check, link), (key, answer) in zip(checks, answers, strict=True):
        item.update(review_request=key, review=answer.model_dump(), context=check["context"])
        row = item["candidate"]
        status = _assessment(row, answer, check, link, passages, layouts, item["spans"])
        if status == "supported":
            if not {p["ref"] for p in item["selected"]} <= set(answer.participation):
                status = "missing_participation"
            else:
                item["candidate"] = {**row, "bindings": {**row["bindings"], "participation": answer.participation}}
        item["status"] = status


def _classes(items, links):
    """A separately named participant can itself be a class. Recheck once at that level."""
    for item in items:
        review = item.get("review", {})
        if (item["status"] != "unproven_scope" or item["resolution"]["kind"] != "each"
                or review.get("decision") != "fits" or review["level"] != "group"
                or review["applicability"] not in ("exact", "group_only")):
            continue
        key = "class-" + item["id"]
        trial = {k: v for k, v in item.items() if k not in ("review", "review_request", "status", "context")}
        trial.update(id=key, original=item["id"], revision="each_group",
                     candidate={**item["candidate"], "id": key, "scope": "group"})
        links[key] = links[item["id"]]
        yield trial


def _same_observation(row, old):
    """An identical source occurrence cannot be added again just by rephrasing its context."""
    return (all(row.get(k) == old.get(k) for k in (
                "subject", "field", "start", "end", "value", "occasion", "event_ref"))
            and old["scope"] in ("", row["scope"])
            and (row["unit"] == old["unit"] or (not row["unit"] and row["value"].startswith("$")
                                               and old["unit"].strip("$") in row["value"])))


def _table_repeat(cell, other, passages):
    """The same table reading is already part of a separately verified prose observation."""
    if (not cell["table"] or other["table"] or cell["occasion"] or other["occasion"]
            or any(cell[k] != other[k] for k in ("field", "subject", "scope", "value", "unit"))):
        return False
    binding = cell["bindings"]
    refs = binding["entity"] + binding["value"] + binding["unit"]
    if not binding["entity"] or not all("column" in passages[k] for k in refs):
        return False
    value = passages[binding["value"][0]]
    return (value["quote"].strip() == cell["value"]
            and set(refs) <= set(other["bindings"]["participation"]))


def _merge_cells(rows, items, passages):
    result = []
    by_id = {item["id"]: item for item in items}
    for row in rows:
        matches = [other for other in rows if _table_repeat(row, other, passages)] if row["table"] else []
        if len(matches) == 1:
            by_id[row["id"]].update(status="corroboration", corroborates=matches[0]["id"])
        else:
            result.append(row)
    return result


def _accepted(items):
    supported = defaultdict(list)
    for item in items:
        if item["status"] == "supported":
            supported[_key(item["candidate"])].append(item)
    return _select(supported)


def revisit(task, items, inputs, fields, parents, rows, withheld, passages, layouts, text, anchors, ask):
    """Append a separate audit trail. Existing rows, attempts and source text are immutable."""
    def scoped(key, data, schema, prompt):
        if schema is Choices:
            prompt = _FIELD_RULES + """
Consider ALL available fields. Return {"answers":[{"id":"q1","fields":["<applicable field code>"],
"reason":"positive definition match or why no field fits"}]}. Replace the placeholder with
actual matching field codes, or give an empty list if none apply."""
        elif schema is Readings:
            prompt += """
If several explicitly named categories share a setting, list each category as a separate
subject of ONE shared link. Do not split an actual collective or aggregate."""
        return ask("reconcile-" + key, data, schema, prompt)

    located = list(select_locations(items, inputs, fields, parents, passages, layouts, text, anchors, scoped))
    pending = list(_prepare(located, rows, withheld))
    ground(task, pending, list(_questions(pending, rows, parents, passages)), passages, layouts, scoped)
    for item in pending:
        if item["status"] == "supported":
            previous = next((r for r in rows if _same_observation(item["candidate"], r)), None)
            if previous:
                item.update(status="covered", corroborates=previous["id"])
    additions = _accepted(pending)
    revisions = []
    links = {}
    for revision, link in _revisions(items + located, passages, text, task, scoped):
        revisions.append(revision)
        links[revision["id"]] = link
    pending = list(_prepare(revisions, rows + additions, withheld))
    _confirm(task, pending, links, rows + additions, parents, passages, layouts, scoped)
    additions.extend(_accepted(pending))
    classes = list(_classes(pending, links))
    pending = list(_prepare(classes, rows + additions, withheld))
    _confirm(task, pending, links, rows + additions, parents, passages, layouts, scoped, stage="classes")
    attempts = located + revisions + classes
    return _merge_cells(additions + _accepted(pending), attempts, passages), attempts
