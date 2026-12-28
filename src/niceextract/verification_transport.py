"""Recover a verification slot only when the adapter proved no model request left."""

import re

from .errors import ConfigurationError
from .execution import digest
from .json_validation import load_json


def record_transport(step, error):
    """Distinguish a failed connection from loss of an already submitted reply."""
    details = error.http_diagnostics
    if (error.code not in {"timeout", "transport_error"} or error.status_code is not None
            or type(error.attempts) is not int or error.attempts not in (0, 1)
            or not isinstance(details, dict) or details.get("request_outcome") != "not_sent"):
        return
    step.update(request_outcome="not_sent", outcome_unknown=False)
    if (details.get("transient_before_send") is True
            and details.get("diagnostic_status") == "transport_failure"
            and details.get("model_post_attempts") == error.attempts
            and (details.get("phase") == "preflight") == (error.attempts == 0)):
        step["unsent_receipt"] = digest(details)


def _legacy_probe(directory, step, name):
    """dev6 labelled even a failed preflight as unknown. Never infer this from prose."""
    relative = step.get("http_details")
    if (step.get("http_attempts") != 0 or step.get("outcome_unknown") is not True
            or step.get("request_outcome") != "unknown" or not isinstance(relative, str)
            or not re.fullmatch(rf"http/{re.escape(name)}\.probe-[1-9][0-9]*\.transport\.json", relative)):
        return None
    try:
        target = (directory / relative).resolve()
        if not target.is_relative_to(directory) or any((directory / "http").glob(name + ".attempt-*")):
            return None
        data = load_json(target.read_text(encoding="utf-8"))
        obs = data["connection_observation"]
        phases = obs["phase_seconds"]
        causes = data["causes"]
        if (data["diagnostic_status"] == "transport_failure" and data["phase"] == "preflight"
                and all(type(data[key]) is int and data[key] == 0 for key in ("attempt", "model_post_attempts"))
                and data["request_outcome"] == "not_sent" and data["custom_transport"] is False
                and data["certificate_verification"] is True and obs["request_kind"] == "tls_probe"
                and obs["request_status"] == "transport_failure" and obs["custom_transport"] is False
                and obs["failure_phase"] in {"tcp_connect", "tls_handshake"}
                and obs["headers_received"] is False and obs["body_complete"] is False
                and obs["status_code"] is None and obs["attempt"] == data["probe_requests"]
                and relative == f"http/{name}.probe-{obs['attempt']}.transport.json"
                and all(phases[key] is None for key in
                        ("request_headers", "request_body", "response_headers", "response_body"))
                and causes and all(c["type"] in {"ConnectTimeout", "TimeoutError", "ConnectError",
                    "ConnectionResetError", "ConnectionAbortedError", "SSLEOFError"} for c in causes)):
            return digest(data)
    except (KeyError, TypeError, ValueError, OSError, RecursionError):
        pass
    return None


def _matches_receipt(directory, step, name):
    """A live HTTP diagnostic, when referenced, must agree with the sealed step."""
    relative = step.get("http_details")
    if relative is None:
        return True  # Transferred checkpoint or adapter without an HTTP trace.
    suffix = r"probe-[1-9][0-9]*" if step["http_attempts"] == 0 else "attempt-1"
    if not isinstance(relative, str) or not re.fullmatch(rf"http/{re.escape(name)}\.{suffix}\.transport\.json", relative):
        return False
    try:
        target = (directory / relative).resolve()
        if not target.is_relative_to(directory):
            return False
        if step["http_attempts"] == 0 and any((directory / "http").glob(name + ".attempt-*")):
            return False
        details = load_json(target.read_text(encoding="utf-8"))
        return digest(details) == step["unsent_receipt"]
    except (OSError, ValueError, RecursionError):
        return False


def restore_unsent(checkpoint, job, step, name):
    """Called only after the saved reservation and reconstructed request match."""
    if (job["status"] != "failed" or step["status"] != "failed"
            or step.get("error_code") not in {"timeout", "transport_error"}
            or step.get("error_code") != job.get("error_code")
            or type(step.get("http_attempts")) is not int or step["http_attempts"] not in (0, 1)
            or any(k in step for k in ("http_status", "response_hash", "received_response_hash",
                                       "rejected_response_hash", "request_id", "usage", "validation_summary"))):
        return False
    directory = checkpoint.parent.parent.resolve()
    if any((directory / folder / (name + suffix)).exists() for folder, suffix in (
            ("analysis/cache", ".json"), ("analysis/responses", ".txt"), ("analysis/responses", ".meta.json"),
            ("responses", ".txt"), ("responses", ".meta.json"))) or (
                "unsent_receipt" in step and not _matches_receipt(directory, step, name)):
        # Persist this conflict. A second resume will not have the first
        # directory's HTTP files and must not silently regain eligibility.
        step.pop("unsent_receipt", None)
        step.pop("http_details", None)
        step.update(request_outcome="unknown", outcome_unknown=True)
        return False
    receipt = _legacy_probe(directory, step, name)
    if receipt:
        step.update(unsent_receipt=receipt, outcome_unknown=False, request_outcome="not_sent")
    if "unsent_receipt" in step:
        # The source run keeps the raw HTTP artifact. A new trace carries
        # only its checked digest, never a dangling path or unmasked data.
        step.pop("http_details", None)
    return (step.get("request_outcome") == "not_sent" and step.get("outcome_unknown") is False
            and isinstance(step.get("unsent_receipt"), str)
            and re.fullmatch("[0-9a-f]{64}", step["unsent_receipt"]) is not None)


def recovery_marker(checkpoint, job):
    directory = checkpoint.parent.parent.resolve()
    run = directory.parent if directory.name == "diagnostics" else directory
    step = job["steps"][-1]
    token = digest(["verification", job["job_id"], step["request_hash"], step["unsent_receipt"]])
    marker = run.parent / ".niceextract-recovery" / (token + ".json")
    if marker.exists() or marker.is_symlink() or marker.parent.resolve() != marker.parent:
        raise ConfigurationError("This unsent verification step is already reserved or unsafe. "
                                 "Resume the newest checkpoint instead.")
    return marker


def reopen_unsent(job, jobs, coverage_history):
    """Transfer a proven empty slot to the end of the live reservation order.

    Later cached decisions must replay first, so the new prompt can see exactly
    the same objects at generation and replay. No submitted step is removed.
    """
    old = job["steps"][-1]
    job["steps"].pop()
    job.update(status="active", attempts=len(job["steps"]))
    job.pop("error_code", None)
    for group in jobs:
        for step in group["steps"]:
            if step["sequence"] > old["sequence"]:
                step["sequence"] -= 1
    for _, record in coverage_history:
        if record["through_call"] >= old["sequence"]:
            record["through_call"] -= 1
    return old
