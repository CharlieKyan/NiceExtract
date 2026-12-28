"""One Markdown source and one task in, one JSON-ready table of pending observations out."""
from . import __version__
from .backends import OpenAICompatibleBackend, ReplayBackend
from .errors import BackendError, ConfigurationError, NiceExtractError, TaskValidationError
from .first_read import FirstReadCallLimitError, read_original
from .observation_draft import Draft, build_draft, validate_refinements
from .observation_ledger import measurement_links


_ACCESS_ERRORS = {"permission_denied", "authentication_error", "billing_error"}
# BackendError.code can contain arbitrary text when supplied by a custom adapter.
_PUBLIC_CODES = _ACCESS_ERRORS | {
    "adapter_error", "backend_error", "call_limit", "context_overflow", "empty_response",
    "http_error", "invalid_request", "invalid_response", "json_prompt_required", "not_found",
    "rate_limited", "refusal", "server_error", "timeout", "transport_error", "truncated_response",
    "unsupported_response",
}


class ExtractionError(Exception):
    """Public errors carry a stage and a short code, never a provider response."""

    def __init__(self, stage, code):
        self.stage = stage
        self.code = code
        super().__init__(f"{stage}/{code}")


def openai_backend(*, base_url: str, model: str, api_key: str, provider_options=None):
    """Create a Chat Completions client from trusted server-side settings."""
    if not isinstance(base_url, str) or not base_url.startswith("https://") or not api_key:
        raise ExtractionError("setup", "invalid_connection")
    try:
        return OpenAICompatibleBackend(
            base_url, model, api_key, structured_output="json_object",
            max_attempts=1, provider_options=provider_options, tls_mode="auto",
        )
    except (NiceExtractError, ValueError, TypeError):
        raise ExtractionError("setup", "invalid_connection") from None


class _BudgetedBackend:
    """Limit model calls across both phases, including verification of proposals."""

    def __init__(self, backend, limit):
        try:
            self.name = backend.name
            self._generate = backend.generate
            self.mode = getattr(backend, "mode", "live")
            self.structured_output = getattr(backend, "structured_output", "off")
            attempts = getattr(backend, "max_attempts", 1)
            protocol = getattr(backend, "output_protocol", "flat-v1")
        except Exception:
            # Adapter properties can themselves raise errors containing credentials.
            raise ExtractionError("setup", "invalid_backend") from None
        if (not isinstance(self.name, str) or not self.name.strip() or not callable(self._generate)
                or attempts != 1 or self.mode not in ("live", "replay")):
            raise ExtractionError("setup", "invalid_backend")
        if protocol != "flat-v1":
            raise ExtractionError("setup", "unsupported_protocol")
        self.limit = limit
        self.count = 0
        self.blocked = None

    def generate(self, request):
        if self.blocked:
            raise BackendError("Access denied.", attempts=0, code=self.blocked)
        if self.limit is not None and self.count >= self.limit:
            raise BackendError("Call budget exhausted.", attempts=0, code="call_limit")
        self.count += 1
        try:
            return self._generate(request)
        except BackendError as exc:
            # First-read can continue after an individual chunk fails. Do not
            # send further chunks when the service has rejected access.
            if type(exc.code) is not str or exc.code not in _PUBLIC_CODES:
                raise BackendError("Adapter failed.", code="adapter_error", attempts=exc.attempts) from None
            if exc.code in _ACCESS_ERRORS:
                self.blocked = exc.code
            raise


def _row(text, columns, item, sources):
    field = item["field"]
    if field not in columns or not item["refs"]:
        raise ExtractionError("output", "invalid_observation")
    evidence = []
    for key in item["refs"]:
        source = sources[key]
        start, end = source["start"], source["end"]
        if not 0 <= start < end <= len(text) or text[start:end] != source["quote"]:
            raise ExtractionError("output", "invalid_evidence")
        roles = [role for role, refs in item["bindings"].items() if key in refs]
        entry = {k: source[k] for k in ("quote", "start", "end", "table", "row", "column") if k in source}
        entry["roles"] = roles or ["support"]
        evidence.append(entry)
    left, right = item["start"], item["end"]
    if not any("value" in e["roles"] and e["start"] <= left < right <= e["end"] for e in evidence):
        raise ExtractionError("output", "invalid_span")
    return {
        "id": item["id"], "field": field,
        "cells": {col: item["value"] if col == field else None for col in columns},
        "subject": item["subject"] or None, "unit": item["unit"] or None,
        "conditions": item["conditions"] or None, "occasion": item["occasion"] or None,
        "scope": item["scope"] or None, "review": "pending",
        "value_span": {"start": left, "end": right, "quote": text[left:right]},
        "evidence": evidence,
    }


def _result(text, prior, draft: Draft, calls, refinements=()):
    audit, plan = prior["audit"], prior["plan"]
    columns = plan["columns"]
    rows = [_row(text, columns, item, draft.evidence) for item in draft.rows]
    links = measurement_links(draft.rows)
    if refinements:
        ids = {row["id"] for row in rows}
        links.update({r["id"]: r["target"] for r in draft.rows
                      if r.get("target") in ids and r["target"] != r["id"]})
    for row in rows:
        if row["id"] in links:
            row["measurement_id"] = links[row["id"]]
    problems = [
        {"chunk": job["chunk_id"], "code": job.get("code", job["status"])}
        for job in audit["jobs"] if "code" in job or job["status"] == "partial_format_error"
    ]
    for job in draft.jobs:
        if any(job.get(key) for key in ("absent", "unexpected", "repeated", "uncited")):
            problems.append({"chunk": job["stage"], "code": "incomplete_heading_review"})
    partial = bool(problems) or prior["status"] not in {"complete", "needs_check"}
    return {
        "schema_version": "1", "engine_version": __version__, "mode": calls.mode,
        "status": "partial" if partial else "needs_review",
        "source_sha256": plan["source_sha256"], "calls": calls.count,
        "columns": columns, "rows": rows,
        "review": {
            "required": True, "first_read": prior["status"], "problems": problems,
            "uncertain_chunks": len(audit["coverage"]["unresolved"]),
            "table_fallbacks": len(audit["table_fallbacks"]),
            "withheld_first_read": len(draft.withheld),
        },
    }


def _check_first_read(jobs):
    """Keep usable partial results, but stop after denial, exhaustion, or total failure."""
    errors = [job["code"] for job in jobs if "code" in job]
    for code in errors:
        if code in _ACCESS_ERRORS or code == "call_limit":
            raise ExtractionError("first_read", code)
    usable = {"observed", "check_empty", "partial_format_error"}
    if errors and not any(job["status"] in usable for job in jobs):
        raise ExtractionError("first_read", errors[0])


def _validate_input(text, max_calls):
    if not isinstance(text, str) or not text.strip():
        raise ExtractionError("input", "empty_text")
    if max_calls is not None and (type(max_calls) is not int or max_calls < 1):
        raise ExtractionError("input", "invalid_limit")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ExtractionError("input", "invalid_unicode") from None


def extract_quality(text: str, task: dict, *, backend, max_calls: int | None = None) -> dict:
    """Read one Markdown document with independent rereading and evidence-backed field checks.

    The provider receives the document and task. The optional call limit covers
    both reading and review. All returned observations still require review.
    """
    return extract_table(
        text, task, backend=backend, max_calls=max_calls,
        refinements=("conditions", "links", "members", "rescue", "events", "purpose"),
    )


def extract_table(text: str, task: dict, *, backend, max_calls: int | None = None, refinements=()) -> dict:
    """Return pending observations. Opt-in refinements share the reading and review budget."""
    _validate_input(text, max_calls)
    try:
        validate_refinements(refinements)
    except ConfigurationError:
        raise ExtractionError("input", "invalid_refinements") from None
    calls = _BudgetedBackend(backend, max_calls)
    stage = "first_read"
    try:
        prior = read_original(text, task, backend=calls, source_name="input.md",
                              table_data_rows=5, output_tokens=16384, max_calls=max_calls)
        _check_first_read(prior["audit"]["jobs"])
        stage = "review"
        draft = build_draft(text, task, prior, backend=calls, refinements=refinements)
        stage = "output"
        return _result(text, prior, draft, calls, refinements)
    except ExtractionError:
        raise
    except FirstReadCallLimitError:
        raise ExtractionError("first_read", "call_limit") from None
    except BackendError as exc:
        raise ExtractionError(stage, exc.code) from None
    except TaskValidationError:
        code = "invalid_task" if stage == "first_read" else "invalid_review"
        raise ExtractionError(stage, code) from None
    except Exception:
        # Keep internal exceptions and any source or provider text out of user-visible errors.
        raise ExtractionError(stage, "internal_error") from None
