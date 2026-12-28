"""Ground the use of quantitative table cells in their own caption and local layout."""

from collections import defaultdict
from decimal import Decimal
import re

from .dataset_statistics import value_statistic
from .structure import caption_quotes as _captions
from .verification_sources import eligible_region


_CLASSIFICATION = re.compile(r"\bclassification\b|分类", re.I)
_SENSITIVITY = re.compile(r"\bsensitivity analys(?:is|es)\b|敏感性分析", re.I)
_INPUT_RANGE = re.compile(r"\b(?:range[s]? of (?:input )?parameters?|(?:input|parameter) ranges?)\b|参数(?:的)?取值范围", re.I)
_MEASURED = re.compile(
    r"^\s*(?:(?:table|表)\s*[0-9]+[\s:：.．–—-]*)?"
    r"(?:measured\s+|measurements(?:\s+of\b|\s*$)|实测)", re.I)
_MIXED = re.compile(r"\b(?:not|versus|vs\.?|predicted and|and predicted|and simulated|simulated and)\b|预测与|与预测|模拟与|与模拟|非实测", re.I)
_METHOD_IN_CAPTION = re.compile(
    r"\b(?:estimated|interpreted|derived|inferred|calculated)\s+(?:from|by|using|with)\b|"
    r"(?:估算|估计|推算|反演|计算|推断)(?:所得|得到|得出|结果|值)", re.I)
_DIRECT_HEADER = re.compile(r"^(?:directly\s+)?measured\b|^实测", re.I)
_INDIRECT_HEADER = re.compile(r"^(?:estimated|interpreted|derived|inferred|calculated)\b|^(?:估算|推算|计算)(?:值|所得)", re.I)
_NEGATED_METHOD = re.compile(r"\b(?:not|never)\s+(?:\w+ly\s+)?$|(?:并非|未经|不是)\s*$", re.I)
_ALTERNATE_METHOD = re.compile(r"\b(?:and|or|but|versus|vs\.?)\s+(?:directly\s+)?"
                               r"(?:estimated|interpreted|inferred|measured|derived|calculated)\b|"
                               r"(?:与|或)(?:实测|估算|推算|计算)", re.I)
_SECONDARY_SUBJECT = re.compile(
    r"(?:at|with|in|under|using|during|after|before)\s+"
    r"(?:an?|the|this|these|those|[a-z-]+ing)\s+(?:[\w-]+\s+)*[\w-]+", re.I)
_LOCAL_METHOD = re.compile(
    r"^(?:(?:(?:this|these|the)\s+)?(?:values?|readings?|results?|entries)\s+"
    r"(?:(?:was|were|is|are)\s+)?)?(?:(?P<direct>(?:directly\s+)?measured)\b|"
    r"(?P<indirect>estimated|interpreted|derived|inferred|calculated)\b)"
    r"(?=\s*(?:[.)\];,]|$)|\s+(?:from|by|with|using|at|in|on|after|before)\b)"
    r"|^(?:该值|此值|数值)?(?:为|系)?(?:(?P<direct_zh>实测)|(?P<indirect_zh>估算|估计|推算|反演|计算|推断)(?:值|所得|得到|得出))", re.I)
_OTHER_USE = re.compile(
    r"\b(?:predicted|estimated|target|expected|simulated|modeled|modelled|setpoint|thresholds?|"
    r"rated|ratings?|nominal|specifications?)\b|预测|预计|模型设定|理论值|阈值|额定|标称|规格", re.I)


def _class_boundaries(table, numeric):
    # A broad classification caption can cover both defining cutoffs and
    # measurements grouped by class. Elect only a series that partitions an
    # axis using two open tails and touching inner intervals.
    axes = defaultdict(list)
    for cell in table.cells:
        if cell.cell_id in numeric and cell.rowspan == cell.colspan == 1:
            axes["row", cell.row].append((cell.column, cell.cell_id))
            axes["column", cell.column].append((cell.row, cell.cell_id))
    result = {}
    for axis in axes.values():
        if len(axis) < 2:
            continue
        axis.sort()
        if axis[-1][0] - axis[0][0] + 1 != len(axis):
            continue
        ids = [cell for _, cell in axis]
        if "lower_bound" in numeric[ids[0]]:
            ids.reverse()
        if "upper_bound" not in numeric[ids[0]] or "lower_bound" not in numeric[ids[-1]]:
            continue
        if any("min" not in numeric[key] or "max" not in numeric[key] for key in ids[1:-1]):
            continue
        if all(_adjacent(numeric[a], numeric[b]) for a, b in zip(ids, ids[1:])):
            for key in ids:
                result[key] = ids
    return result


def _adjacent(left, right):
    return Decimal(left.get("upper_bound", left.get("max"))) == Decimal(right.get("lower_bound", right.get("min")))


def table_captions(source, structure, table_fallbacks=()):
    return {table.span.start: [c for c in _captions(source, table)
                               if eligible_region(c["start"], c["end"], len(source), table_fallbacks)]
            for table in structure.tables}


def method_context(captions, proposed_use):
    if proposed_use == "indirect":
        return captions
    # An archived answer may call a reading measured although the table names
    # an indirect method. Preserve that context without assigning a method
    # mentioned in the caption to every column in a mixed table.
    return [c for c in captions if any(not _NEGATED_METHOD.search(c["quote"][:m.start()])
                                       for m in _METHOD_IN_CAPTION.finditer(c["quote"]))]


def table_measurement_uses(source, structure, table_fallbacks=(), *, captions_by_start=None):
    if captions_by_start is None:
        captions_by_start = table_captions(source, structure, table_fallbacks)
    assignments = {}
    for table in structure.tables:
        captions = captions_by_start[table.span.start]
        title = " ".join(c["quote"] for c in captions)
        if not title or _MIXED.search(title):
            continue
        classification = _CLASSIFICATION.search(title)
        sensitivity = _SENSITIVITY.search(title) and _INPUT_RANGE.search(title)
        measured = any(_MEASURED.match(c["quote"]) for c in captions)
        if sum(bool(x) for x in (classification, sensitivity, measured)) != 1:
            continue
        quantities = {}
        citations = {}
        mixed_measurements = measured and (_OTHER_USE.search(title) or _METHOD_IN_CAPTION.search(title))
        for cell in table.cells:
            raw = source[cell.span.start:cell.span.end]
            if measured and _OTHER_USE.search(raw):
                mixed_measurements = True
            _, parts = value_statistic(source, {"value": raw}, None, [])
            if parts:
                quantities[cell.cell_id] = parts
                citations[cell.cell_id] = {"start": cell.span.start, "end": cell.span.end,
                                           "quote": raw, "ref": cell.cell_id}
        if classification:
            for key, partition in _class_boundaries(table, quantities).items():
                tails = [citations[partition[0]], citations[partition[-1]]]
                assignments[key] = "classification_threshold", captions + tails
        elif sensitivity:
            for key, parts in quantities.items():
                if "min" in parts:
                    assignments[key] = "sensitivity_input_range", captions
        elif not mixed_measurements:
            for key in quantities:
                assignments[key] = "measured", captions
    return assignments


def _local_methods(obs, path, source):
    """Read methods stated on the value itself or in a note linked to its heading."""
    cell = path.get("value")
    refs = [ref for ref in path.get("condition_context", []) if "note_start" in ref and "note_end" in ref]
    methods = []
    for ref in ([cell] if cell else []) + refs:
        start, end = ref.get("start"), ref.get("end")
        if not (type(start) is int and type(end) is int and 0 <= start < end <= len(source)
                and source[start:end] == ref.get("quote")):
            continue
        phrase = ref["quote"].strip()
        if ref is cell:
            value = str(obs.get("value") or "").strip()
            if not value or not phrase.startswith(value):
                continue
            phrase = phrase[len(value):].strip()
            unit = str(obs.get("unit") or "").strip()
            if unit and phrase.startswith(unit):
                phrase = phrase[len(unit):].strip()
            phrase = phrase.lstrip("([（,，;； ").strip()
        if match := _LOCAL_METHOD.match(phrase):
            method = "measured" if match["direct"] or match["direct_zh"] else "indirect"
            methods.append(("table_reported" if _ALTERNATE_METHOD.search(phrase) else method, ref))
        elif ref is cell:
            # A second quantity can have its own method (e.g. a timing or
            # calibration condition). A bare adverbial before the method
            # does not establish that a different quantity is being qualified.
            for mention in _METHOD_IN_CAPTION.finditer(phrase):
                before = phrase[:mention.start()]
                if not _NEGATED_METHOD.search(before) and not _SECONDARY_SUBJECT.fullmatch(before.strip()):
                    methods.append(("table_reported", ref))
                    break
    return methods


def source_measurement_use(obs, source):
    """Resolve the heading and local qualification without guessing through a conflict."""
    use = obs.get("reported_use")
    if use in (None, "unspecified"):
        use = obs.get("measurement_use", "unspecified")
    if obs.get("source_kind") != "table" or use not in {"measured", "indirect"}:
        return use, []
    path = obs.get("table_context") or {}
    if not path.get("gap") and not path.get("qualifier_gap"):
        methods = _local_methods(obs, path, source)
        headings = [entry["quote"].strip() for entry in path.get("headers", [])]
        direct = any(_DIRECT_HEADER.match(h) for h in headings)
        indirect = any(_INDIRECT_HEADER.match(h) for h in headings)
        if direct or indirect:
            if direct == indirect or any(_MIXED.search(h) or _ALTERNATE_METHOD.search(h) for h in headings):
                return "table_reported", [ref for _, ref in methods]
            header_use = "measured" if direct else "indirect"
            return ("table_reported" if any(m != header_use for m, _ in methods) else header_use,
                    [ref for _, ref in methods])
        if methods:
            kinds = {m for m, _ in methods}
            return (kinds.pop() if len(kinds) == 1 else "table_reported"), [ref for _, ref in methods]
    return ("table_reported" if use == "measured" and obs.get("measurement_method_caption") else use), []
