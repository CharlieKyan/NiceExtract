"""Deterministically compact a rejected request without inventing observations or evidence."""
from copy import deepcopy
import json


def serialized_size(request):
    return len(json.dumps(request.model_dump(mode="json"), ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8"))


def passages(payload):
    shown = [*payload["initial_context"]["passages"], *payload["known_object_evidence"]]
    shown.extend(payload.get("citation_lookup", {}).get("windows", []))
    for frame in payload["lookup_history"]:
        shown.extend(frame["result"].get("passages", []))
        shown.extend(frame["result"].get("matches", []))
    return shown


def compact_request(original, targets, number, remaining, feedback, input_budget, *, child_id=None):
    """Keep whole cited passages, tool evidence and the full output contract; remove unrelated hints."""
    payload = json.loads(original.messages[-1]["content"])
    ids = [o["observation_id"] for o in targets]
    wanted = set(ids)
    if not ids or len(wanted) != len(ids) or not wanted.issubset(payload["target_scope"]["observation_ids"]):
        raise ValueError("Recovery targets are outside the original request.")
    payload["observations"] = [o for o in payload["observations"] if o["observation_id"] in wanted]
    payload["target_scope"] = {"observation_ids": ids, "count": len(ids)}
    payload["remaining_steps"] = remaining
    payload["omitted"]["extraction_hints"] += len(payload["extraction_hints"])
    payload["extraction_hints"] = []
    # Use only excerpts the failed request actually displayed. Preserve the whole passage
    # containing a target citation, including adjacent qualifications and competing names.
    spans = [e["span"] for o in targets for e in o.get("source_evidence", []) if e.get("span")]
    initial = payload["initial_context"]
    if spans:
        kept = [p for p in initial["passages"] if any(p["start"] < s["end"] and s["start"] < p["end"] for s in spans)]
        if kept:
            removed = [p["passage_id"] for p in initial["passages"] if p not in kept]
            initial["passages"] = kept
            initial.setdefault("omitted_passage_ids", []).extend(removed)
            initial["has_more"] = initial.get("has_more", False) or bool(removed)
    for passage in initial["passages"]:
        citations = passage.pop("source_citations", [])
        for citation in citations:
            owners = [key for key in citation["observation_ids"] if key in wanted]
            if owners:
                passage.setdefault("source_citations", []).append({**citation, "observation_ids": owners})
    if "citation_lookup" in payload:
        lookup = payload["citation_lookup"]
        lookup["windows"] = [w for w in lookup["windows"] if w["observation_id"] in ids]
        lookup["candidate_counts"] = {k: v for k, v in lookup["candidate_counts"].items() if k in ids}
    # Cross-step references to known objects require their original mention evidence.
    # Do not remove it independently of the corresponding identity.
    messages = deepcopy(original.messages)
    messages[0]["content"] += ("\nRegenerate valid JSON for exactly target_scope, using only the shown source. "
        "Do not infer missing ownership. Format diagnostic: " + json.dumps(feedback, ensure_ascii=False))
    messages[-1]["content"] = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    job_id = child_id or original.chunk_id
    request = original.model_copy(update={"messages": messages, "format_attempt": 2,
                                          "chunk_id": job_id, "artifact_id": f"{job_id}.step-{number:02d}"})
    size = serialized_size(request)
    if size > input_budget:
        raise ValueError("Required recovery targets, source evidence and contract exceed the input byte budget.")
    return request, passages(payload), size


def reservation_order(jobs, *, legacy=False):
    """Validate a total order before using any shared object or cached model decision."""
    ordered = []
    for i, job in enumerate(jobs):
        last = 0
        for step in job["steps"]:
            if legacy:
                step["sequence"] = len(ordered) + 1
            seq = step.get("sequence")
            if type(seq) is not int or seq <= last:
                raise ValueError("Invalid verification reservation order.")
            last = seq
            ordered.append((seq, i, step))
    ordered.sort(key=lambda item: item[0])
    if [i for i, _, _ in ordered] != list(range(1, len(ordered) + 1)):
        raise ValueError("Verification reservation order has a gap or duplicate.")
    return [(i, step) for _, i, step in ordered]


def split_targets(targets, make_request):
    """Partition a proven oversize failed group into non-overlapping, complete targets."""
    if len(targets) == 1:
        return [targets]
    middle = len(targets) // 2
    result = []
    for part in (targets[:middle], targets[middle:]):
        try:
            make_request(part)
        except ValueError:
            if len(part) > 1:
                result.extend(split_targets(part, make_request))
                continue
        result.append(part)
    return result


def restore_children(saved, originals=None):
    """Check that each failed parent's child requests cover its targets exactly once."""
    count = len(saved) if originals is None else len(originals)
    if len(saved) < count:
        raise ValueError("Missing verification groups.")
    parents = {j["job_id"]: j for j in saved[:count] if j["kind"] == "verification"}
    positions = {j["job_id"]: i for i, j in enumerate(saved, 1)}
    if any("format_parent" in j for j in parents.values()):
        raise ValueError("Original groups cannot be children of a recovery group.")
    grouped = {}
    for number, child in enumerate(saved, 1):
        if child["job_id"] in parents and child["kind"] == "verification":
            continue
        parent = parents.get(child.get("format_parent"))
        if (parent is None or not parent.get("split_recovery") or child.get("kind") != "format_recovery"
                or positions[parent["job_id"]] >= number or child.get("job_id") != f"verify-{number:04d}"
                or not child.get("observation_ids")):
            raise ValueError("Invalid recovery group.")
        grouped.setdefault(parent["job_id"], []).append(child)
    for parent in parents.values():
        children = grouped.get(parent["job_id"], [])
        if (parent["status"] == "split") != bool(parent.get("split_recovery")):
            raise ValueError("A split recovery group requires its original failed parent.")
        if not (parent.get("split_recovery") or children):
            continue
        if (len(children) < 2 or parent["status"] != "split" or not parent["steps"]
                or [obs for child in children for obs in child["observation_ids"]] != parent["observation_ids"]):
            raise ValueError("Recovery groups do not partition the failed targets.")
