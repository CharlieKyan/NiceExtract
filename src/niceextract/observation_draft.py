"""Turn a validated reading into draft observations shared by the bridge and comparisons."""
from collections import defaultdict
from dataclasses import dataclass
import re

from .coverage_review import supplement
from .diagnostics import RunTrace
from .errors import ConfigurationError
from .first_read import _task
from .frozen_reading import freeze_reading
from .json_validation import digest
from .models import GenerationOptions
from .observation_recovery import recover
from .observation_review import make_review_requester, review_observations
from .observation_sources import source_index


@dataclass
class Draft:
    rows: list[dict]
    evidence: dict
    jobs: list[dict]
    withheld: list[str]


REFINEMENTS = ("positions", "links", "free_members", "members", "conditions",
               "types", "rescue", "events", "roles", "interpret", "resolve", "focus_events", "align",
               "batch_coverage", "purpose")


def _typed_questions(ask):
    def request(key, data, schema, instruction):
        if "field_types" in data:
            instruction += (
                "\n按 field_types 中 source=user 给出的类型、允许的数值形式和角色核对各字段。"
                "source=model 仅供参考。未指定的部分按用户定义和本次观测判断，不能按字段名猜测。"
                "区分原报量、变化量、比例、比较结论、对象标签和适用设置；允许没有合适的字段。"
            )
        return ask(key, data, schema, instruction)
    return request


def validate_refinements(refinements, recovery="reconciled"):
    if (not isinstance(refinements, (list, tuple)) or any(x not in REFINEMENTS for x in refinements)
            or len(set(refinements)) != len(refinements)
            or {"positions", "links"}.issubset(refinements)
            or {"free_members", "members"}.issubset(refinements)
            or ("resolve" in refinements and "roles" not in refinements)
            or len({"roles", "interpret", "align", "purpose"}.intersection(refinements)) > 1
            or {"events", "focus_events"}.issubset(refinements)
            or ("types" in refinements and not set(refinements).intersection(
                {"conditions", "positions", "links", "members", "free_members"}))
            or (refinements and recovery != "reconciled")):
        raise ConfigurationError("Use reconciled recovery and one refinement per comparison axis.")


def refine_rows(options, task, frozen, rows, decisions, text, passages, ask):
    """Use the hash-checked task, leaving the comparison control and its wire format intact."""
    plans = _task(task).field_types
    typed = frozen
    if plans:
        rules = {name: rule.model_dump(mode="json") for name, rule in plans.items()}
        typed = {**frozen, "task": {**frozen["task"], "field_types": rules}}
    original_ask = ask
    if "types" in options:
        frozen = typed
        ask = _typed_questions(ask)
    if "conditions" in options:
        from .coverage_conditions import revise as correct
        rows, changes = correct(frozen, rows, decisions, text, passages, ask)
        decisions.extend(changes)
    if "links" in options or "positions" in options:
        from .coverage_links import revise as link
        rows, changes = link(frozen, rows, decisions, text, passages, ask, proactive="links" in options)
        decisions.extend(changes)
    if "members" in options or "free_members" in options:
        from .coverage_members import revise as distribute
        rows, changes = distribute(frozen, rows, decisions, text, passages, ask, enumerated="members" in options)
        decisions.extend(changes)
    ask = original_ask
    if "rescue" in options:
        from .coverage_rescue import revise as rescue
        rows, changes = rescue(typed, rows, decisions, text, passages, ask)
        decisions.extend(changes)
    if "events" in options or "focus_events" in options:
        from .coverage_events import revise as assign
        kwargs = {"compact": True} if "focus_events" in options else {}
        rows, changes = assign(typed, rows, decisions, text, passages, ask, **kwargs)
        decisions.extend(changes)
    if set(options).intersection({"roles", "interpret", "align", "purpose"}):
        from .coverage_roles import revise as audit
        rows, changes = audit(typed, rows, decisions, text, passages, ask,
                              blind="interpret" in options, resolve="resolve" in options,
                              align="align" in options, purpose="purpose" in options)
        decisions.extend(changes)
    return rows


def build_draft(text, task, prior, *, backend, refinements=()) -> Draft:
    """Use coverage by default or the same reconciled refinements as the comparison. Nothing here approves a candidate."""
    frozen, passages = prepare_evidence(text, task, prior, restore=True, reread=True)
    local_rows = independent_rows(frozen, local_panels=True)
    structured = structure_rows(local_rows, frozen["evidence"])
    trace = RunTrace(None)
    generation = GenerationOptions(max_output_tokens=32768, temperature=0)
    jobs, decisions, rows = review_rows(
        text, frozen, structured, passages, backend=backend, trace=trace, generation=generation,
        context_tokens=128000, recovery="reconciled" if refinements else "coverage",
        compact="batch_coverage" in refinements,
    )
    if refinements:
        ask = make_review_requester(generation, backend, trace, 128000, jobs, retry_format=True)
        rows = refine_rows(refinements, task, frozen, rows, decisions, text, passages, ask)
    return Draft(rows, frozen["evidence"], jobs, withheld_ids(frozen, rows))


def prepare_evidence(text, task, prior, *, restore, reread):
    frozen = freeze_reading(text, task, prior, restore=restore)
    passages = {}
    if reread:
        passages = source_index(text)
        frozen["evidence"].update(passages)
        frozen.pop("sha256")
        frozen["reread"] = True
        frozen["sha256"] = digest(frozen)
    return frozen, passages


def independent_rows(frozen, *, local_panels):
    return list(_independent(frozen["facts"], frozen["evidence"], local_panels=local_panels))


def structure_rows(local_rows, evidence):
    structured = list(_structure(local_rows, evidence))
    structured.extend(_condition_cells(local_rows, evidence))
    return structured


def review_rows(text, frozen, structured, passages, *, backend, trace, generation, context_tokens, recovery,
                compact=False):
    """Only an executed review can proceed to location recovery and a coverage check."""
    jobs, decisions, reviewed = review_observations(
        frozen, structured, generation, backend, trace, context_tokens, passages, text)
    if backend is None or not recovery:
        return jobs, decisions, reviewed

    ask = make_review_requester(generation, backend, trace, context_tokens, jobs)
    recovered, attempts = recover(frozen, structured, reviewed, decisions, text, passages, ask, recovery)
    decisions.extend(attempts)
    if recovery in ("reuse", "context"):
        return jobs, decisions, recovered

    additions, checks = supplement(frozen, structured, recovered, decisions, text, passages, ask,
                                     grounded=recovery != "coverage", reconcile=recovery == "reconciled",
                                     compact=compact)
    decisions.extend(checks)
    return jobs, decisions, recovered + additions


def withheld_ids(frozen, rows):
    included = {row["id"] for row in rows}
    return [row["id"] for row in frozen["facts"] if row["id"] not in included]


def _unit_label(label, unit):
    suffix = re.escape(unit)
    return label == unit or bool(re.search(
        rf"(?:[/／]\s*{suffix}|[(（]\s*{suffix}\s*[)）]|\[\s*{suffix}\s*\])$", label))


def _recover_unit(fact, evidence):
    """A stray numeric reference can be replaced only by one intact local unit suffix."""
    bindings = fact["bindings"]
    unit = fact["unit"]
    if (not unit or fact.get("issue_fields") != ["unit"] or len(bindings.get("unit", [])) != 1
            or len(bindings.get("value", [])) != 1):
        return None
    wrong = evidence[bindings["unit"][0]]
    value = evidence[bindings["value"][0]]
    if (not wrong.get("whole_cell") or not re.fullmatch(r"[+−-]?\d+(?:\.\d+)?", wrong["quote"])
            or not value.get("whole_cell") or wrong["panel"] != value["panel"]):
        return None
    valid = []
    for k in bindings.get("headers", []):
        h = evidence[k]
        label = h["quote"].strip()
        if _unit_label(label, unit):
            valid.append(k)
        elif re.search(r"[%‰°×†‡*]|[/／(\[]\s*\w+", label):
            return None
    if len(valid) == 1:
        return {**fact, "issues": [], "correction": "local_header_unit",
                "bindings": {**bindings, "unit": valid}}


def _independent(facts, evidence, *, local_panels):
    for fact in facts:
        issues = set(fact["issues"])
        if not local_panels:
            issues.discard("citation_outside_local_panel")
        if local_panels and issues == {"relation_geometry_mismatch"}:
            fact = _recover_unit(fact, evidence) or fact
            issues = set(fact["issues"])
        if issues or not fact["value"] or not fact["bindings"].get("value"):
            continue
        local = fact["bindings"]
        if not local_panels:
            local = {k: v for k, v in local.items() if k not in ("headers", "captions")}
        refs = list(dict.fromkeys(ref for group in local.values() for ref in group))
        # Keep local captions as printed context, not as new observations.
        caption = " / ".join(evidence[k]["quote"] for k in local.get("captions", []))
        yield dict(fact, bindings=local, refs=refs, basis="direct", occasion=caption, target="")


def _structure(rows, evidence):
    """A label cell already cited for one value may physically span another row.

    Use only frozen cells in the same table/column of values. No propagation
    by name, proximity, matching digits, or a guessed reading direction.
    """
    labels = defaultdict(list)
    for row in rows:
        entity = row["bindings"].get("entity", [])
        values = row["bindings"]["value"]
        if not row["table"] or not row["subject"] or len(entity) != 1 or len(values) != 1:
            continue
        owner, value = evidence[entity[0]], evidence[values[0]]
        if (not owner.get("whole_cell") or not value.get("whole_cell") or owner["panel"] != value["panel"]
                or owner["quote"].strip() != row["subject"] or owner["ref"] == value["ref"]):
            continue
        for axis, width, across in (("row", "rowspan", "column"), ("column", "colspan", "row")):
            if (owner[width] > 1 and owner[axis] <= value[axis] < owner[axis] + owner[width]
                    and value[across] != owner[across]):
                key = (row["table"], tuple(value["panel"]), row["field"], axis, value[across])
                labels[key].append((owner[axis], owner[axis] + owner[width], entity[0]))
    for row in rows:
        options = set()
        if (row["table"] and not row["subject"] and row["scope"] == "individual"
                and len(row["bindings"]["value"]) == 1 and not row["bindings"].get("entity")):
            value = evidence[row["bindings"]["value"][0]]
            if value.get("whole_cell") and value["rowspan"] == value["colspan"] == 1:
                for axis, across in (("row", "column"), ("column", "row")):
                    key = (row["table"], tuple(value["panel"]), row["field"], axis, value[across])
                    options.update(ref for left, right, ref in labels[key] if left <= value[axis] < right)
        if len(options) == 1:
            ref, = options
            yield {**row, "basis": "structure", "subject": evidence[ref]["quote"].strip(),
                   "bindings": {**row["bindings"], "entity": [ref]}, "refs": list(dict.fromkeys(row["refs"] + [ref]))}
        else:
            yield row


def _condition_cells(rows, evidence):
    """Recover a field reported only as a qualifier under the same locally proven heading.

    Use two independent cells carrying the identical field/unit assignment.
    Require a verbatim, single numeric cell, its own owner, and a frozen
    panel. Never copy a different row's conditions, footnotes or value.
    """
    observed = set()
    columns = defaultdict(list)
    for row in rows:
        values = row["bindings"]["value"]
        for k in values:
            if "ref" in evidence[k]:
                observed.add(evidence[k]["ref"])
        if len(values) != 1:
            continue
        cell = evidence[values[0]]
        if not cell.get("whole_cell") or not row["bindings"].get("headers"):
            continue
        key = (cell["table"], tuple(cell["panel"]), cell["column"])
        columns[key].append(row)

    for row in rows:
        labels = row["bindings"].get("entity", [])
        if len(labels) != 1 or not row["subject"]:
            continue
        owner = evidence[labels[0]]
        if not owner.get("whole_cell") or owner["quote"].strip() != row["subject"]:
            continue
        for key in row["bindings"].get("conditions", []):
            cell = evidence[key]
            if (not cell.get("whole_cell") or cell["ref"] in observed or cell["colspan"] != 1
                    or cell["panel"] != owner["panel"] or cell["column"] == owner["column"]
                    or cell["row"] < owner["row"] or cell["row"] + cell["rowspan"] > owner["row"] + owner["rowspan"]
                    or not re.fullmatch(r"[+−-]?\d+(?:\.\d+)?", cell["quote"])):
                continue
            peers = columns[cell["table"], tuple(cell["panel"]), cell["column"]]
            if len({p["start"] for p in peers}) < 2:
                continue
            agreements = {(p["field"], p["unit"], tuple(p["bindings"]["headers"])) for p in peers}
            if len(agreements) != 1:
                continue
            field, unit, headings = next(iter(agreements))
            unit_refs = [k for k in headings if _unit_label(evidence[k]["quote"].strip(), unit)
                         and all(any(evidence[s].get("ref") == evidence[k]["ref"]
                                     for s in p["bindings"].get("unit", [])) for p in peers)]
            if (not unit or len(unit_refs) != 1 or any(evidence[k]["row"] >= cell["row"] for k in headings)
                    or any(re.search(r"[†‡*]|<sup>", evidence[k]["quote"]) for k in headings)):
                continue
            bindings = {"entity": labels, "value": [key], "headers": list(headings), "unit": unit_refs,
                        "captions": row["bindings"].get("captions", [])}
            refs = list(dict.fromkeys(r for group in bindings.values() for r in group))
            yield {**row, "id": "cell-" + cell["ref"], "basis": "structure", "field": field, "unit": unit,
                   "value": cell["quote"], "conditions": "", "start": cell["start"], "end": cell["end"],
                   "bindings": bindings, "refs": refs, "scope": "cell", "basis_ids": [p["id"] for p in peers]}
            observed.add(cell["ref"])
