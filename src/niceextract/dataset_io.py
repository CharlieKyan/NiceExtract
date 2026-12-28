"""Local I/O for immutable, source-linked dataset snapshots."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from uuid import uuid4

from .dataset_annotations import display_annotations
from .dataset_statistics import STATISTIC_LABELS, statistic_series
from .errors import ConfigurationError
from .evidence import is_missing
from .measurement_syntax import _range_match
from .storage import _reject_constant, _unique_object
from .dataset_table_notes import displayed_conditions


_USE_LABELS = {"model_input": "模型设定值", "model_output": "模拟结果", "process_setting": "工艺设定值",
               "derived_setting": "计算设定值", "measured": "实测值", "indirect": "间接求得",
               "table_reported": "原表报告值", "design_target": "设计目标",
               "classification_threshold": "分类阈值", "sensitivity_input_range": "敏感性分析范围",
               "boundary_condition": "边界条件"}
_FORMAL_ROUTES = {"direct_source": "原文直接对应", "source_link": "通过原文关系连接",
                  "jev_decision": "经 JEV 判读"}


def _read_json_object(path: Path) -> dict:
    try:
        data = json.loads(path.read_bytes().decode("utf-8-sig"), object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return data


def _check_keys(options) -> None:
    keys = {"identity_fields", "subject_label_field", "row_subject", "field_policies", "organize_subjects",
            "fixed_fields", "row_policy", "context_fields"}
    if not isinstance(options, dict) or options.keys() - keys:
        raise ConfigurationError("Unknown dataset option; allowed fields are " + ", ".join(sorted(keys)) + ".")


def load_dataset_options(path: Path | None) -> dict:
    options = _read_json_object(path) if path is not None else {}
    _check_keys(options)
    return options


def check_dataset_request(task, options) -> None:
    if options is None:
        return
    from .dataset import validate_dataset_options
    _check_keys(options)
    if task.input_materials is None:
        raise ConfigurationError("dataset_options requires a simple task.")
    validate_dataset_options(list(task.input_materials.field_list), **options)


def _read_row_contract(path):
    receipt = _read_json_object(path)
    options = receipt.get("options")
    if (type(receipt.get("analysis_requested")) is not bool or not isinstance(options, dict)
            or options.get("row_policy") not in ("formal", "research")
            or receipt.get("protocol") != options["row_policy"] + "-v1"
            or "subject_label_field" not in options
            or not (options["row_policy"] == "research" and options["subject_label_field"] is None
                    or isinstance(options["subject_label_field"], str) and options["subject_label_field"].strip())):
        raise ConfigurationError("Invalid or unsupported row-contract.json. Select the original run directory.")
    _check_keys(options)
    return receipt


def run_row_options(task, options, table_subject, prior=None):
    """Reuse exactly the row interpretation that belonged to a resumed extraction."""
    from .row_task import resolve_row_options

    saved = None
    if prior is not None:
        from .execution import _checkpoint_path
        path = _checkpoint_path(prior).parent.parent / "row-contract.json"
        if path.is_file():
            saved = _read_row_contract(path)["options"]
    if saved is not None:
        if options is not None and not isinstance(options, dict):
            raise ConfigurationError("dataset_options must be an object.")
        options = {**saved, **(options or {})}
    resolved = resolve_row_options(task, options, table_subject=table_subject)
    check_dataset_request(task, resolved)
    if saved is not None and json.loads(json.dumps(resolved)) != saved:
        raise ConfigurationError("Resume requires the original row contract. Use offline reassembly to change it.")
    return resolved


def assemble_from_files(source_path: str | Path, run_dir: str | Path, *, output_dir=None,
                        result_path=None, analysis_path=None, raw_only: bool = False, **options) -> dict:
    """Rebuild a dataset from one source and its frozen run without loading credentials."""
    from .dataset import assemble_dataset

    run_dir = Path(run_dir)
    # read_text() performs universal newline translation; evidence offsets must survive CRLF.
    source = Path(source_path).read_bytes().decode("utf-8")
    result = _read_json_object(Path(result_path) if result_path is not None else run_dir / "result.json")
    if type(raw_only) is not bool or raw_only and analysis_path is not None:
        raise ValueError("raw_only must be a boolean and cannot select an analysis_path when enabled.")
    analysis = None
    archived = Path(analysis_path) if analysis_path is not None else run_dir / "analysis" / "analysis.json"
    contract = None
    contract_path = run_dir / "diagnostics" / "row-contract.json"
    if result_path is None and contract_path.is_file():
        contract = _read_row_contract(contract_path)
        options = {**contract["options"], **options}
    from .verification_sources import evidence_exclusions
    # Older incomplete runs may have no verification. A saved check of the
    # completed observations is valid even when other source ranges were missed.
    incomplete = result.get("chunk_failures") or result.get("prose_gaps")
    expect_analysis = contract is None or contract["analysis_requested"] or archived.is_file()
    if not raw_only and (analysis_path is not None or expect_analysis and (archived.is_file() or not incomplete)):
        analysis = _read_json_object(archived)
        if analysis_path is None and result_path is None:
            from .verification_replay import revalidate_archived_relations
            analysis = revalidate_archived_relations(source, analysis, run_dir / "diagnostics" / "analysis",
                                                     table_fallbacks=evidence_exclusions(result, source=source))
    manifest = run_dir / "diagnostics" / "manifest.json"
    if not raw_only and analysis_path is None and result_path is None and manifest.is_file():
        version = _read_json_object(manifest).get("package_version", "")
        prefix = "0.1.0.dev"
        if isinstance(version, str) and version.startswith(prefix):
            release = version[len(prefix):]
            if release.isdecimal() and int(release) < 57:
                options.setdefault("reader_view", True)
    if result_path is None and analysis_path is None:
        options["_filing_trace"] = run_dir / "diagnostics"
    data = assemble_dataset(source, result, analysis, **options)
    if output_dir is not None:
        save_dataset(data, output_dir, document=result["source"].get("name"))
    return data


def _json_file(path: Path, data: object) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def _csv_file(path: Path, columns, rows) -> None:
    stream = path.open("x", encoding="utf-8-sig", newline="")
    try:
        with stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            for row in rows:
                writer.writerow({
                    key: json.dumps(value, ensure_ascii=False, allow_nan=False)
                    if isinstance(value, (list, dict)) else value
                    for key, value in row.items()
                })
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def export_observations(dataset: dict, destination: str | Path, subject=None, **filters) -> Path:
    """Save a query_dataset selection as one UTF-8 BOM CSV row per observation, to a new file."""
    from .dataset import query_dataset
    from .dataset_annotations import TYPED_READING_COLUMNS

    columns = ("observation_id", "direct_subject", "direct_scope", "target_subject", "target_scope",
               "target_candidates", "reviewed_target", "field", "value", "unit", "statement_basis",
               "citation_status", "citation_reason", "measurement_use", "purpose", "conditions", "statistic", "delivery")
    if dataset.get("formal_projection"):
        columns += ("formal_status", "formal_reason", "formal_route")
    if "research_projection" in dataset:
        columns += ("attribution_basis", "display_citation_status", "source_property", "display_evidence", "research_notes")
    if dataset.get("field_types") or any("field_type_status" in o for o in dataset["observations"]):
        columns += TYPED_READING_COLUMNS
    if filters.get("include_descendants") or filters.get("self_only") or (subject is not None
            and filters.get("include_descendants") is None and dataset.get("statement_protocol") == "source-v2"):
        columns += ("query_scope", "query_path")
    rows, seen = [], set()
    for obs in query_dataset(dataset, subject, **filters):
        oid = obs["observation_id"]
        if oid in seen:
            continue
        seen.add(oid)
        choices = obs.get("filing_subjects", obs.get("delivery_candidates", []))
        direct = obs["direct"]
        target = obs["target"] if "filing_subjects" not in obs else {}
        candidates = []
        if len(choices) == 1:
            target = choices[0]
        elif len(choices) > 1:
            target = {}
            for option in choices:
                if option.get("label"):
                    scope = option.get("scope") or option.get("id")
                    candidates.append(f'{option["label"]}（{scope}）' if scope else option["label"])
        row = {key: obs.get(key) for key in columns}
        published = obs.get("research_subject") or obs.get("formal_subject")
        if published and obs.get("row_ids"):
            target = published
            direct = {"label": target["direct_label"], "scope": target.get("direct_scope")}
            if "research_projection" in dataset:
                row.update(attribution_basis=target.get("basis") or (obs.get("target") or {}).get("statement_basis", "unknown"),
                           display_citation_status="located" if target.get("evidence") else obs.get("citation_status"),
                           display_evidence=target.get("evidence", []))
        row.update(direct_subject=direct.get("label") or obs.get("entity"), direct_scope=direct.get("scope"),
                   target_subject=target.get("label"), target_scope=target.get("scope"),
                   target_candidates="｜".join(candidates), reviewed_target=obs.get("reviewed_filing_subject", {}).get("label"),
                   statement_basis=obs.get("statement_basis", "unknown"))
        rows.append(row)
    target_path = Path(destination).absolute()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    _csv_file(target_path, columns, rows)
    return target_path


def _main_rows(data, status_column):
    columns = data.get("context_columns", {})
    observations = {obs["observation_id"]: obs for obs in data["observations"]}
    for row, lineage in zip(data["rows"], data["lineage"]["rows"], strict=True):
        annotations = [lineage["status"]]
        annotations.extend(note["text"] for note in lineage.get("research_notes", ()))
        label_field = data.get("subject_label_field")
        if ("cell_annotations" in lineage and label_field and lineage.get("subject_label")
                and row.get(label_field) != lineage["subject_label"]):
            annotations.append("归档主体 " + lineage["subject_label"])
        if not data.get("subject_label_field") and lineage.get("subject_label"):
            annotations.append("主体 " + lineage["subject_label"])
            if "subject_annotations" in lineage:
                annotations.extend(display_annotations(lineage["subject_annotations"], key, fallback)
                                   for key, fallback in (("statement_basis", "unknown"), ("citation_status", "unverified")))
        for oid in lineage.get("observations", []):
            observation = observations[oid]
            opinion = observation.get("jev_review", {})
            if opinion.get("state") == "field_opinion":
                verdict = {"supported": "支持按此字段使用", "mismatch": "认为不适用于此字段"}.get(
                    opinion.get("field_verdict"), "仍待核")
                annotations.append(f"Jev 对 {observation['field']} 的意见：{verdict}")
            for endpoint in observation.get("filing_subjects", []):
                if endpoint.get("explanation"):
                    annotations.append("归属说明 " + endpoint["explanation"])
        annotations.extend(lineage["context"])
        context = {}
        if columns:
            if "subject" in columns:
                context[columns["subject"]] = lineage.get("subject_label") or "归属待定"
            members = [observations[oid] for field, ids in lineage["cells"].items()
                       if field not in data["identity_fields"] for oid in ids]
            if not members and "cell_annotations" in lineage:
                members = [observations[oid] for oid in lineage["observations"]]
            names = [o.get("reviewed_direct_name") or (o["direct"].get("local_mention") or {}).get("quote") or o.get("entity")
                     or o["direct"].get("label") for o in members]
            context[columns["direct"]] = "｜".join(dict.fromkeys(n for n in names if n))
            qualifiers = []
            for obs in members:
                statistic = obs.get("statistic")
                if not statistic and _range_match(str(obs["value"]), str(obs.get("unit") or "")):
                    statistic = "范围"
                reading = "、".join(dict.fromkeys(str(c) for c in (statistic, displayed_conditions(obs))
                                                  if c))
                use = _USE_LABELS.get(obs.get("measurement_use")) or _USE_LABELS.get(obs.get("purpose"))
                if not use and obs.get("measurement_use") not in (None, "unspecified"):
                    use = obs["measurement_use"]
                if use and use not in reading:
                    reading = "、".join(filter(None, (reading, use)))
                if method := obs.get("measurement_method_caption"):
                    reading = "、".join(filter(None, (reading, "表题原文 " + " / ".join(ref["quote"] for ref in method))))
                if local := obs.get("measurement_method_local"):
                    reading = "、".join(filter(None, (reading, "该值原注 " + " / ".join(ref["quote"] for ref in local))))
                if reading:
                    qualifiers.append((obs["field"] + " " if len(members) > 1 else "") + reading)
            context[columns["statistic"]] = "｜".join(dict.fromkeys(qualifiers))
        statistics = lineage.get("statistics", {})
        for field, receipts in lineage.get("cell_annotations", {}).items():
            labels = data["annotation_columns"][field]
            if labels.get("route"):
                route = lineage.get("cell_routes", {}).get(field, {}).get("route")
                context[labels["route"]] = _FORMAL_ROUTES.get(route, route)
            context[labels["statement_basis"]] = display_annotations(receipts, "statement_basis", "unknown")
            context[labels["citation_status"]] = display_annotations(receipts, "citation_status", "unverified")
            if field in data["schema"]:
                for receipt in receipts:
                    reason = receipt.get("citation_reason")
                    if reason and receipt["citation_status"] == "unverified":
                        annotations.append(f"{field} 引文未核实：{reason}")
                    elif reason and reason.startswith("引文已找回"):
                        annotations.append(f"{field} {reason}")
                    if receipt.get("reviewed_filing_subject"):
                        annotations.append(f'{field} Jev 建议归属 {receipt["reviewed_filing_subject"]["label"]}')
                    elif receipt.get("review_opinion") == "disagreed":
                        annotations.append(f"{field} Jev 对原判断持异议")
        yield {**row, **{k: c["value"] for k, c in statistics.items()}, **context,
               status_column: "｜".join(dict.fromkeys(annotations))}


def _annotation_items(value, readings, entity, *, series, research=False):
    items = []
    uses = {_USE_LABELS.get(obs.get("measurement_use")) or _USE_LABELS.get(obs.get("purpose")) for obs in readings}
    for obs in readings:
        subject = obs.get("research_subject") or obs.get("formal_subject") or {}
        direct = subject.get("direct_label") or obs.get("reviewed_direct_name")
        direct = direct or (obs.get("direct") or {}).get("label")
        is_child = direct != entity or subject.get("id") != subject.get("direct_id")
        use = _USE_LABELS.get(obs.get("measurement_use")) or _USE_LABELS.get(obs.get("purpose"))
        statistic = obs.get("statistic")
        if statistic in (None, "unknown", "unspecified", "value", "point"):
            statistic = STATISTIC_LABELS.get(obs.get("statistic_kind"))
        else:
            statistic = STATISTIC_LABELS.get(statistic, statistic)
        item = {"value": obs["value"] if series else value}
        parts = obs.get("statistic_parts") or {}
        if parts.get("qualifier"):
            item["qualifier"] = parts["qualifier"]
        if parts.get("bound_operator"):
            item["bound_operator"] = parts["bound_operator"]
        if research:
            item["observation_id"] = obs["observation_id"]
            if obs.get("source_property"):
                item["source_property"] = obs["source_property"]
            if (obs.get("reading_review") or {}).get("condition_uncertain"):
                item["condition_note"] = "条件尚未定位，请核对原句"
            if subject.get("basis") == "inferred" or obs.get("statement_basis") == "inferred":
                item["attribution"] = "推断"
            refs = [*obs.get("citation_evidence", []), *subject.get("evidence", []), *obs.get("research_use_evidence", []),
                    *obs.get("field_equivalence_evidence", [])]
            item["evidence"] = []
            for ref in refs:
                if isinstance(ref, dict) and ref.get("quote") and ref not in item["evidence"]:
                    item["evidence"].append(ref)
            if (use == _USE_LABELS["measured"] and obs.get("research_subject") and obs.get("source_kind") == "prose"
                    and not any(re.search(r"实测|测得|测量|观测记录|\bmeasur(?:ed|ement)\b", ref["quote"], re.I)
                                for ref in item["evidence"])):
                use = "原文报告值，测量方式待核"
            if (not use and obs.get("numeric_value")
                    and not obs.get("measurement_method_local") and not obs.get("measurement_method_caption")):
                use = "原文报告值，用途未核明"
        local = obs.get("measurement_method_local", [])
        if local:
            item["method_local"] = " / ".join(ref["quote"] for ref in local)
        method = obs.get("measurement_method_caption", [])
        if method:
            item["method_context"] = " / ".join(ref["quote"] for ref in method)
        if research:
            item["evidence"].extend(ref for ref in [*method, *local] if ref not in item["evidence"])
        for key, detail in (("unit", obs.get("numeric_unit") or obs.get("unit")),
                            ("conditions", displayed_conditions(obs)), ("statistic", statistic),
                            ("direct_entity", direct if is_child else None),
                            ("direct_scope", subject.get("direct_scope") if is_child
                             and subject.get("direct_scope") != subject.get("scope") else None),
                            ("use", use if research or len(uses) > 1 or use != _USE_LABELS["measured"] else None)):
            if not is_missing(detail) and not (key == "direct_scope" and _cell_reference(detail)):
                item[key] = detail
        if item not in items:
            items.append(item)
    if len(items) > 1 and not series and not research:
        return [{"value": value, "contexts": [{k: v for k, v in item.items() if k != "value"} for item in items]}]
    return items or [{"value": value}]


def _cell_reference(value):
    return isinstance(value, str) and re.fullmatch(r"table-\d+-r\d+-c\d+", value)


def dataset_annotation(data: dict, *, document: str | None = None) -> dict:
    """Show the current main rows in order, with only their recorded field qualifiers."""
    from .dataset_subject_rows import schema_rows

    by_id = {o["observation_id"]: o for o in data["observations"]}
    label = data.get("subject_label_field")
    proofs = data["lineage"].get("rows", [])
    registered = {o["object_id"] for o in data["lineage"].get("objects", ()) if o.get("object_id")}
    scopes, unscoped_ids = {}, {}
    for proof in proofs:
        subject, scope = proof.get("subject_label"), proof.get("scope")
        if isinstance(subject, str):
            if isinstance(scope, str) and scope.strip() and not _cell_reference(scope):
                scopes.setdefault(subject, set()).add(scope)
            elif proof.get("subject_id") in registered:
                unscoped_ids.setdefault(subject, set()).add(proof["subject_id"])
    rows = data["rows"]
    if data.get("status_column") and (data.get("subject_organization") or data.get("formal_projection")):
        rows = schema_rows(data)
    records = []
    research = "research_projection" in data
    for index, row in enumerate(rows):
        proof = proofs[index] if index < len(proofs) else {}
        entity = row.get(label) if label else proof.get("subject_label")
        record = {"entity": entity}
        if proof.get("record_level"):
            record["record_level"] = proof["record_level"]
            if proof.get("occasion"):
                record["occasion"] = proof["occasion"]
                record["occasion_label"] = proof.get("occasion_label")
        scope = proof.get("scope")
        if (isinstance(entity, str) and entity == proof.get("subject_label")
                and isinstance(scope, str) and scope in scopes.get(entity, ())):
            # A bare mention of the same name does not identify a second object.
            subject_id = proof.get("subject_id")
            if len(scopes[entity]) > 1 or (subject_id in registered and unscoped_ids.get(entity, set()) - {subject_id}):
                record["scope"] = scope
        if (research or not data.get("formal_projection")) and proof.get("status"):
            record["status"] = proof["status"]
        if research and proof.get("research_notes"):
            record["notes"] = proof["research_notes"]
        fields = {}
        for field in data["schema"]:
            value = row.get(field)
            if field == label or is_missing(value):
                continue
            readings = [by_id[oid] for oid in proof.get("cells", {}).get(field, ())
                        if oid in by_id and by_id[oid].get("field") == field]
            if proof.get("research_subjects"):
                readings = [{**obs, "research_subject": proof["research_subjects"][obs["observation_id"]]}
                            if obs["observation_id"] in proof["research_subjects"] else obs for obs in readings]
            # Older main tables can combine a range and mean in one cell.
            # Only expand a series that the existing table actually published.
            series = len(readings) > 1 and statistic_series(readings) == value
            if len(readings) > 1 and not series:
                raw = data["rows"][index][field]
                readings = [obs for obs in readings if type(obs.get("value")) is type(raw) and obs["value"] == raw]
            fields[field] = _annotation_items(value, readings, entity, series=series, research=research)
        records.append({**record, "fields": fields})
    view = {"document": document or data.get("document_id"), "verification": "未人工核实"}
    if research and data.get("source_analysis_status"):
        view["source_analysis_status"] = data["source_analysis_status"]
    if label:
        view["subject_field"] = label
    if data.get("extraction_status") in {"partial", "failed"}:
        view["extraction_status"] = data["extraction_status"]
    if (data.get("jev_review") or {}).get("errors"):
        view["review_status"] = "partial"
    return {**view, "records": records}


def _research_csv(data, view, path):
    """Keep original column values usable and put their qualifiers beside each row."""
    from .dataset_subject_rows import schema_rows

    columns = list(data["schema"])
    extra = []
    levels = data.get("research_projection", {}).get("record_levels", False)
    for name in ("读数说明", "出处位置", *(("记录层级", "实验出处", "用途") if levels else ())):
        while name in columns:
            name += "_"
        columns.append(name)
        extra.append(name)
    rows = []
    for row, record in zip(schema_rows(data), view["records"], strict=True):
        details, locations = [], []
        if data.get("source_analysis_status") in ("partial", "failed"):
            details.append("本篇归属查证未全部完成")

        def add_locations(field, evidence):
            for ref in evidence:
                if isinstance(ref, dict) and "start" in ref and "end" in ref:
                    locations.append(f"{field} [{ref['start']},{ref['end']})")

        for field, items in record["fields"].items():
            for item in items:
                qualifiers = [str(item[k]) for k in ("statistic", "conditions", "condition_note", "use") if item.get(k)]
                if item.get("qualifier") or item.get("bound_operator"):
                    qualifiers.append("原文限定 " + " ".join(str(item[k]) for k in ("qualifier", "bound_operator") if item.get(k)))
                if item.get("method_context"):
                    qualifiers.append("表题原文 " + item["method_context"])
                if item.get("method_local"):
                    qualifiers.append("该值原注 " + item["method_local"])
                unit = item.get("unit")
                if unit and not str(item["value"]).rstrip().endswith(str(unit)):
                    qualifiers.insert(0, str(unit))
                if item.get("direct_entity"):
                    qualifiers.append("直接对象 " + item["direct_entity"])
                if item.get("attribution"):
                    qualifiers.append(item["attribution"])
                if qualifiers:
                    details.append(f"{field} {item['value']} " + "，".join(qualifiers))
                add_locations(field, item.get("evidence", []))
        for note in record.get("notes", []):
            field = note["field"]
            value = " ".join(str(note[k]) for k in ("value", "unit") if note.get(k) is not None)
            details.append(f"{field} {value}，{note['text']}")
            add_locations(field, note.get("evidence", []))
        exported = {**row, extra[0]: "｜".join(dict.fromkeys(details)),
                    extra[1]: "｜".join(dict.fromkeys(locations))}
        if levels:
            exported[extra[2]] = {"subject": "对象", "experiment": "实验", "group": "组"}.get(record.get("record_level"))
            exported[extra[3]] = record.get("occasion_label") or record.get("occasion")
            exported[extra[4]] = "｜".join(dict.fromkeys(item["use"] for values in record["fields"].values()
                                                       for item in values if item.get("use")))
        rows.append(exported)
    _csv_file(path, columns, rows)


def save_dataset(data: dict, directory: str | Path, *, document: str | None = None) -> Path:
    """Publish the readable rows, CSV views and JSON provenance together to a fresh directory."""
    target = Path(directory).absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Dataset destination already exists: {target}. Choose a new directory.")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Keep the staging path short inside a named paper's nested pass directory.
    # mkdir below reserves it exclusively before any file is written.
    stage = target.parent / (".ds-" + uuid4().hex[:12])
    # Inherit the destination directory's ACL, including under managed Windows profiles.
    stage.mkdir()
    try:
        _json_file(stage / "dataset.json", data)
        _json_file(stage / "lineage.json", data["lineage"])
        partial = data.get("extraction_status") in {"partial", "failed"}
        view = dataset_annotation(data, document=document)
        name = "annotation.partial.json" if partial or "review_status" in view else "annotation.json"
        _json_file(stage / name, view)
        main = "main.partial" if partial else "main"
        status_column = data.get("status_column")
        if status_column:
            statistics = [col for mapping in data.get("statistic_columns", {}).values() for col in mapping.values()]
            columns = []
            for field in [*data["schema"], *statistics]:
                columns.append(field)
                columns.extend(data.get("annotation_columns", {}).get(field, {}).values())
            columns.extend([*data.get("context_columns", {}).values(), status_column])
            if data.get("subject_organization") or data.get("formal_projection"):
                from .dataset_subject_rows import schema_rows
                if "research_projection" in data:
                    _research_csv(data, view, stage / (main + ".csv"))
                else:
                    _csv_file(stage / (main + ".csv"), data["schema"], schema_rows(data))
                _csv_file(stage / (main + ".annotated.csv"), columns, _main_rows(data, status_column))
            else:
                _csv_file(stage / (main + ".csv"), columns, _main_rows(data, status_column))
        else:
            _csv_file(stage / (main + ".csv"), data["schema"], data["rows"])
        # Keep the first columns immediately usable, including when the export is empty.
        columns = ["observation_id", "entity", "direct_subject", "direct_subject_status", "target_subject",
                   "field", "value", "unit", "conditions", "statistic", "purpose", "delivery", "source_record"]
        details = []
        for observation in data["observations"]:
            detail = dict(observation)
            detail["direct_subject"] = (observation.get("direct") or {}).get("label") or observation.get("entity")
            detail["target_subject"] = (observation.get("target") or {}).get("label")
            published = observation.get("research_subject") or observation.get("formal_subject")
            if observation.get("row_ids") and published:
                detail["target_subject"] = published["label"]
                detail["direct_subject"] = published["direct_label"]
            details.append(detail)
            for key in detail:
                if key not in columns:
                    columns.append(key)
        _csv_file(stage / "observations.csv", columns, details)
        stage.rename(target)
    except BaseException:
        for name in ("dataset.json", "lineage.json", "annotation.json", "annotation.partial.json", "main.csv", "main.annotated.csv",
                     "main.partial.csv", "main.partial.annotated.csv", "observations.csv"):
            (stage / name).unlink(missing_ok=True)
        stage.rmdir()
        raise
    return target
