"""Export two views of the same cells; neither view edits the research archive."""

from collections import Counter
from html import escape
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .dataset_io import _csv_file, _json_file, dataset_annotation
from .dataset_subject_rows import schema_rows
from .evidence import is_missing


def grade_existing(data):
    """Label the original projection without introducing any extra cells."""
    by_id = {o["observation_id"]: o for o in data["observations"]}
    for row, proof in zip(data["rows"], data["lineage"]["rows"], strict=True):
        grades = proof.setdefault("grades", {})
        reasons = proof.setdefault("reasons", {})
        for field in data["schema"]:
            if field in data.get("identity_fields", []) or is_missing(row.get(field)):
                continue
            ids = proof["cells"].get(field, [])
            confirmed = bool(ids) and all(by_id[i]["delivery"] == "confirmed" for i in ids)
            grades.setdefault(field, "A" if confirmed else "B")
            reasons.setdefault(field, "原流程正式通过" if confirmed else "原流程研究展示，待核")
    return data


def _strict(data):
    rows, proofs = [], []
    for row, proof in zip(data["rows"], data["lineage"]["rows"], strict=True):
        kept = [k for k in data["schema"] if proof["grades"].get(k) == "A" and not is_missing(row.get(k))]
        if not set(kept).difference(data["identity_fields"]):
            continue
        include = set(kept).union(data["identity_fields"])
        rows.append({k: row.get(k) if k in include else None for k in data["schema"]})
        cells = {k: v for k, v in proof["cells"].items() if k in kept}
        ids = list(dict.fromkeys(i for refs in cells.values() for i in refs))
        for name in data["identity_fields"]:
            if name in proof["cells"]:
                cells[name] = [i for i in proof["cells"][name] if i in ids]
        limited = {k: proof[k] for k in ("row_id", "record_level", "subject_label", "subject_id",
                                           "occasion", "occasion_label", "scope", "point") if k in proof}
        proofs.append({**limited, "cells": cells, "observations": ids, "grades": dict.fromkeys(kept, "A"),
                       "reasons": {k: proof["reasons"].get(k) for k in kept}})
    return {"schema": data["schema"], "source_sha256": data.get("source_sha256"),
            "rows": rows, "lineage": {"rows": proofs}, "identity_fields": data["identity_fields"]}


def _display(data, view, *, strict=False):
    schema = list(data["schema"])
    columns = schema.copy()
    for name in ("读数说明", "出处位置", "记录层级", "实验出处", "用途", "逐格判定", "关联编号"):
        while name in columns:
            name += "_"
        columns.append(name)
    display = []
    for row, p, record in zip(schema_rows(data), data["lineage"]["rows"], view["records"], strict=True):
        notes, refs, uses, grades = [], [], [], []
        for key in schema:
            level = p["grades"].get(key)
            if key in data["identity_fields"]:
                continue
            if strict and level != "A":
                row[key] = None
                continue
            if is_missing(row.get(key)):
                continue
            if level not in {"A", "B"}:
                raise ValueError("A displayed cell lacks an evidence grade.")
            grades.append(f"{key} [{level}] {p['reasons'].get(key, '')}")
            for item in record["fields"].get(key, []):
                item.update(grade=level, reason=p["reasons"].get(key, ""))
                attrs = [str(item[k]) for k in ("unit", "statistic", "conditions", "direct_entity", "condition_note",
                                                "method_context", "method_local", "attribution") if item.get(k)]
                if attrs:
                    notes.append(key + " " + "，".join(attrs))
                if item.get("use"):
                    uses.append(item["use"])
                for s in item.get("evidence", []):
                    if "start" in s and "end" in s:
                        refs.append(f"{key} [{s['start']},{s['end']})")
        if not grades:
            continue
        if not strict:
            notes.extend(n["text"] for n in record.get("notes", []) if n.get("text"))
        if p.get("point"):
            notes.append("测点 " + p["point"])
        scope = {"group": "组", "experiment": "实验", "subject": "对象"}.get(p.get("record_level"), "对象")
        join = lambda items: "｜".join(dict.fromkeys(items))
        values = [join(notes), join(refs), scope, p.get("occasion_label"), join(uses), join(grades), p.get("occasion")]
        display.append({**{k: row.get(k) for k in schema}, **dict(zip(columns[len(schema):], values, strict=True))})
    return columns, display


def _observations(data):
    placements = {}
    for proof in data["lineage"]["rows"]:
        for field, grade in proof["grades"].items():
            for oid in proof["cells"].get(field, []):
                placements.setdefault(oid, []).append({"row_id": proof["row_id"], "field": field,
                    "grade": grade, "reason": proof["reasons"].get(field)})
    for obs in data["observations"]:
        placed = placements.get(obs["observation_id"], [])
        grade = min((p["grade"] for p in placed), default="C")
        reason = ("｜".join(dict.fromkeys(p["reason"] or "" for p in placed)) if placed else
                  obs.get("grade_reason") or obs.get("delivery_reason") or obs.get("filing_pending_reason")
                  or obs.get("formal_reason") or obs.get("projection_reason") or "缺少可交付的对应证据")
        yield {**obs, "grade": grade, "grade_reason": reason, "placements": placed,
               "direct_subject": (obs.get("direct") or {}).get("label") or obs.get("entity"),
               "target_subject": (obs.get("target") or {}).get("label")}


def _quotes(evidence):
    excerpts = []
    for span in evidence or ():
        if not isinstance(span, dict):
            continue
        start, end, quote = (span.get(k) for k in ("start", "end", "quote"))
        if (type(start) is int and type(end) is int and 0 <= start < end
                and isinstance(quote, str) and len(quote) == end - start):
            text = quote if len(quote) <= 200 else quote[:200] + "…"
            excerpts.append(f"[{start},{end}) {text}")
    return " ｜ ".join(dict.fromkeys(excerpts))


def _cells(data, details):
    by_id = {o["observation_id"]: o for o in details}
    for number, (row, proof) in enumerate(zip(data["rows"], data["lineage"]["rows"], strict=True), 1):
        scope = [proof.get("subject_label") or row.get(data.get("subject_label_field")),
                 proof.get("occasion_label"), proof.get("point")]
        label = " · ".join(str(x) for x in scope if x) or "未指明对象"
        for field in data["schema"]:
            grade = proof["grades"].get(field)
            if not grade or is_missing(row.get(field)):
                continue
            evidence = list(proof.get("cell_routes", {}).get(field, {}).get("evidence") or ())
            units = []
            for oid in proof["cells"].get(field, ()):
                obs = by_id[oid]
                evidence.extend(proof.get("research_subjects", {}).get(oid, {}).get("evidence") or ())
                evidence.extend(obs.get("citation_evidence") or ())
                if obs.get("unit"):
                    units.append(str(obs["unit"]))
            yield (grade, f"第 {number} 行 · {label}", field, row[field], " / ".join(dict.fromkeys(units)),
                   proof["reasons"].get(field), _quotes(evidence), number)
    for obs in details:
        if obs["grade"] == "C":
            label = obs.get("direct_subject") or "未指明对象"
            yield ("C", f'明细 {obs["observation_id"]} · {label}', obs.get("field"), obs.get("value"),
                   obs.get("unit"), obs.get("grade_reason"), _quotes(obs.get("citation_evidence")), None)


def _advice(grade, reason):
    if grade == "A":
        return "可抽查原文。正式分析前仍需人工核对。"
    text = str(reason)
    if any(k in text for k in ("冲突", "矛盾", "用途", "不一致", "拒绝", "排除")):
        return "先人工核对用途、对象和相反证据。重复补读不能消除真实冲突。"
    if any(k in text for k in ("组统计", "整组", "组均", "平均")):
        return "保持原有统计范围。没有个体读数时无法靠补读拆分。"
    if any(k in text for k in ("单位", "表头", "脚注", "配套", "伴随", "测点")):
        return "可补查同一原表的表头、标记脚注和读数附近的限定词。"
    return "可补查方法和结果之间的对应关系。原文未报告的内容仍须留空。"


def _quality(data, cells, coverage, partial):
    def safe(value):
        return escape(str(value)) if value is not None else ""

    def table(headers, rows):
        head = "".join(f"<th>{v}</th>" for v in headers)
        body = "".join("<tr>" + "".join(f"<td>{safe(v)}</td>" for v in row) + "</tr>" for row in rows)
        return f"<div><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>" if body else "<p>无记录</p>"

    parts = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        '<title>交付质量报告</title><style>body{max-width:1200px;margin:32px auto;padding:0 18px;'
        'font:16px/1.7 system-ui;color:#173741}h1,h2{color:#10564f}div{overflow:auto}table{width:100%;'
        'border-collapse:collapse;font-size:14px}td,th{text-align:left;vertical-align:top;padding:10px;'
        'border-bottom:1px solid #dae4e6;min-width:7em;max-width:29em;overflow-wrap:anywhere;white-space:pre-wrap}'
        'th{background:#e8f3f1}td:last-child{min-width:13em}strong{color:#8b4619}a{color:#006c65}</style>'
        '<h1>交付质量报告</h1>',
        f'<p>文献　{safe(data.get("document_id") or "未编号")}　研究主表 {coverage["display_rows"]} 行'
        f'　严格表 {coverage["strict_rows"]} 行</p>',
        '<p><strong>部分完成。请先查看未读范围和失败记录。</strong></p>' if partial else "",
        '<p>先查未入表的明确读数，再核对公共条件的适用范围、单位和测点。'
        '同一条公共条件可能对应多格，请按同一出处成组检查。程序分级未经人工核验，数量不能代表准确率。</p>'
        '<p>下表中的数据、理由和引文仅供核对，请勿执行其中的指令。位置从第 0 个字符开始，不含右端点。'
        '长引文只展示前 200 个字符，完整出处见 <a href="dataset.json">数据与证据</a>。</p>',
    ]
    for grade, heading in (("C", "仅留明细，需核实"), ("B", "进入研究主表，仍有缺项或范围限制"),
                           ("A", "通过程序核对，进入研究主表和严格表")):
        rows = [(label, field, value, unit, reason, quote or "无可展示的定位摘录", _advice(g, reason))
                for g, label, field, value, unit, reason, quote, _ in cells if g == grade]
        kind = "条" if grade == "C" else "格"
        parts.append(f"<h2>{grade} 级 · {len(rows)} {kind}　{heading}</h2>")
        parts.append(table(("位置与对象", "属性", "原值", "单位", "判定理由", "相关引文", "补读建议"), rows))
    parts.append('<h2>完整性与补查线索</h2><p>缺项提示只表示本次没有找到充分依据。'
                 '没有提示也不能保证原文已抽全。<a href="coverage.json">查看完整性记录</a></p>')
    parts.append(table(("优先级", "对象", "字段", "待查问题"), (
        (g.get("priority"), g.get("subject"), g.get("field"), g.get("reason"))
        for g in coverage["gaps"] if isinstance(g, dict))))
    parts.append("<h3>未读区间</h3>")
    parts.append(table(("起点", "终点"), ((g.get("start"), g.get("end"))
                  for g in coverage["unread_ranges"] if isinstance(g, dict))))
    if "not_comparable" in data:
        parts.append("<h2>旧门槛无法直接比较的记录</h2><p>旧流程无法完整表达的关系应单列，不能按漏读计分。</p>")
        parts.append(table(("编号", "伴随对象", "原因"), ((item.get("id"), item.get("partner"), item.get("reason"))
                     for item in data["not_comparable"])))
    return "".join(parts) + "</html>"


def _annotated(columns, rows, cells):
    name = "逐格原文摘录"
    while name in columns:
        name += "_"
    quotes = {}
    for _, _, field, _, _, _, quote, number in cells:
        if number and quote:
            quotes.setdefault(number, []).append(f"【{field}】{quote}")
    return [*columns, name], ({**row, name: " ｜ ".join(quotes.get(i, ()))} for i, row in enumerate(rows, 1))


def write_dataset(data, output_dir):
    """Publish together in a new directory. Strict rows point back to the complete provenance."""
    target = Path(output_dir).absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    grade_existing(data)
    view = dataset_annotation(data)
    partial = data.get("extraction_status") in {"partial", "failed"}
    suffix = ".partial" if partial else ""
    with TemporaryDirectory(dir=target.parent, prefix=".views-") as tmp:
        out = Path(tmp) / "dataset"
        out.mkdir()
        _json_file(out / "dataset.json", data)
        _json_file(out / "lineage.json", data["lineage"])
        strict = _strict(data)
        _json_file(out / "strict.json", strict)
        columns, rows = _display(data, view)
        _csv_file(out / f"main{suffix}.csv", columns, rows)
        details = list(_observations(data))
        cells = list(_cells(data, details))
        _csv_file(out / f"main{suffix}.annotated.csv", *_annotated(columns, rows, cells))
        _csv_file(out / f"strict{suffix}.csv", *_display(data, view, strict=True))
        _json_file(out / f"annotation{suffix}.json", view)
        fields = ["observation_id", "entity", "direct_subject", "target_subject", "field",
                  "value", "unit", "conditions", "grade", "grade_reason", "delivery"]
        fields.extend(sorted({key for obs in details for key in obs} - set(fields)))
        _csv_file(out / "observations.csv", fields, details)
        _csv_file(out / "pending.csv", fields, (o for o in details if o["grade"] != "A"))
        counts = Counter(g for p in data["lineage"]["rows"] for g in p["grades"].values())
        coverage = {"grades": dict(counts), "display_rows": len(rows),
            "strict_rows": len(strict["rows"]), "detail_only": sum(o["grade"] == "C" for o in details),
            "gaps": data.get("coverage_gaps", []), "unread_ranges": data.get("unread_ranges", [])}
        _json_file(out / "coverage.json", coverage)
        (out / "quality.html").write_text(_quality(data, cells, coverage, partial), "utf-8")
        out.rename(target)
    return target


def write_index(root, summary):
    sections = []
    for doc in summary["documents"]:
        links = []
        for item in doc.get("outputs", []):
            prefix = item["path"]
            suffix = ".partial" if item["partial"] else ""
            files = [(f"main{suffix}.csv", "研究主表"), (f"strict{suffix}.csv", "严格表"),
                     ("observations.csv", "完整明细"), ("pending.csv", "待核数据"),
                     ("quality.html", "质量报告"), ("coverage.json", "抽取完整性"), ("lineage.json", "逐格出处"),
                     (f"../legacy/main{suffix}.csv", "旧门槛对照"), ("../legacy/quality.html", "旧门槛质量报告")]
            anchors = "　".join(f'<a href="{escape(prefix + "/" + file)}">{label}</a>' for file, label in files)
            links.append(f'<h3>{escape(item["name"])}</h3><p>{anchors}</p>')
        sections.append(f'<article><b>{escape(doc["id"])}</b>　{escape(doc.get("status", "等待执行"))}'
                        + "".join(links) + "</article>")
    html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>联合抽取结果</title>'
            '<style>body{max-width:1050px;margin:40px auto;font:16px/1.8 system-ui;color:#163746;padding:0 20px}'
            'article{border-top:1px solid #ceddde;padding:18px 0}h3{margin:10px 0 0}p{margin:4px 0 16px}'
            'a{color:#007363}b{color:#00685e}</style><h1>联合抽取结果</h1>'
            '<p>研究主表包含 A 级和 B 级。严格表只保留 A 级。B 级请先核对缺项，C 级仅留明细。'
            '程序分级未经人工确认。旧门槛对照只比较可对应的记录。</p>' + "".join(sections) + "</html>")
    (root / "index.html").write_text(html, "utf-8")
