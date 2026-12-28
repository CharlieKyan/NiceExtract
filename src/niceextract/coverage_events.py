"""Reconcile retained settings and pinned points with attendance in the same activity."""
from collections import Counter, defaultdict
from typing import Literal

from pydantic import Field

from .coverage_claims import panels, table_safe
from .coverage_members import (
    Name, Review, _CHECK, _RULES, _answers, _context_for, _distinction, _name_spans, _point_spans,
)
from .coverage_review import Slice, _context, _decide, _prepare, _sources, _supported_rows
from .errors import InvalidResponseError
from .models import ContractModel
from .normalization import latex_spans
from .observation_changes import _unique
from .observation_recovery import _layout
from .observation_sources import excerpts, field_codes, field_guide
from .recovery_locations import _Point, _positions


class Roster(ContractModel):
    occasion: str = Field(min_length=1)
    settings: list[str]
    names: list[str]
    extra: list[Name] = Field(default_factory=list)


class Activities(ContractModel):
    events: list[Roster]
    other: list[str]


class Confirmation(Review):
    covered_by: str | None = None
    participation: list[str] = Field(default_factory=list)


class Confirmations(ContractModel):
    answers: list[Confirmation]


class Assignment(Confirmation):
    relation: Literal["shared", "result", "comparison", "context", "unknown"] = "unknown"


class Assignments(ContractModel):
    answers: list[Assignment]


_PRINCIPLES = """
字段类型按 field_types 的 source=user 优先执行，source=model 仅供参考。先读字段要求再对照本次用途。
核对本研究中哪些对象实际参加了哪一种活动。制备、初筛、正式活动、部分对象的补测可能在同一段，
对象不同或相同都不能混淆。若方法明确给出本次共同方案，结果、正文比较或图注文字明确指明哪些对象
实际参加了这一方案，可以跨段联合证明。分立测点必须明确列举并核对每个点的范围，不能从连续区间拆点。
如方法列出离散设置，结果明确某对象参加了这个完整系列，可共同证明它在系列中各点的参加；
仅名单、个别一点或另一次活动不够。有额外测点时核查它适用哪些对象，不可自动扩展或覆盖常规设置。
"""

_PLAN = _RULES + _PRINCIPLES + """
根据当前论文和任务划分活动，优先核实已有信息中的共用条件、活动类型、方法、输入、操作设置和测点。
settings 每项为[字段,原值,单位,说明,原文编号,已有对象,待查对象,原场次,相关原文编号]。
每项都要回答，逐项判断实际用途。原场次是线索，查证后再决定能否合并。
同一场次的设置合并成一组。没有对应设置时不能生成活动。没有其他对象参加线索的单人设置放 other。
只检查活动和实际采用的设置。结果、比较结论、比值中的某一方、否定叙述、作者引用他人结果均放 other。
用户要按对象填、可能适用于多个对象的设置，以及尚未确定参加关系的独立测点，按活动放到 events。
已填过部分对象也要查余下对象。其它项(如结果、总体统计、专属个体且已填)编号放 other，不可重复。
同一活动内的设置放在一起，明确多次使用的设置可以进入多个活动。每次活动列齐有参加线索的具体对象，
特别查全同一系列的对象、结果段列出的成员、图例、脚注及例外。名称和旧结果只作线索，禁止拿全篇名单套用。
names 从原文选项 names_seen 中选择完整名称编号，优先使用作者的完整名称而非简称，每个对象一次。
缺少合适选项才在 extra 按原文逐字提供名称。作者有明确命名规则时方可分段组成一个名称，保留完整符号。
{"events":[{"occasion":"简短场次和用途","settings":["p1","p3"],"names":["n1","n2"],
"extra":[{"parts":[{"ref":"s5","text":"A-"},{"ref":"s5","text":"2"}]}]}],"other":["p2"]}"""

_VERIFY = _CHECK + _PRINCIPLES + """
existing 和 peers 均按行编号给出。已报该组、同一对象在别的活动已报、同一活动其他点已报，
都不意味着这个成员在这个点已报。duplicate 必须另给 covered_by，填实际已覆盖的 existing 行编号，
明确同一对象、同次活动、相同用途与测点；不能确定给 uncertain。新提议彼此相同时只通过一条。
即使对象相同，也不能把别的设置、单个测点当成这个测点已报。yes 必须给出完整 participation。
同一活动中原文分别列出的独立点逐个核实；同一出处明确列举多个独立点不是重复。相邻公式边界、
单位、原始符号和例外有歧义时不得接受。"""


_BATCH = """
本次包含多个独立问题。每个 m 编号仅代表该对象在该题 occasion 的参与，禁止跨题套用。
settings 的出处之后依次列已有对象、待查对象和原场次，仅作线索。先检查事实能否按成员共享。
仅有共同背景、同属一方案、参加比较均不足以共享结果。对设置或明确列举的系列测点，
若原文明确证明一组对象参加该系列且无例外，逐项列入 applies。不得遗漏 assigned 中任何编号。"""

_ASSIGN = """
对每题先判断原文中这项信息与拟填对象的 relation，再给 decision。
shared 为该活动共同采用的具体设置、方法、输入或明确参加的离散测点。result 为个体结果或属性。
comparison 为比较中的一方或结论。context 为归档关系、上下文或只知道对象出现。否则 unknown。
只有 shared 可用 yes，并必须显式返回 "relation":"shared"。source 给出原主体及原场次线索。
逐项比对新旧对象和原文。原主体携带的位置、范围、阶段等必要限定在新行中丢失不得通过。
不同段引文须共同证明同一活动，参加其中一个测点不能推出参加另一组测点。
若 same_field 非空，须核实是否另有独立设置或测点。只引用本题 sources 内的原文编号。
逐题检查 required 及 attendance，前者包含名称位置和单位等，后者可能包含多处参与依据。
认可时必须将 required 全部列入 evidence，attendance 全部列入 participation 和 evidence。
逐项查清所指范围。若两次活动仅使用相同装置、名称或同一段合并讨论，仍须证实参加各场的具体对象。
不同点的共同设置可以共用证据，但具体测点须有独立定位。相邻活动的名单不能移用。
只能返回 id、relation、decision、evidence、participation、reason，必要时加 distinct_ref 和 distinction。
只有 duplicate 可另给 covered_by，单个字符串而非列表。不得回传原问题。reason 简短，不超过一句。"""


def _inputs(rows, decisions, passages, text):
    """Recheck the complete located sequence, including touching formulas, before reusing a point."""
    parents = list(rows)
    sequences = defaultdict(list)
    for item in decisions:
        row = item.get("candidate")
        if not row:
            continue
        if item.get("recovery") == "rescue" and item["status"] == "shared_parent":
            parents.append(row)
        if item.get("recovery") == "context" and item.get("series") and item.get("excerpt"):
            sequences[item["parent"], item["series"], row["origin"]].append(item)
    for (_, series, key), items in sequences.items():
        if key not in passages or len(items) < 2:
            continue
        points = [_Point(value=i["candidate"]["value"], excerpt=i["excerpt"]) for i in items]
        spans = _positions(passages[key], points, text, {"value": series})
        if [a for a, _ in spans] == [i["candidate"]["start"] for i in items]:
            parents.extend(dict(i["candidate"], pinned_point=True) for i in items if i["status"] == "unresolved")
    return parents


def _settings(parents, locations, passages, text, task, checks, *, compact=False):
    """A shared value span is one question, irrespective of earlier subject or scope guesses."""
    settings = {}
    for row in parents:
        if row["field"] not in task["fields"] or row["issues"] or row["subject"] == row["value"]:
            continue
        if row.get("target") or row.get("start") is None:
            continue
        refs = _unique([s for k in row["bindings"]["value"] for s in locations.get(k, [])])
        refs = [k for k in refs if passages[k]["start"] <= row["start"] < row["end"] <= passages[k]["end"]]
        units = _unique([s for k in row["bindings"].get("unit", []) for s in locations.get(k, [])])
        source = {**row, "bindings": {"value": refs, "unit": units}}
        conditions = row["bindings"].get("conditions", []) if compact else []
        if any(not locations.get(k) for k in conditions):
            checks.append(dict(id=f"events-{len(checks)+1}", parent=row["id"], action="locate",
                               recovery="events", status="unlocated_condition"))
            continue
        spans = []
        if len(refs) == 1 and text[row["start"]:row["end"]] == row["value"]:
            if row.get("pinned_point") or (row.get("literal_name") and not row["unit"]):
                spans = [(row["start"], row["end"], row["unit"])]
            else:
                spans = _point_spans(source, None, passages, text)
        if not spans:
            checks.append(dict(id=f"events-{len(checks)+1}", parent=row["id"], action="locate",
                               recovery="events", status="unlocated_value"))
            continue
        (start, end, unit), = spans
        key = (row["field"], start, end, unit, row["conditions"], row["occasion"], row.get("event_ref"),
               tuple(row["bindings"].get("headers", [])))
        if key not in settings:
            settings[key] = dict(field=row["field"], start=start, end=end, value=text[start:end], unit=unit,
                                 conditions=row["conditions"], table=row["table"], origin=refs[0],
                                 bindings=source["bindings"], refs=_unique(refs + units), parents={},
                                 prior_event=row["occasion"], prior_refs=[])
        settings[key]["prior_refs"] = _unique(settings[key]["prior_refs"] +
                                               [s for r in row["refs"] for s in locations.get(r, [])])
        if conditions:
            # A projection can have several parents with the same printed value.
            # Carry every explicitly bound qualifier into the independent check.
            bindings = settings[key]["bindings"]
            bindings["conditions"] = _unique(bindings.get("conditions", []) +
                                               [s for c in conditions for s in locations[c]])
        settings[key]["parents"][row["id"]] = row["subject"]
    return {f"p{i}": setting for i, setting in enumerate(settings.values(), 1)}


def _labels(available, leads, text):
    """Offer verbatim names, whole cell spellings and formula spellings as selectable IDs."""
    labels = {}
    for key, source in available.items():
        quote = source["quote"]
        options = [name for name in leads if name in quote]
        if "column" in source and quote.strip() in leads:
            options.append(quote.strip())
        for a, b in latex_spans(quote):
            literal = quote[a:b]
            if any(_layout(name) == _layout(literal) for name in leads):
                options.append(literal)
        for label in options:
            if label in labels:
                continue
            name = Name(parts=[Slice(ref=key, text=label)])
            if _name_spans(name, available, text):
                labels[label] = name
    return {f"n{i}": name for i, name in enumerate(labels.values(), 1)}


def _activities(data, settings, labels, available, text, ask, record):
    pending = data["settings"]
    for turn in (1, 2):
        if not pending:
            return
        key = f"events-plan-{turn}"
        reply = ask(key, {**data, "settings": pending}, Activities, _PLAN)
        other = set(reply.other)
        assigned = {p for event in reply.events for p in event.settings}
        answered = set()
        for event in reply.events:
            group = {k: settings[k] for k in event.settings if k in pending and k not in other}
            if not group:
                continue
            names = {}
            for name in [labels[k] for k in event.names if k in labels] + event.extra:
                subject = "".join(part.text for part in name.parts)
                spans = _name_spans(name, available, text)
                if subject.strip() == subject and spans:
                    names.setdefault(subject, (name, spans))
            complete = bool(names) and len(names) == len(set(event.names)) + len(event.extra)
            if not complete and turn == 1:
                continue
            for p in group:
                record(p, "grouped" if complete else "unlocated_name", request=key, occasion=event.occasion)
            answered.update(group)
            if names:
                yield event.occasion, group, names
        for p in pending:
            if p in other and p not in assigned:
                record(p, "not_shared", request=key)
                answered.add(p)
            elif turn == 2 and p not in answered:
                record(p, "ambiguous_answer" if p in other else "unanswered", request=key)
        pending = {p: v for p, v in pending.items() if p not in answered}


def _batches(events, compact):
    """Keep each activity together, amortizing common evidence over small rosters."""
    batch, count, pairs = [], 0, 0
    for event in events:
        _, group, names = event
        size = len(group) * len(names)
        if batch and (count + len(names) > 20 or pairs + size > 128):
            yield batch
            batch, count, pairs = [], 0, 0
        batch.append(event)
        count += len(names)
        pairs += size
        if not compact:
            yield batch
            batch, count, pairs = [], 0, 0
    if batch:
        yield batch


def _propose(number, batch, data, available, layouts, ask, record, compact):
    questions, members, settings = {}, {}, {}
    for occasion, group, names in batch:
        settings.update({p: data["settings"][p][:8 if compact else 5] for p in group})
        for subject, (name, spans) in names.items():
            m = f"m{len(questions) + 1}"
            members[m] = (occasion, group, name, spans)
            questions[m] = dict(subject=subject, parts=name.model_dump()["parts"], assigned=list(group))
            if compact:
                questions[m]["occasion"] = occasion
    payload = {**data, "occasion": batch[0][0], "settings": settings}
    if compact:
        del payload["occasion"]

    def request(key, body, schema, prompt):
        return ask("events-" + key, body, schema, prompt + _PRINCIPLES + (_BATCH if compact else ""))

    votes = list(_answers(number, questions, payload, request))
    counts = Counter((m, p) for _, m, p, _, _ in votes)
    for key, m, p, outcome, proof in votes:
        subject = questions[m]["subject"]
        occasion, group, name, spans = members[m]
        item = record(p, outcome, request="events-" + key, member=subject, spans=spans,
                      participation=proof, relation="shared", occasion=occasion)
        if counts[m, p] > 1:
            item["status"] = "ambiguous_answer"
        elif outcome != "applies":
            continue
        elif not proof or not set(proof) <= available.keys():
            item["status"] = "missing_participation" if not proof else "invalid_citation"
        else:
            row = {k: v for k, v in group[p].items() if k not in ("parents", "prior_event", "prior_refs")}
            identity = _unique([part.ref for part in name.parts])
            bindings = {**row["bindings"], "entity": identity, "participation": proof}
            if not table_safe(bindings, available, layouts):
                item["status"] = "table_scope"
                continue
            item["candidate"] = dict(row, subject=subject, scope="individual", basis="expansion",
                                     id=item["id"], occasion=occasion, target="", issues=[],
                                     refs=_unique(row["refs"] + bindings.get("conditions", []) + identity + proof),
                                     bindings=bindings)
            yield item


def _confirm(pending, rows, task, available, layouts, text, ask, focused=None, *, passages):
    codes = field_codes(task)

    def brief(row):
        return [codes[row["field"]], row["subject"], row["value"], row["unit"], row["conditions"], row["occasion"]]

    existing = {r["id"]: r for r in rows}
    size = 32 if focused else 16
    for start in range(0, len(pending), size):
        batch = pending[start:start + size]
        fields = {i["candidate"]["field"] for i in batch}
        data = {**field_guide(task), "evidence": excerpts(available),
                "existing": {k: brief(r) for k, r in existing.items() if r["field"] in fields},
                "peers": {i["id"]: brief(i["candidate"]) for i in pending if i["candidate"]["field"] in fields}}
        questions = {}
        for item in batch:
            row = item["candidate"]
            prior = {k: brief(r) for k, r in existing.items()
                     if r["field"] == row["field"] and _layout(r["subject"]) == _layout(row["subject"])}
            questions[item["id"]] = dict(observation=brief(row), required=row["refs"], same_field=prior,
                                         attendance=item["participation"], name_spans=item["spans"])
            if focused:
                setting = focused[item["setting"]]
                refs = set(row["refs"]) | set(setting["prior_refs"])
                questions[item["id"]].update(
                    source=[list(setting["parents"].values()), setting["prior_event"]],
                    sources=[k for k in _context(passages, refs) if k in available])
        for turn in (1, 2):
            if not questions:
                break
            key = f"events-check-{start // size + 1}-{turn}"
            prompt = _VERIFY + (_ASSIGN if focused else "")
            if focused:
                used = {k for q in questions.values() for k in q["sources"]}
                data["evidence"] = excerpts({k: v for k, v in available.items() if k in used})
            if turn == 2:
                prompt += """
只补查尚未解决的题。若同对象已有本字段，核对是否不同活动、用途或不同测点。
确有区别时按以下结构引出决定性的唯一短语，不可只写解释，不能补造引文。
{"answers":[{"id":"q1","decision":"yes","distinct_ref":"s3","distinction":"during the second visit",
"evidence":["s1","s2","s3"],"participation":["s2"],"reason":"简述依据"}]}
若此前记录已经覆盖，必须提供同一对象同一值的 covered_by 行号。不能确定用 uncertain。"""
            if focused:
                # Both the base and the retry examples must match the focused answer contract.
                prompt = prompt.replace('"decision":"yes"', '"relation":"shared","decision":"yes"')
            reply = ask(key, {**data, "questions": questions.copy()}, Assignments if focused else Confirmations, prompt)
            counts = Counter(a.id for a in reply.answers)
            for item in batch:
                if item["id"] not in questions:
                    continue
                item.update(review_request=key, status="unanswered")
                if not counts[item["id"]]:
                    continue
                answer = next(a for a in reply.answers if a.id == item["id"])
                row = item["candidate"]
                prior = questions[item["id"]]["same_field"]
                context = questions[item["id"]]["sources"] if focused else list(available)
                status = _decide(item, {"context": context}, answer, available, layouts)
                if counts[item["id"]] > 1:
                    status = "ambiguous_answer"
                elif status == "supported" and focused and answer.relation != "shared":
                    status = "unproven_scope"
                elif (focused and turn == 1 and status in ("missing_participation", "missing_evidence")
                      and answer.relation == "shared"):
                    item.update(incomplete_review=answer.model_dump(), status=status)
                    continue
                elif status == "covered":
                    other = existing.get(answer.covered_by)
                    if (not other or other["scope"] == "group"
                            or any(other[k] != row[k] for k in ("field", "subject", "value", "unit"))
                            or other["occasion"] not in ("", row["occasion"])):
                        item["status"] = "unconfirmed_coverage"
                        continue
                    item["covered_by"] = answer.covered_by
                elif status == "supported" and prior:
                    if not _distinction(row, answer, available, text):
                        item["status"] = "unproven_scope"
                        if turn == 1:
                            item["incomplete_review"] = answer.model_dump()
                        continue
                    else:
                        row["event_ref"] = answer.distinct_ref
                item["status"] = status
                del questions[item["id"]]


def _check_table_sources(pending, parents, locations, available, layouts):
    """A value cell alone does not establish its heading, owner or applicability."""
    by_id = {r["id"]: r for r in parents}
    for item in pending:
        if item["status"] != "supported" or not item["candidate"]["table"]:
            continue
        proof = set(item["review"]["evidence"])
        sources = [by_id[key] for key in item["parents"]]
        required = _unique([s for row in sources for role in ("entity", "headers", "captions", "unit")
                            for ref in row["bindings"].get(role, []) for s in locations.get(ref, [])])
        candidate = item["candidate"]
        if not required or not set(required) <= proof:
            item["status"] = "missing_evidence"
        elif not table_safe({**candidate["bindings"], "source": required}, available, layouts):
            item["status"] = "table_scope"
        else:
            candidate["bindings"]["source"] = required


def _collapse_repeats(pending):
    """Two event descriptions alone cannot establish different uses of the same setting."""
    seen = {}
    for item in pending:
        if item["status"] != "supported":
            continue
        row = item["candidate"]
        site = tuple(row[k] for k in ("field", "subject", "start", "end", "unit", "conditions"))
        proof = item["review"]
        key = (site, row.get("event_ref"), proof.get("distinction") if row.get("event_ref") else None)
        if key in seen:
            item.update(status="duplicate", repeats=seen[key])
        else:
            seen[key] = item["id"]


def revise(frozen, rows, decisions, text, passages, ask, *, compact=False):
    """Keep group facts and release only newly substantiated, independently checked assignments."""
    task = frozen["task"]
    locations = _sources(frozen["evidence"], passages)
    locations.update({k: [k] for k in passages})
    checks = []
    parents = _inputs(rows, decisions, passages, text)
    settings = _settings(parents, locations, passages, text, task, checks, compact=compact)
    if not settings:
        return rows, checks
    available, leads = _context_for(parents, locations, decisions, passages)
    if compact:
        conditions = {s for row in settings.values() for s in row["bindings"].get("conditions", [])}
        if not conditions <= available.keys():
            available = {k: p for k, p in passages.items() if k in available or k in conditions}
    if any(not (0 <= p["start"] < p["end"] <= len(text)) or text[p["start"]:p["end"]] != p["quote"]
           for p in available.values()):
        raise InvalidResponseError("Activity evidence does not match the original source.")
    labels = _labels(available, leads, text)
    codes = field_codes(task)
    current = {r["id"] for r in rows}
    data = {**field_guide(task), "evidence": excerpts(available)}
    queries = {}
    for p, row in settings.items():
        queries[p] = [codes[row["field"]], row["value"], row["unit"], row["conditions"], row["refs"],
                      [s for k, s in row["parents"].items() if k in current],
                      [s for k, s in row["parents"].items() if k not in current],
                      row["prior_event"], row["prior_refs"]]
    plan = {**data, "settings": queries,
            "names_seen": {k: [n.parts[0].text, n.parts[0].ref] for k, n in labels.items()}}

    def record(p, status, **details):
        sources = list(settings[p]["parents"])
        item = dict(id=f"events-{len(checks)+1}", parent=sources[0], parents=sources, action="add",
                    recovery="events", status=status, setting=p, **details)
        checks.append(item)
        return item

    layouts = panels(text)
    proposals = []
    events = _activities(plan, settings, labels, available, text, ask, record)
    for number, batch in enumerate(_batches(events, compact), 1):
        proposals.extend(_propose(number, batch, {**data, "settings": queries}, available, layouts, ask, record, compact))
    blocked = {d.get("fact") for d in decisions if d["status"] in
               ("outside_task", "field_conflict", "dependent_review", "reassigned")}
    withheld = [r for r in frozen["facts"] if r["id"] in blocked and r["start"] is not None]
    pending = []
    for item in _prepare(proposals, rows, withheld):
        row = item["candidate"]
        matches = [r for r in rows if all(row[k] == r[k] for k in
                   ("field", "subject", "start", "end", "conditions", "unit")) and
                   r["scope"] != "group" and r["occasion"] in ("", row["occasion"])]
        if matches:
            item.update(status="covered", covered_by=matches[0]["id"])
        else:
            pending.append(item)
    for item in proposals:
        if item["status"] == "covered" and "covered_by" not in item:
            row = item["candidate"]
            item["covered_by"] = next(r["id"] for r in rows if all(
                row.get(k) == r.get(k) for k in ("subject", "field", "value", "unit", "conditions", "occasion", "event_ref"))
                and r["start"] < row["end"] and row["start"] < r["end"] and r["scope"] in ("", "individual"))
    _confirm(pending, rows, task, available, layouts, text, ask, settings if compact else None,
             passages=passages)
    _check_table_sources(pending, parents, locations, available, layouts)
    _collapse_repeats(pending)
    return rows + _supported_rows(pending), checks
