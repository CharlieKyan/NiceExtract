"""Discover and independently check descriptions, without changing extraction results."""
from __future__ import annotations

from collections import Counter
import os
import re

from .automatic import AutomaticBackend
from .description_review import (
    build_discovery_request, build_review_request, legacy_claims, parse_discovery, parse_review,
)
from .diagnostics import RunTrace
from .errors import BackendError, ConfigurationError
from .first_read import _estimate, _task, first_read
from .identity import can_ground_fields, grounded_candidate_id
from .models import ExtractionResult, GenerationOptions
from .review_requests import generate_review
from .pipeline import _model_environment, _selected_backend


def _prose(text, plan):
    """Read continuous source slices. Do not infer table relationships from flattened cells."""
    for job in plan["jobs"]:
        if job["chunk_id"].startswith(("table-", "fallback-")):
            continue
        for part in job["body"]:
            start, end = part["start"], part["end"]
            if text[start:end].strip():
                yield {"start": start, "end": end, "parent": job["chunk_id"]}


def _previous(text, task, plan, prior):
    try:
        original = prior["plan"]
        result = ExtractionResult.model_validate(prior["result"])
        if (original["view"] != "descriptions" or original["strategy"] != "original"
                or original.get("table_policy", "native") not in ("native", "separate")
                or original["task_sha256"] != plan["task_sha256"]
                or original["source_sha256"] != plan["source_sha256"]
                or result.source.sha256 != plan["source_sha256"]
                or result.task != task):
            raise ValueError
        for c in result.candidates:
            if (not re.fullmatch("candidate-[0-9a-f]{24}", c.candidate_id)
                    or c.record_type not in task.record_types
                    or (can_ground_fields(c.fields) and c.candidate_id != grounded_candidate_id(
                        plan["source_sha256"], c.record_type, c.fields, c.measurements))):
                raise ValueError
        claims = legacy_claims(text, task, result.candidates)
        if len({c["id"] for c in claims}) != len(claims):
            raise ValueError
        return claims, result.format_status, [item["chunk_id"] for item in result.chunk_failures]
    except (KeyError, TypeError, ValueError):
        raise ConfigurationError("Provide the original descriptions report for this source and task.") from None


def _call(backend, request, receipts, context_tokens, parse):
    item = {"id": request.chunk_id, "attempts": 0, "usage": {}}
    receipts.append(item)
    if _estimate(request.model_dump(mode="json")) + request.generation.max_output_tokens > context_tokens:
        item["error"] = "context_overflow"
        return None
    try:
        response = generate_review(backend, request)
        item.update(attempts=response.attempts, usage=response.usage, model=response.model)
        parsed = parse(response)
    except BackendError as exc:
        if exc.code in {"authentication_error", "permission_denied", "billing_error"}:
            raise
        item.update(error=exc.code, attempts=max(item["attempts"], exc.attempts))
        return None
    item["count"] = len(parsed)
    return parsed


def _execute(text, task, intervals, previous, generation, backend, trace, context_tokens, batch_size):
    receipts, results = [], []
    for i, interval in enumerate(intervals, 1):
        origin = {"start": interval["start"], "end": interval["end"]}
        claims = previous
        if claims is None:
            request = build_discovery_request(text, task, f"discover-{i:04d}", generation, **origin)
            claims = _call(backend, request, receipts, context_tokens,
                           lambda response: parse_discovery(response, request, text, task, **origin))
            if claims is None:
                continue
        trace.write_json(f"pending/{i:04d}.json", claims)
        for offset in range(0, len(claims), batch_size):
            group = claims[offset:offset + batch_size]
            key = f"verify-{i:04d}-{offset // batch_size + 1:04d}"
            request = build_review_request(text, task, group, key, generation, **origin)
            reviewed = _call(backend, request, receipts, context_tokens,
                             lambda response: parse_review(response, request, text, task, group, **origin))
            if reviewed is None:
                reviewed = [{**c, "status": "needs_review", "error": receipts[-1]["error"]} for c in group]
            results.extend(reviewed)
            trace.write_json(f"decisions/{key}.json", reviewed)
    return results, receipts


def review_descriptions(text, task, *, prior=None, backend=None, model=None, env_file=None,
                        base_url=None, api_key_env=None, output_dir=None, check=False,
                        output_tokens=8192, context_tokens=128000, max_chunk_chars=6000,
                        batch_size=8, secrets=(), resolve_from=None):
    """Read original prose, or review prior first_read descriptions. Never write to a dataset.

    In discovery mode the number of review calls depends on the returned claims.
    With prior, each review gets the original document. Overflows remain unresolved.
    With resolve_from, recheck a saved report locally and send only selected doubts.
    """
    if type(batch_size) is not int or batch_size < 1 or type(check) is not bool:
        raise ConfigurationError("Provide a positive batch_size and a boolean check.")
    if backend is not None and any(v is not None for v in (model, env_file, base_url, api_key_env)):
        raise ConfigurationError("Pass either backend or model settings.")
    source = first_read(text, task, view="descriptions", output_tokens=output_tokens,
                        context_tokens=context_tokens, max_chunk_chars=max_chunk_chars, check=True)["plan"]
    task = _task(task)
    previous = None
    if prior is None:
        intervals = list(_prose(text, source))
    else:
        previous, status, failures = _previous(text, task, source, prior)
        intervals = [{"start": 0, "end": len(text)}]
    plan = {"protocol": "description-review-v1", "source_sha256": source["source_sha256"],
            "task_sha256": source["task_sha256"], "intervals": intervals, "batch_size": batch_size,
            "discovery_calls": len(intervals) if previous is None else 0,
            "review_calls": None if previous is None else (len(previous) + batch_size - 1) // batch_size,
            "mode": "discover" if previous is None else "review_prior_prose",
            "excluded_tables": [{"id": j["chunk_id"], "body": j["body"]} for j in source["jobs"]
                                if j["chunk_id"].startswith(("table-", "fallback-"))],
            "context_tokens": context_tokens, "output_tokens": output_tokens}
    if prior is not None:
        plan["prior_status"] = status
        plan["prior_failures"] = failures
    prepared = None
    if resolve_from is not None:
        from .description_followup import prepare_followup
        prepared = prepare_followup(text, task, plan, previous, resolve_from)
    needs_backend = prepared is None or bool(prepared[2])
    if not check and needs_backend and backend is None and not model:
        raise ConfigurationError("Supply a backend or model, or use check=True.")
    trace = RunTrace(output_dir, secrets=secrets)
    trace.add_env_secrets(os.environ, api_key_env)
    try:
        if check:
            trace.checked(plan)
            return {"plan": plan, "status": "checked", "network_calls": 0}
        generation = GenerationOptions(max_output_tokens=output_tokens)
        if backend is None and needs_backend:
            environment = _model_environment(env_file, trace, None, api_key_env, None, None)
            backend, generation = _selected_backend(
                model, environment=environment, env_file_used=env_file is not None,
                api_key=None, api_key_env=api_key_env, base_url=base_url, region=None,
                model_options={"max_attempts": 1}, generation=generation, format_retries=0, trace=trace)
        if isinstance(backend, AutomaticBackend):
            route = backend.routes[backend.preferred_route_id]
            backend = route.backend
            generation = route.generation.model_copy(update={"max_output_tokens": output_tokens})
        trace.add_secrets(getattr(backend, "_api_key", None))
        if getattr(backend, "max_attempts", 1) != 1:
            raise ConfigurationError("Description reading requires a single-attempt backend.")
        trace.write_json("description-plan.json", plan)
        if prepared is not None:
            from .description_followup import followup
            claims, receipts = followup(text, prepared, generation, backend, trace, context_tokens)
        else:
            claims, receipts = _execute(text, task, intervals, previous, generation, backend,
                                        trace, context_tokens, batch_size)
        partial = (any("error" in item and not item.get("recovered") for item in receipts)
                   or bool(plan.get("prior_failures"))
                   or bool(plan.get("discovery_failures"))
                   or plan.get("prior_status", "complete") != "complete")
        report = {"plan": plan, "claims": claims, "jobs": receipts,
                  "attempts": sum(r["attempts"] for r in receipts),
                  "counts": dict(Counter(c["status"] for c in claims)),
                  "status": "partial_execution" if partial else "needs_check",
                  "format_status": "partial_execution" if partial else "complete"}
        if prepared is not None:
            from .description_followup import review_groups
            groups = review_groups(text, claims)
            questions = Counter(item["question"] for g in groups for item in g["items"])
            report.update(review_groups=groups, reading_groups=len(groups), questions=dict(questions))
            trace.write_json("review-groups.json", groups)
        trace.finish(report, review_pending=True)
        return report
    except (Exception, KeyboardInterrupt) as exc:
        trace.fail(exc)
        raise
