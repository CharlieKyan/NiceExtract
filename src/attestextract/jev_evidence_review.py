"""Run one local evidence question at a time with resumable, order-sensitive receipts."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

from .execution import digest
from .jev_evidence_questions import AXES, DISPATCH_REVISION, PROTOCOL, prepare_questions
from .jev_review import _initialize, _predict


# Only ownership decisions are authoritative in the formal row policy.
VALIDATED_CHOICES = frozenset((axis, choice) for axis in ("direct_owner", "row_subject")
                              for choice in ("bind", "uncertain", "outside"))


def review_evidence_rows(dataset, source, *, subject_label_field, context_fields=(), engine=None,
                         ledger_path=None, enabled_axes=(), observation_ids=None, reverse_options=False,
                         wording="explicit", axes=None, progress=None):
    """With no engine, return the identical evidence queue. Trial decisions are always separate."""
    if wording not in {"explicit", "legacy"} or type(reverse_options) is not bool:
        raise ValueError("Choose explicit or legacy wording and a boolean option order.")
    trial_axes = set(enabled_axes)
    if trial_axes.difference(AXES):
        raise ValueError("Unknown trial axis.")
    packets = prepare_questions(dataset, source, subject_label_field=subject_label_field,
                                context_fields=context_fields, observation_ids=observation_ids, axes=axes)
    identity = engine.identity if engine is not None and any(not p["guards"] for p in packets) else None
    live = identity is not None
    if live and ledger_path is not None:
        ledger_path = Path(ledger_path).resolve()
        if ledger_path.suffix.lower() != ".sqlite":
            raise ValueError("Use a dedicated .sqlite review ledger.")
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
    report = {"protocol": PROTOCOL, "dispatch_revision": DISPATCH_REVISION,
              "model_identity": identity, "baseline_digest": digest(dataset),
              "ownership_policy": "use_source_linked_jev_choice",
              "wording": wording, "reverse_options": reverse_options, "trial_axes": sorted(trial_axes),
              "validated_axes": sorted({axis for axis, _ in VALIDATED_CHOICES}), "validated_choices": sorted(VALIDATED_CHOICES),
              "queued": len(packets), "scored": 0, "cached": 0, "skipped_dependency": 0,
              "errors": 0, "blocked": 0, "items": [], "decisions": [], "trial_decisions": []}
    answered = {}
    with closing(sqlite3.connect(ledger_path if live and ledger_path else ":memory:", timeout=180)) as db:
        if live:
            _initialize(db)
        for number, packet in enumerate(packets, 1):
            request = deepcopy(packet["request"])
            prompt = request["questions"]["disposition"]
            if wording == "legacy":
                prompt["instructions"] = "Review the proposed association against the task and the cited source. Select the best supported option."
            if reverse_options:
                prompt["criteria"] = dict(reversed(list(prompt["criteria"].items())))
            item = {**packet, "request": request, "answer": None, "selected": None, "error": None}
            dependency = packet.get("depends_on")
            parent = answered.get(dependency["question_id"]) if dependency else None
            if live and dependency and (not parent or not dependency["choice"] or parent["answer"]["choice"] != dependency["choice"]):
                state = "skipped_dependency"
                report["skipped_dependency"] += 1
            elif packet["guards"]:
                state = "blocked"
                report["blocked"] += 1
            elif not live:
                state = "not_scored"
            else:
                # Sorting JSON keys in a hash would erase option order. Encode the native request first.
                encoded = json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                job = digest([PROTOCOL, identity, dataset["source_sha256"], packet["question_id"], encoded,
                              parent["answer"]["job_id"] if parent else None])
                try:
                    answer, reused = _predict(db, job, engine, request)
                except ValueError as exc:
                    item["error"] = str(exc)
                    report["errors"] += 1
                    state = "error"
                else:
                    item.update(answer=answer, cached=reused)
                    answered[packet["question_id"]] = item
                    state = "suggestion"
                    report["scored"] += 1
                    report["cached"] += int(reused)
                    option = packet["options"].get(answer["choice"])
                    if (option is None and (packet["axis"], answer["choice"]) in VALIDATED_CHOICES):
                        option = {"choice": answer["choice"]}
                    if option:
                        offered = {(s["start"], s["end"]) for s in option.get("evidence", [])}
                        selected_refs = [s for s in packet["evidence"]
                                         if s["evidence_id"] in packet["reading_evidence_ids"]
                                         or (s["start"], s["end"]) in offered]
                        decision = {**option, "observation_id": packet["observation_id"], "axis": packet["axis"],
                                    "source_sha256": dataset["source_sha256"], "job_id": job,
                                    "evidence": selected_refs, "question_id": packet["question_id"]}
                        if packet["other_observation_id"]:
                            decision["other_observation_id"] = packet["other_observation_id"]
                        if parent:
                            decision.update(requires_direct_id=parent["selected"]["target_id"],
                                            requires_direct_job_id=parent["answer"]["job_id"])
                        item["selected"] = decision
                        if packet["axis"] in trial_axes:
                            report["trial_decisions"].append(decision)
                        validated = ((packet["axis"], option["choice"]) in VALIDATED_CHOICES
                                     and (not dependency or ("direct_owner", "bind") in VALIDATED_CHOICES))
                        if wording == "explicit" and not reverse_options and validated:
                            report["decisions"].append(decision)
                            state = "decision"
            item["status"] = state
            report["items"].append(item)
            if progress:
                progress(number, len(packets), state)
    return report
