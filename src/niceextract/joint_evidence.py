"""Prove the smallest addressable claim without letting the object list create facts."""

from dataclasses import dataclass
import re

from .dataset_citation import reading_sentence
from .dataset_identity import literal_name
from .json_validation import digest
from .dataset_subject_identity import _spans
from .joint_grid import grid as _grid
from .joint_scope import assertion_boundaries, members_in, membership_status, occasion_named, tentative_claim
from .structure import build_structure
from .value_location import locate_value
from .verification_sources import touches_unread


def named(label, text):
    return bool(label and re.search(literal_name(label), text))


def denied(text, value):
    """A missing second property does not negate the first reported quantity."""
    hit = locate_value(text, value, 0, len(text))
    if not hit:
        return False
    boundary = r"\b(?:but|whereas|while|and)\b|[;；。\n]|\.(?=\s)|但是|而|但"
    before = re.split(boundary, text[:hit["start"]], flags=re.I)[-1]
    after = re.split(boundary, text[hit["end"]:], maxsplit=1, flags=re.I)[0]
    return bool(re.search(r"\b(?:not|never|neither|without|failed to)\b|未测试|未测定|未进行|并非|没有测试", before, re.I)
                or re.match(r"[^,，\d]{0,28}\b(?:was|were|is|are)\s+(?:not|never|ruled out|excluded)\b",
                            after, re.I))


_SPLIT = re.compile(r"\b(?:whereas|while|versus|but(?!\s+not))\b|[;；]|而|但", re.I)


def _trial_clip(text, ref, hit):
    sentence = reading_sentence(text, hit) if hit else None
    if not sentence:
        return None
    start, end = max(ref["start"], sentence["start"]), min(ref["end"], sentence["end"])
    for split in _SPLIT.finditer(text, start, end):
        if split.end() <= hit["start"]:
            start = split.end()
        elif split.start() >= hit["end"]:
            end = split.start()
            break
    # A second independent assertion can change both occasion and use.
    # Keep the original offsets, including when the citation covers both.
    base = start
    for boundary in assertion_boundaries(text[base:end]):
        if base + boundary.end() <= hit["start"]:
            start = base + boundary.end()
        elif base + boundary.start() >= hit["end"]:
            end = base + boundary.start()
            break
    return {"start": start, "end": end, "quote": text[start:end]}


def purpose_evidence(source, item, proof):
    """Restrict use checks to the clause containing each value; retain full citations."""
    if proof.path:
        return [*proof.value_refs, *proof.path["headers"]]
    contexts = []
    for ref in proof.value_refs:
        hit = _hit(source, item["value"], ref)
        local = _trial_clip(source, ref, hit)
        contexts.append(local or ref)
    return contexts


def _ordered_pair(item, text, others):
    """For an explicit parallel list, prove the order as well as the count."""
    names = [item["subject"], *others]
    if not others or any(len(re.findall(literal_name(n), text)) != 1 for n in names):
        return False
    ordered = sorted(names, key=lambda n: re.search(literal_name(n), text).start())
    start = re.search(literal_name(ordered[-1]), text).end()
    values = re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?![\d.])", text[start:])
    return len(values) == len(names) and values[ordered.index(item["subject"])] == item["value"]


def _hit(source, value, ref):
    return locate_value(source, value, ref["start"], ref["end"])


def _setting_scope(ref, item):
    """Do not guess the subject of an elliptical or parallel list of settings."""
    if item["use"] != "setting":
        return True
    text = ref["quote"]
    if tentative_claim(text) or re.search(r"\brespectively\b|分别|依次", text, re.I):
        return False
    if not re.search(r"\band\b|[,，、](?!\d)|以及", text, re.I):
        return True
    unit = item["unit"]
    quantity = r"\d\s*\\?" + re.escape(unit) + r"(?![a-zA-Z])" if unit else r"(?<![\w.])\d+"
    return len(re.findall(quantity, text)) < 2


@dataclass
class Evidence:
    refs: list
    value_refs: list
    reason: str = ""
    table: str = ""
    path: dict | None = None


class Source:
    def __init__(self, source, result):
        self.text = source
        self.tables = build_structure(source).tables
        self.gaps = result.get("unread_ranges", [])
        self.experiments = {x["id"]: x for x in result["experiments"]}
        self.names = {x["label"] for x in result["subjects"] if self.refs(x)}
        self.names.update(x.get("parent") for x in result["subjects"] if x.get("parent") and self.refs(x))
        self.names.update(x["subject"] for x in result["readings"] if x["subject"])

    def catalogue(self, data, result):
        """Keep explicit relations for audit. They never license value inheritance."""
        lineage = data["lineage"]
        for obj in result["subjects"]:
            name, parent = obj["label"], obj.get("parent")
            refs = [r for r in self.refs(obj) if named(name, r["quote"])]
            if not refs:
                continue
            lineage["objects"].append({"object_id": "obj-" + digest([name, "", ""])[:16],
                                       "name": name, "role": obj["role"], "evidence": refs})
            both = [r for r in refs if named(parent, r["quote"])]
            if parent != name and both and obj.get("relation"):
                lineage["relations"].append({"source": name, "target": parent, "relation": obj["relation"],
                                             "basis": "model_proposed", "evidence": both})
        lineage["experiments"] = result["experiments"]

    def refs(self, item):
        return [s for s in _spans(self.text, item.get("spans", [])) if not touches_unread([s], self.gaps)]

    def check(self, item, rules=None):
        refs = self.refs(item)
        values = [r for r in refs if _hit(self.text, item["value"], r)]
        evidence = Evidence(refs, values)
        if not refs:
            evidence.reason = "缺少能逐字回查的原文，或证据在未读区间"
            return evidence
        grids = [t for t in self.tables if any(t.span.start < r["end"] and r["start"] < t.span.end for r in refs)]
        if grids:
            evidence.table = grids[0].table_id
            if len(grids) == 1:
                evidence.path = _grid(self.text, grids[0], refs, item, rules, self.gaps)
            if not evidence.path:
                evidence.reason = "不能唯一核对同一表中的数值、对象和表头"
            else:
                path = evidence.path
                evidence.value_refs = [path["value"]]
                evidence.refs = _spans(self.text, [path["owner"], path["value"], *path["headers"],
                                                   *path.get("partner_cells", ()), *path.get("condition_context", ())])
        elif not values:
            evidence.reason = "数值或描述在引用中无法唯一定位"
        return evidence

    def membership(self, item, proof):
        """Require a common experiment anchor on both sides of a cross-passage statement."""
        exp = self.experiments.get(item["experiment"])
        if not exp or exp.get("conflict") or exp.get("unmatched_quotes"):
            return {}
        refs = self.refs(exp)
        common = re.compile(r"\b(?:all|both|each|every|identical|same|common|uniformly)\b|均|全部|所有|各自|相同|共同", re.I)
        collective = re.compile(r"\b(?:mean|average|pooled|overall|combined|median)\b|平均|合计|总体|中位", re.I)

        def applies(ref):
            text = ref["quote"]
            if not _setting_scope(ref, item) or denied(text, item["value"]) or collective.search(text):
                return False
            named_here = members_in(text, exp["members"])
            if re.search(r"\b(?:only|some|subset)\b|仅|部分", text, re.I) and not named_here:
                return False
            if common.search(text):
                return True
            if item["use"] != "setting" or not occasion_named(exp["label"], text):
                return False
            # Explicitly named members restrict the scope. A run-wide
            # condition must itself be predicated of the named occasion.
            if named_here:
                return len(named_here) >= 2 and not re.search(r"\brespectively\b|分别|依次", text, re.I)
            if membership_status(item["value"], exp["label"], text) == "opposed":
                return False
            # An identifier may follow the quantity ("... at T for S").
            # A shared setting still needs independent member evidence.
            return bool(re.search(r"\b(?:[a-z]+ed|was|were|is|are)\b|[\u3400-\u9fff]{2,}", text))

        settings = []
        for ref in proof.value_refs:
            hit = _hit(self.text, item["value"], ref)
            local = _trial_clip(self.text, ref, hit)
            if local and applies(local):
                settings.append(local)
        if not settings:
            return {}
        exceptions = set(exp["exceptions"])
        # Do not guess the length of an exception list. Unaccounted exceptions
        # keep the setting at its original level even when the roster looks complete.
        signals = re.compile(r"\b(?:except(?: for)?|excluding|but not|other than)\b|除了?|不包括|例外", re.I)
        for r in [*refs, *settings]:
            match = signals.search(r["quote"])
            if not match:
                continue
            tail = re.split(r"[;；。\n]|\.(?:\s|$)", r["quote"][match.end():], maxsplit=1)[0]
            excluded = {n for n in exp["members"] if named(n, tail)}
            if not excluded or not excluded <= exceptions:
                return {}
        result = {}
        for name in exp["members"]:
            if not name or name in exceptions:
                continue
            claims = [(r, membership_status(name, exp["label"], r["quote"])) for r in [*refs, *settings]]
            if any(status == "opposed" for _, status in claims):
                continue
            participation = next((r for r, status in claims if status == "supported"), None)
            for setting in settings:
                subset = members_in(setting["quote"], exp["members"]) - exceptions
                if subset and name not in subset:
                    continue
                if name in subset:
                    if exp["label"] and not occasion_named(exp["label"], setting["quote"]):
                        continue
                    member = setting
                else:
                    if not occasion_named(exp["label"], setting["quote"]):
                        continue
                    member = participation
                if not member:
                    continue
                context = member["quote"] + "\n" + setting["quote"]
                if re.search(r"(?:except(?: for)?|excluding|but not|除外|除了|不包括)\s*" + literal_name(name),
                             context, re.I) or re.search(literal_name(name) + r"\s*除外", context):
                    continue
                result[name] = _spans(self.text, [setting, member])
                break
        return result

    def direct(self, item, proof):
        label = item["subject"]
        if not label:
            return False
        if proof.path:
            return named(label, proof.path["owner"]["quote"])
        for ref in proof.value_refs:
            hit = _hit(self.text, item["value"], ref)
            ref = _trial_clip(self.text, ref, hit)
            if not ref or not named(label, ref["quote"]):
                continue
            if denied(ref["quote"], item["value"]):
                continue
            if item["kind"] != "group" and re.search(
                    r"\b(?:and|both|all)\b.*\b(?:mean|average|median)\b|平均值为|平均为", ref["quote"], re.I):
                continue
            others = [name for name in self.names if name != label and name not in label and named(name, ref["quote"])]
            if re.search(r"\brespectively\b|分别|依次", ref["quote"], re.I):
                if _ordered_pair(item, ref["quote"], others):
                    return True
                continue
            if not others:
                return True
            # A second entity in a sentence makes proximity alone insufficient.
            for clause in re.split(r"[;；。\n]", ref["quote"]):
                if named(label, clause) and item["value"] in clause and not any(named(n, clause) for n in others):
                    return True
        return False

    def occasion(self, item, proof):
        exp = self.experiments.get(item["experiment"])
        if not exp or exp.get("conflict"):
            return None
        label = exp["label"]
        if not label or not any(occasion_named(label, r["quote"]) for r in [*self.refs(exp), *proof.refs]):
            return None
        if proof.path:
            return exp if any(occasion_named(label, r["quote"]) for r in proof.refs) else None
        for ref in proof.value_refs:
            clip = _trial_clip(self.text, ref, _hit(self.text, item["value"], ref))
            if clip and _setting_scope(clip, item) and occasion_named(label, clip["quote"]):
                return exp
        return None
