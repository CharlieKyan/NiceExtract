"""Budgeted, source-grounded rereading of one immutable extraction run."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .dataset_io import assemble_from_files, save_dataset
from .dataset_supplement import SupplementProgress, run_supplement, supplement_provider
from .diagnostics import redact_text
from .execution import digest
from .transport import TRANSPORT_FAILURE_LIMIT


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, value):
    with NamedTemporaryFile(dir=path.parent, prefix=".pass-metadata-", mode="w", encoding="utf-8",
                            delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _publish(target, dataset, document, receipt):
    # Publish the directory and its receipt together. A killed worker can replay
    # completed provider receipts even if its local exports were interrupted.
    with TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        save_dataset(dataset, stage / "dataset", document=document)
        _write(stage / "round.json", receipt)
        stage.rename(target)


def _review_sidecar(report):
    readings = []
    proposed = {}
    conflicting = set()
    for decision in report["decisions"]:
        entry = {k: v for k, v in decision.items() if k not in {"attempt", "provider_id", "job_id"}}
        key = entry.get("observation_id")
        if key and key in proposed:
            if entry != proposed[key]:
                conflicting.add(key)
            continue
        if key:
            proposed[key] = entry
        readings.append({**entry, "review_job_id": decision["job_id"], "review_provider_id": decision["provider_id"]})
    if conflicting:
        # Keep the original decisions in the report. One frozen observation cannot
        # be resolved by choosing between conflicting conditions or source occurrences.
        report["conflicting_reading_ids"] = sorted(conflicting)
        readings = [entry for entry in readings if entry.get("observation_id") not in conflicting]
    return {"source_sha256": report["source_sha256"], "reviewed_by": "source rereading", "readings": readings}


def run_extraction_passes(source_path, run_dir, *, output_dir, passes=2, calls_per_pass=1,
                          mode=None, dataset_options=None, backend=None, secrets=(),
                          ledger_path=None, raw_only=False, additional_call_limit=None, transport_paused=False,
                          service_blocked=False):
    """Keep pass one and every source-verified addition, and publish final/dataset.

    The pass count includes the frozen extraction. Per-round dispatch limits and
    the shared ledger's cumulative ceiling both apply. Only confirmed unsent
    transient failures may reuse a credit when the backend opts into recovery.
    An upstream transport or service pause allows ledger replay but forbids new requests.
    """
    if type(transport_paused) is not bool:
        raise ValueError("transport_paused must be a boolean.")
    if type(service_blocked) is not bool:
        raise ValueError("service_blocked must be a boolean.")
    if type(passes) is not int or passes < 1 or type(calls_per_pass) is not int or calls_per_pass < 0:
        raise ValueError("passes must be positive and calls_per_pass must be nonnegative integers.")
    if additional_call_limit is not None:
        if type(additional_call_limit) is not int or additional_call_limit < 0:
            raise ValueError("additional_call_limit must be a nonnegative integer.")
        calls_per_pass = min(calls_per_pass, additional_call_limit)
    if mode not in {None, "adaptive", "discovery", "statements"}:
        raise ValueError("mode must be adaptive, discovery or statements.")
    if passes > 1 and calls_per_pass and backend is None:
        raise ValueError("Supply the single-attempt backend for supplemental passes.")
    source_path, run_dir, root = (Path(p).resolve() for p in (source_path, run_dir, output_dir))
    if root == run_dir or run_dir.is_relative_to(root) or any(root.is_relative_to(run_dir / name)
            for name in ("dataset", "diagnostics", "analysis")):
        raise ValueError("Choose a separate pass output directory to preserve the frozen run.")
    ledger = Path(ledger_path or root / "ledger.sqlite").resolve()
    if ledger.suffix.lower() != ".sqlite" or ledger == root / "writer.sqlite":
        raise ValueError("Use a separate .sqlite supplement ledger.")
    options = {"row_policy": "research", **(dataset_options or {})}
    original_review = options.pop("reading_review", None)
    if isinstance(original_review, (str, Path)):
        original_review = _read(Path(original_review))
    reviews = list(original_review) if isinstance(original_review, list) else [original_review] if original_review else []
    def assemble():
        return assemble_from_files(source_path, run_dir, raw_only=raw_only, **options, reading_review=reviews or None)

    data = assemble()
    source = source_path.read_bytes().decode("utf-8")
    secrets = (*secrets, getattr(backend, "_api_key", None))
    if redact_text(source, secrets) != source:
        raise ValueError("Original source contains a configured credential.")
    root.mkdir(exist_ok=True, parents=True)
    signature_path = root / "pass-config.json"
    if mode is None:
        mode = _read(signature_path)["mode"] if signature_path.is_file() else "adaptive"
    signature = {"baseline": digest(data), "passes": passes, "mode": mode, "calls_per_pass": calls_per_pass,
                 "ledger": str(ledger), "provider": supplement_provider(backend), "protocol": 1}
    if additional_call_limit is not None:
        signature["additional_call_limit"] = additional_call_limit
    upstream = {}
    if transport_paused:
        upstream["transport_paused"] = True
    if service_blocked:
        upstream["service_blocked"] = True
    signature.update(upstream)
    if not signature_path.exists() and any(p.name != "writer.sqlite" and not
            ((root / "writer.sqlite").is_file() and p.name.startswith(".pass-metadata-")) for p in root.iterdir()):
        raise ValueError("Choose a fresh pass directory or resume an existing pass run.")
    with closing(sqlite3.connect(root / "writer.sqlite", timeout=1)) as writer:
        # Process lock released by SQLite on crash, independently of the durable
        # provider reservations. Another writer must not publish an in-flight call as final.
        writer.execute("BEGIN IMMEDIATE")
        if signature_path.exists():
            if _read(signature_path) != signature:
                raise ValueError("Pass directory belongs to another configuration or frozen run.")
        else:
            _write(signature_path, signature)
        final = root / "final"
        if final.exists():
            result = _read(final / "round.json")
            if not (root / "passes.json").exists():
                _write(root / "passes.json", result)
            return result
        first = {"pass": 1, "observations": len(data["observations"]), "kind": "frozen_extraction"}
        if not (root / "pass-001").exists():
            _publish(root / "pass-001", data, source_path.name, first)
        rounds = [first]
        reason = "pass_limit" if calls_per_pass else "zero_budget"
        extraction_status = data.get("extraction_status", "complete")
        analysis_status = data.get("source_analysis_status")
        unresolved = set()
        total_limit = (passes - 1) * calls_per_pass
        if additional_call_limit is not None:
            total_limit = min(total_limit, additional_call_limit)
        progress = SupplementProgress(total_limit, service_blocked=service_blocked)
        pauses = upstream.copy()
        if transport_paused:
            progress.transport_streak = TRANSPORT_FAILURE_LIMIT
        spent = 0
        previous_windows = set()
        for number in range(2, passes + 1):
            if not calls_per_pass:
                break
            limit = (number - 1) * calls_per_pass
            if additional_call_limit is not None:
                limit = min(limit, additional_call_limit)
                if not upstream and spent >= total_limit and not rounds[-1].get("deferred_unsent"):
                    reason = "budget_exhausted"
                    break
            target = root / f"pass-{number:03}"
            if target.exists():
                receipt = _read(target / "round.json")
                reviews.append(receipt["reading_review"])
                data = _read(target / "dataset" / "dataset.json")
            else:
                report = run_supplement(data, source, ledger_path=ledger,
                    max_calls=limit, dispatch_limit=calls_per_pass, retry_failed=False,
                    backend=backend, secrets=secrets, statements=mode == "statements", discovery=mode != "statements",
                    previous_windows=previous_windows, adaptive=mode == "adaptive", _progress=progress)
                review = _review_sidecar(report)
                previous = {o["observation_id"] for o in data["observations"]}
                pending_fields = {o["observation_id"] for o in data["observations"] if
                                  o.get("fit", {}).get("status") == "unknown"} if mode == "adaptive" else set()
                reviews.append(review)
                data = assemble()
                added = sorted(o["observation_id"] for o in data["observations"] if o["observation_id"] not in previous)
                receipt = {"pass": number, "reading_review": review, "report": report, "added": added,
                           "observations": len(data["observations"])}
                if mode == "adaptive":
                    receipt["resolved_fields"] = sorted(o["observation_id"] for o in data["observations"] if
                        o["observation_id"] in pending_fields and o.get("fit", {}).get("status") == "supported")
                _publish(target, data, source_path.name, receipt)
            report = receipt["report"]
            previous_windows.update(tuple(pair) for pair in report["attempted_windows"])
            pending = {item["reason"] for item in report["pending"]}
            spent = report["attempts_used"]
            rounds.append({"pass": number, "added": len(receipt["added"]), "pending": len(report["pending"]),
                           "observations": receipt["observations"], "attempts_used": spent})
            if "resolved_fields" in receipt:
                rounds[-1]["resolved_fields"] = len(receipt["resolved_fields"])
            # Failures remain in the ledger after successful recovery. Only
            # latest pending states count, including those from earlier windows.
            unresolved.difference_update(item["job_id"] for item in report["failures"])
            unresolved.update(item["job_id"] for item in report["pending"] if item["reason"] != "not_dispatched")
            if report.get("deferred_unsent"):
                rounds[-1]["deferred_unsent"] = True
            for flag in ("transport_paused", "service_blocked"):
                if report.get(flag):
                    pauses[flag] = True
            if pauses:
                rounds[-1].update(pauses)
                if upstream and (receipt["added"] or receipt.get("resolved_fields")):
                    continue
                break
            if unresolved and "not_dispatched" not in pending and not report.get("deferred_unsent"):
                break
            if not receipt["added"] and not receipt.get("resolved_fields") and not pending:
                reason = "no_new_findings"
                break
            reason = "budget_exhausted" if pending else "pass_limit"
        review_partial = bool(pauses or unresolved)
        if review_partial:
            reason = "incomplete_review"
        partial = review_partial or any(s in {"partial", "failed"} for s in (extraction_status, analysis_status))
        result = {"status": "partial" if partial else "complete", "stop_reason": reason, "rounds": rounds,
                  "extraction_status": extraction_status, "source_analysis_status": analysis_status,
                  "review_status": "partial" if review_partial else "complete",
                  "attempts_used": spent, "final_dir": str(final / "dataset"), "ledger": str(ledger)}
        result.update(pauses)
        _publish(final, data, source_path.name, result)
        _write(root / "passes.json", result)
        return result
