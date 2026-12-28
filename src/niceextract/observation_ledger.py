"""Keep the first reader's words separate from evidence that can support a result."""
from collections import defaultdict


def table_record_id(chunk_id: str, ordinal: int) -> str:
    """Use the candidate's zero-based position in its original checked table chunk."""
    return f"{chunk_id}/{ordinal}"


def _signature(record):
    fields = record["fields"]
    parts = []
    for name, field in sorted(fields.items()):
        quote = field.get("evidence", {}).get("quote", field.get("quote"))
        parts.append((name, field.get("value"), quote or ""))
    return record["record_type"], tuple(parts)


def first_observations(result, audit):
    """Index before deduplication. Never use a retained raw assertion as a verified citation."""
    origins = defaultdict(list)
    for candidate in result.candidates:
        signature = _signature(candidate.model_dump(mode="json"))
        for chunk in candidate.chunk_ids:
            origins[chunk, signature].append(candidate.candidate_id)

    records = []
    for job in audit["jobs"]:
        chunk = job["chunk_id"]
        for index, observation in enumerate(job.get("observations", [])):
            matches = origins[chunk, _signature(observation)]
            records.append(dict(chunk=chunk, index=index, raw=observation, origins=matches,
                                status="indexed" if len(matches) == 1 else "unresolved"))
        for held in job.get("deferred", []):
            if "raw" in held:
                records.append(dict(chunk=chunk, index=held["response_index"], raw=held["raw"],
                                    origins=[], status="deferred", reason=held["reason"]))

    for table in result.table_results:
        ids = defaultdict(list)
        for ordinal, candidate in enumerate(table.candidates):
            for index in candidate["input_indices"]:
                ids[index].append(table_record_id(table.chunk_id, ordinal))
        for index, raw in zip(table.parsed["record_indices"], table.parsed["records"], strict=True):
            records.append(dict(chunk=table.chunk_id, index=index, raw=raw, origins=ids[index],
                                status="indexed" if len(ids[index]) == 1 else "unresolved"))
        for item in table.rejections:
            records.append(dict(chunk=table.chunk_id, index=item["index"], raw=item.get("raw"),
                                origins=[], status="rejected", reason=item["errors"]))
    return records


def measurement_links(rows):
    """Resolve explicit first-read relationships only against surviving unique origins."""
    direct = defaultdict(list)
    for row in rows:
        if row.get("basis") == "direct" and row.get("origin"):
            direct[row["origin"]].append(row)
    links = {}
    for child in rows:
        parents = direct.get(child.get("paired_reading"), ())
        if len(parents) != 1:
            continue
        parent = parents[0]
        if (parent["id"] != child["id"] and not parent.get("paired_reading")
                and parent["subject"] == child["subject"] and parent["table"] == child["table"]):
            links[child["id"]] = parent["id"]
    return links


def _outcome(status):
    if status in {"unlocated_value", "ambiguous_or_missing_value", "unresolved_location",
                  "unlocated_name", "unlocated_unit", "missing_member", "missing_unit",
                  "unlocated_formula", "unlocated_condition"}:
        return "location_failed"
    if status in {"covered", "corroboration", "duplicate"}:
        return "already_covered"
    if status in {"unanswered", "missing_answer", "missing_verification", "omitted"}:
        return "unanswered"
    if status in {"contradicted", "counterevidence"}:
        return "counterevidence"
    if status in {"unproven_scope", "unresolved_scope", "unconfirmed_subject", "missing_participation",
                  "unavailable_evidence", "insufficient", "uncertain", "insufficient_evidence",
                  "missing_evidence", "unknown"}:
        return "insufficient_evidence"
    # A negative verdict alone does not prove that the paper contradicts a claim.
    return status


def observation_trace(report, arm="C"):
    """Join raw reading, decisions and actual output without inferring unobserved transitions.

    Indices refer to the enclosing report. Unlinked proposals (including the independent
    read) are retained with their own IDs. The trace is never sent to the reader.
    """
    raw = defaultdict(list)
    for index, obs in enumerate(report["observations"]):
        for origin in obs["origins"]:
            raw[origin].append(index)
    final = report["arms"][arm]
    positions = {row["id"]: index for index, row in enumerate(final)}
    links = measurement_links(final)
    links.update({row["id"]: row["target"] for row in final if row.get("target") in positions})
    structured = {row["id"] for row in report["arms"]["B"]}
    checks = defaultdict(list)
    proposals = []
    for index, item in enumerate(report["decisions"]):
        parent = item.get("fact") or item.get("parent")
        for source in dict.fromkeys([parent, *item.get("parents", [])]):
            if source:
                checks[source].append(index)
        key = item["id"]
        status = item["status"]
        changed = item.get("action") in ("qualify", "caption") and status == "supported"
        destination = parent if changed or item.get("action") == "audit" else key
        covered_by = item.get("covered_by")
        outcome = _outcome(status)
        if covered_by and covered_by not in positions:
            outcome = "coverage_withdrawn"
        proposals.append(dict(index=index, id=key, parent=parent, status=status,
                              outcome=outcome, output=positions.get(destination),
                              corroborates=covered_by or item.get("corroborates") or item.get("repeats")))
    facts = []
    for fact in report["facts"]:
        key = fact["id"]
        facts.append(dict(id=key, observations=raw.get(fact["origin"], []),
                          located=fact["start"] is not None, structured=key in structured,
                          issues=fact["issues"], decisions=checks[key], output=positions.get(key)))
    return dict(arm=arm, facts=facts, proposals=proposals, measurements=links,
                outputs=positions, unlinked_observations=[
                    i for i, obs in enumerate(report["observations"]) if not obs["origins"]])
