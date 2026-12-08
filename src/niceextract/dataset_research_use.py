"""Source-scoped uses in legacy observations extracted before model outputs had their own role."""

import re

from .dataset_citation import reading_clause, reading_sentence
from .dataset_subject_identity import verified_value_occurrences


# An article about modelling may also contain independent measurements. Scope
# these explicit all-case declarations to their own numbered section.
_SECTION = re.compile(r"(?m)^#{1,6}\s+(\d+)(?:\.(\d+(?:\.\d+)*))?(?=\s)")
_ALL_SIMULATED = re.compile(
    r"(?:每(?:组|个|种)|所有|全部|各个|各组)[^。；;\n]{0,60}?(?:进行模拟|进行了模拟|模拟计算)|"
    r"\b(?:each|all|every)\s+(?:[\w-]+\s+){0,4}(?:cases?|scenarios?|runs?)\s+"
    r"(?:were|was|are|is)\s+(?:numerically\s+)?simulated\b", re.I)
_RESULT = re.compile(r"峰值|演化|变化趋势|恢复|趋近|保持稳定|时间演变|\b(?:peak|evolution|stabili[sz]ed|returned to)\b", re.I)
_SETTING = re.compile(r"设(?:置)?为|设定为|保持恒定|\b(?:set to|specified as|held constant)\b", re.I)
_MEASUREMENT = re.compile(r"实测|实验测得|现场观测|\b(?:field measurements?|experimentally measured|measured in situ)\b", re.I)


def simulation_sections(source):
    main = [s for s in _SECTION.finditer(source) if not s[2]]
    scopes = []
    for i, heading in enumerate(main):
        end = main[i + 1].start() if i + 1 < len(main) else len(source)
        next_header = re.search(r"(?m)^#", source[heading.end():end])
        intro_end = heading.end() + next_header.start() if next_header else end
        for match in _ALL_SIMULATED.finditer(source, heading.end(), intro_end):
            proof = reading_sentence(source, {"start": match.start(), "end": match.end()})
            if proof:
                scopes.append((intro_end, end, proof))
                break
    return scopes


def simulated_reading(source, obs, scopes):
    """Keep a computed response, its local reading, and the scope declaration together."""
    if obs.get("source_kind") != "prose" or obs.get("measurement_use") not in {
            "measured", "unspecified", "model_input", "model_output"}:
        return None
    hits = verified_value_occurrences(source, obs)
    if len(hits) != 1:
        return None
    start, end = hits[0]
    declaration = next((d for lo, hi, d in scopes if lo <= start < end <= hi), None)
    if not declaration:
        return None
    hit = {"start": start, "end": end}
    sentence = reading_sentence(source, hit)
    clause = reading_clause(source, sentence["start"], sentence["end"], hit) if sentence else None
    if not clause or _MEASUREMENT.search(sentence["quote"]) or _SETTING.search(clause["quote"]):
        return None
    prop = obs.get("source_property") or obs.get("property_name") or ""
    if not (_RESULT.search(prop) or _RESULT.search(clause["quote"])):
        # A baseline cited alongside a peak is the simulation's reference
        # state only if the source also names it as a baseline at this value.
        if not (re.search(r"初始|\binitial\b", prop or clause["quote"], re.I) and _RESULT.search(sentence["quote"])):
            return None
    return [declaration, sentence]
