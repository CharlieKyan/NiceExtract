"""Keep the source or review route for each displayed cell."""

from collections import defaultdict

from .dataset_subject_identity import _field_refs, _spans


def set_cell_routes(data, source, by_id, decisions):
    pair_decisions = defaultdict(list)
    for vote in decisions:
        other = vote.get("other_observation_id")
        if other:
            pair_decisions[vote["observation_id"]].append((other, vote))
            pair_decisions[other].append((vote["observation_id"], vote))
    fields = set()
    for proof in data["lineage"]["rows"]:
        members = set(proof["observations"])
        routes = {}
        for field, ids in proof["cells"].items():
            kinds, evidence, jobs = [], [], []
            for oid in ids:
                obs = by_id[oid]
                subject = obs.get("formal_subject") or {}
                kinds.append(subject.get("route", "source_link"))
                evidence.extend(_field_refs(obs, {"value", "entity", "unit", "conditions"}))
                evidence.extend(subject.get("evidence", ()))
                evidence.extend(obs.get("field_equivalence_evidence", ()))
                table = obs.get("table_context") or {}
                evidence.extend([table.get("value"), table.get("owner"), *table.get("headers", ())])
                jobs.extend(subject.get("job_ids", ()))
                for other, vote in pair_decisions[oid]:
                    same_row = other in members
                    separation = (vote["choice"] == "separate" and not same_row and obs.get("record_group")
                                  and obs["record_group"] == by_id[other].get("record_group"))
                    limited = (vote["choice"] == "not_shared" and not same_row and
                               (obs.get("property_scope") == "object" or by_id[other].get("property_scope") == "object")
                               and subject.get("id") == (by_id[other].get("formal_subject") or {}).get("id"))
                    if same_row and vote["choice"] in {"same", "shared"} or separation or limited:
                        jobs.append(vote["job_id"])
                        evidence.extend(vote["evidence"])
                        obs["formal_route"] = "jev_decision"
            kind = "jev_decision" if jobs else ("source_link" if "source_link" in kinds else "direct_source")
            routes[field] = {"route": kind, "observation_ids": list(ids), "evidence": _spans(source, evidence),
                             "job_ids": list(dict.fromkeys(jobs))}
        proof["cell_routes"] = routes
        fields.update(routes)
    used = set(data["schema"]) | set(data.get("context_columns", {}).values()) | {data["status_column"]}
    for columns in (*data.get("statistic_columns", {}).values(), *data.get("annotation_columns", {}).values()):
        used.update(columns.values())
    for field in data["schema"]:
        if field in fields:
            name = field + "_归档路径"
            while name in used:
                name += "（抽取）"
            used.add(name)
            data["annotation_columns"][field]["route"] = name
