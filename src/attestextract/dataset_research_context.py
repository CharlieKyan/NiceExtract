"""Attach explicitly selected scenarios to their own readings at original source offsets."""

import re
from bisect import bisect_right

from .dataset_citation import reading_sentence
from .dataset_subject_identity import verified_value_occurrences


_BLOCK = re.compile(r"(?m)^[^\s].*$")
_SELECT = re.compile(r"(?:选择|选取|选用)(?:了)?\s*(?:方案|工况|情景|试验组)\s*[\w.-]{1,14}?(?=进行|作为|开展|用于)|"
                     r"\b(?:selected|chose)\s+(?:case|scenario|run|trial)\s+[\w.-]+(?=\s+(?:for|to)\b)", re.I)
_SETTING = re.compile(r"^(?:由|在)(?P<zh>[^，。；;\n]{1,30}?为[^，。；;\n]{1,65}?)下(?!限|降|游|部)|"
                      r"^(?:under|at)\s+(?P<en>[^,;\n]{1,60}?\d[^,;\n]{0,25})\s*,", re.I)
_MULTIPLE = re.compile(r"分别|不同|多种|各组|以及|比较|相比|、|(?:\d)\s*(?:或|和|至|到|—|~)\s*\d|"
                       r"\b(?:different|respectively|versus|vs|or|and|to)\b", re.I)
_NEGATED_CHOICE = re.compile(r"(?:未|没有|不)(?:再|曾)?\s*$|\b(?:not|never)\s*$", re.I)
_SWITCH = re.compile(r"(?:另一(?:个|种|组|次)?(?:条件|方案|情景|工况|实验|试验)|改用|改为|切换|对照组|与方案|在方案|"
                     r"当[^，,。;；]{0,28}?为[^，,。;；]{1,26}?时)|"
                     r"\b(?:another (?:case|run|trial)|in contrast|control group|switched to|in (?:case|scenario|run)\s+[\w.-]+)\b", re.I)
_TIME = re.compile(r"第\s*\d+\s*(?:年|天|小时)(?:时|期间)?|"
                   r"\b(?:at|by|after)\s+(?:(?:year|day|hour)\s+\d+|\d+\s+(?:years?|days?|hours?))\b", re.I)
_DEGREES = re.compile(r"\$\s*([+-]?\d(?:\s*\d)*(?:\s*\.\s*\d(?:\s*\d)*)?)\s*~?\s*"
                      r"\^\s*\{\s*\\circ\s*\}\s*\\mathrm\s*\{\s*([CF])\s*\}\s*\$")


def _span(source, start, end):
    return {"start": start, "end": end, "quote": source[start:end]}


def _scenario_ranges(source):
    """A paragraph setting stops at its end. A selected analysis case can span its subsection."""
    blocks = list(_BLOCK.finditer(source))
    ranges = []
    selected = None
    in_section = False
    for block in blocks:
        start, end = block.span()
        line = block[0]
        if line.lstrip().startswith("#"):
            selected = None
            in_section = True
            continue
        if line.startswith(("<", "!", "|")):
            selected = None
            continue
        first = reading_sentence(source, {"start": start, "end": start + 1})
        if not first:
            continue
        opening = first["quote"].strip()
        choice = _SELECT.search(opening)
        setting = None if _TIME.match(opening) else _SETTING.match(opening)
        if choice or setting:
            selected = None
            if choice and not (_MULTIPLE.search(opening[:choice.end()]) or _NEGATED_CHOICE.search(opening[:choice.start()])):
                selected = first
            if setting:
                slot = "zh" if setting.group("zh") else "en"
                if _MULTIPLE.search(setting[slot]):
                    continue
                a, b = setting.span(slot)
                condition = _span(source, start + a, start + b)
                switch = _SWITCH.search(source, start + setting.end(), end)
                ranges.append((start, switch.start() if switch else end, condition))
                continue
        if selected:
            scan = max(start, selected["end"])
            switch = _SWITCH.search(source, scan, end)
            ranges.append((start, switch.start() if switch else end, selected))
            if switch or not in_section:
                selected = None
    return ranges


def _local_time(source, start, end):
    sentence = reading_sentence(source, {"start": start, "end": end})
    if not sentence:
        return None
    # The timestamp must govern this proposition. In particular, do not take a
    # year from the other side of a semicolon or an earlier sentence.
    prefix = source[sentence["start"]:start]
    left = max(prefix.rfind("；"), prefix.rfind(";")) + 1
    times = list(_TIME.finditer(prefix, left))
    if len(times) == 1:
        match = times[0]
        return _span(source, sentence["start"] + match.start(), sentence["start"] + match.end())
    return None


def add_scenario_context(data, source):
    ranges = _scenario_ranges(source)
    if not ranges:
        return
    starts = [r[0] for r in ranges]
    observations = {o["observation_id"]: o for o in data["observations"]}
    for row in data["lineage"]["rows"]:
        for oid in row["observations"]:
            obs = observations[oid]
            if obs["source_kind"] != "prose" or obs["field"] in data["identity_fields"]:
                continue
            if obs.get("research_status") == "note_only" and not any(
                    n.get("observation_id") == oid and n.get("reason") == "relative_difference"
                    for n in row.get("research_notes", ())):
                continue
            hits = verified_value_occurrences(source, obs)
            if len(hits) != 1:
                continue
            start, end = hits[0]
            index = bisect_right(starts, start) - 1
            if index < 0 or end > ranges[index][1]:
                continue
            context = ranges[index][2]
            evidence = [context]
            if timing := _local_time(source, start, end):
                evidence.append(timing)
            note = {k: obs.get(k) for k in ("observation_id", "field", "value", "unit")}
            label = "；".join(r["quote"].strip() for r in evidence)
            label = _DEGREES.sub(lambda m: "".join(m[1].split()) + " °" + m[2], label)
            note.update(reason="scenario_context", text="原文情景：" + label,
                        evidence=evidence)
            row.setdefault("research_notes", []).append(note)
