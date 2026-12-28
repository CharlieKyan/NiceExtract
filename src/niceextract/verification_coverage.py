"""Preserve the source each verification group saw when extraction fills a missing range."""

from dataclasses import dataclass

from .errors import ConfigurationError
from .execution import digest
from .json_validation import load_json
from .models import ExtractionResult
from .verification_sources import SourceIndex, unread_ranges


@dataclass
class VerificationView:
    result: ExtractionResult
    observations: list
    quarantined: list
    entries: dict
    index: SourceIndex
    batches: list
    fingerprint: str

    def __post_init__(self):
        self.by_id = {o["observation_id"]: o for o in self.observations}


def new_groups(batches, known_ids=(), offset=0):
    groups = []
    for batch in batches:
        ids = [o["observation_id"] for o in batch if o["observation_id"] not in known_ids]
        if ids:
            number = offset + len(groups) + 1
            groups.append({"job_id": f"verify-{number:04d}", "kind": "verification", "status": "pending",
                           "attempts": 0, "steps": [], "observation_ids": ids})
    return groups


def _expanded(old, new):
    def gaps(view):
        return unread_ranges(view.result.prose_gaps, view.result.chunk_failures)

    def fallback_scopes(view):
        return [tuple(t.get(k) for k in ("table_id", "start", "end", "route", "page", "reason"))
                for t in view.result.table_fallbacks]

    before, after = gaps(old), gaps(new)
    if (not before or before == after or old.result.source != new.result.source
            or old.result.task != new.result.task or fallback_scopes(old) != fallback_scopes(new)
            or any(not any(a["start"] <= b["start"] and b["end"] <= a["end"] for a in before) for b in after)):
        return False
    for key, observation in old.by_id.items():
        fresh = new.by_id.get(key)
        if not fresh or any(observation.get(field) != fresh.get(field) for field in (
                "source_evidence", "record_type", "entity", "value", "conditions", "unit", "row_relations",
                "reported_use", "statement_basis", "source_property", "name_handling", "value_role", "property_scope")):
            return False
    return True


def coverage_plan(path, state, current, make_view):
    """Check old inventories against their own extraction, then append newly available work."""
    try:
        saved = state["jobs"]
        records = state.get("coverage_history", [])
        if not records and state["fingerprint"] == current.fingerprint:
            return [], new_groups(current.batches), [], current.fingerprint
        if not isinstance(records, list) or any(not isinstance(r, dict) for r in records):
            raise ValueError("coverage history")
        history = []
        for n, record in enumerate(records, 1):
            file = (path.parent / "coverage" / f"source-{n}.json").resolve()
            if not file.is_relative_to(path.parent.resolve()):
                raise ValueError("coverage path")
            raw = load_json(file.read_text(encoding="utf-8"))
            if digest(raw) != record["sha256"]:
                raise ValueError("coverage snapshot checksum")
            view = make_view(ExtractionResult.model_validate(raw))
            if view.fingerprint != record["fingerprint"]:
                raise ValueError("coverage identity")
            history.append((view, record))
        expanded = state["fingerprint"] != current.fingerprint
        if expanded:
            file = path.parent.parent / "extraction-result.json"
            raw = load_json(file.read_text(encoding="utf-8"))
            previous = make_view(ExtractionResult.model_validate(raw))
            if previous.fingerprint != state["fingerprint"]:
                raise ValueError("previous extraction identity")
            history.append((previous, {"through_job": len(saved), "through_call": state["calls_used"],
                                       "sha256": digest(raw), "fingerprint": previous.fingerprint}))
        inventory, known = [], set()
        last_call = 0
        for i, (view, record) in enumerate(history):
            next_view = history[i + 1][0] if i + 1 < len(history) else current
            if not _expanded(view, next_view):
                raise ValueError("extraction coverage or candidate changed unexpectedly")
            roots = new_groups(view.batches, known, len(inventory))
            inventory.extend(roots)
            known.update(k for job in roots for k in job["observation_ids"])
            end, call = record["through_job"], record["through_call"]
            if (type(end) is not int or not len(inventory) <= end <= len(saved)
                    or type(call) is not int or not last_call <= call <= state["calls_used"]):
                raise ValueError("coverage boundary")
            # Extra jobs before this boundary can only be validated format-recovery children.
            if any(j.get("kind") != "format_recovery" for j in saved[len(inventory):end]):
                raise ValueError("unexpected group before coverage extension")
            inventory.extend(saved[len(inventory):end])
            last_call = call
        additional = new_groups(current.batches, known, len(inventory))
        return history, inventory if expanded else inventory + additional, additional if expanded else [], state["fingerprint"]
    except (OSError, KeyError, TypeError, ValueError):
        raise ConfigurationError("Verification checkpoint or coverage snapshot is damaged or incompatible; no new model request was sent.") from None


def write_coverage(trace, history):
    for n, (view, record) in enumerate(history, 1):
        raw = view.result.model_dump(mode="json")
        # The snapshot is private run material and uses the destination trace's normal masking.
        record["sha256"] = digest(trace._mask(raw))
        trace.write_json(f"analysis/coverage/source-{n}.json", raw, atomic=True)
