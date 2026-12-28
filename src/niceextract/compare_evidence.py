"""Paired direct-read comparisons. This entry point never changes an accepted dataset."""
from collections import defaultdict
import os

from .automatic import AutomaticBackend
from .diagnostics import RunTrace
from .errors import ConfigurationError
from .evidence_links import associate
from .models import GenerationOptions
from .observation_draft import (REFINEMENTS, independent_rows, prepare_evidence, refine_rows,
                                review_rows, structure_rows, validate_refinements, withheld_ids)
from .observation_ledger import observation_trace
from .observation_review import make_review_requester
from .pipeline import _model_environment, _selected_backend


def _combine(rows, additions, decisions):
    """Preserve the input. Contradictory additions must not silently choose one value."""
    grouped = defaultdict(list)
    statuses = {d["id"]: d for d in decisions}
    held = {d["fact"] for d in decisions if d["status"] == "field_conflict"}
    for row in rows:
        supporting = row.get("basis_ids")
        if supporting and len(set(supporting).difference(held)) < 2:
            held.add(row["id"])
    for item in additions:
        if item["id"] in held or item["target"] in held:
            statuses[item["link"]]["status"] = "conflicting_basis"
            continue
        key = (item["subject"], item["occasion"], item["field"], item["target"])
        grouped[key].append(item)
    accepted = []
    for entries in grouped.values():
        if len({(r["value"], r["unit"]) for r in entries}) != 1:
            for r in entries:
                statuses[r["link"]]["status"] = "conflicting_links"
            continue
        first, *duplicates = entries
        for row in duplicates:
            statuses[row["link"]]["status"] = "corroboration"
            first = {**first, "refs": list(dict.fromkeys(first["refs"] + row["refs"]))}
        accepted.append(first)
    # A group-level statement remains in the source ledger. Keep its
    # projection too: an explicit subset does not establish full coverage.
    kept = []
    for row in rows:
        if row["id"] in held:
            continue
        if "basis_ids" in row:
            row = {**row, "basis_ids": [key for key in row["basis_ids"] if key not in held]}
        kept.append(row)
    return kept + accepted


def compare_evidence(text, task, prior, *, backend=None, model=None, env_file=None, base_url=None,
                     api_key_env=None, check=False, output_dir=None, secrets=(),
                     context_tokens=128000, output_tokens=16384, review_observations=False, reread=False,
                     recover_evidence=None, refinements=()):
    """Compare original direct projections, scoped table checks and joins on identical evidence.

    Defaults to local A0/A1/B. Provide a model or backend for C. In check mode
    only the first request is planned; a challenge depends on actual proposals.
    Arms contain research projections, never approvals of historical candidates.
    review_observations enables a first-read ledger and targeted verification.
    Only reread=True sends additional source passages beyond the existing evidence.
    Optional recovery reuses exact locations; context also seeks missing citations.
    Coverage additionally checks missing relationships, attributes and points.
    Grounded reads the original evidence before showing the task or proposed additions.
    Reconciled additionally checks disputed links and source selections without replacing prior rows.
    Refinements place the revised observations in D. Explicit batch_coverage
    changes packet scheduling within C, so compare that variant to a separate unbatched control.
    """
    if type(check) is not bool or any(type(n) is not int or n < 1 for n in (context_tokens, output_tokens)):
        raise ConfigurationError("Invalid check flag or linking budget.")
    if (backend is not None or not model) and any(v is not None for v in (env_file, base_url, api_key_env)):
        raise ConfigurationError("Provider settings require an explicit model and no custom backend.")
    if backend is not None and model:
        raise ConfigurationError("Supply a model or an adapter, not both.")
    if (type(review_observations) is not bool or type(reread) is not bool
            or (reread and (not review_observations or not (check or model or backend is not None)))):
        raise ConfigurationError("Rereading requires observation review and a model, adapter or check mode.")
    if recover_evidence is not None and (not reread or recover_evidence not in
                                         ("reuse", "context", "coverage", "grounded", "reconciled")):
        raise ConfigurationError("Evidence recovery requires rereading and a valid recovery mode.")
    validate_refinements(refinements, recover_evidence)
    frozen, passages = prepare_evidence(text, task, prior, restore=review_observations, reread=reread)
    trace = RunTrace(output_dir, secrets=secrets)
    trace.add_env_secrets(os.environ, api_key_env)
    try:
        generation = GenerationOptions(max_output_tokens=output_tokens, temperature=0)
        if model and not check:
            env = _model_environment(env_file, trace, None, api_key_env, None, None)
            backend, generation = _selected_backend(
                model, environment=env, env_file_used=env_file is not None, api_key=None, api_key_env=api_key_env,
                base_url=base_url, region=None, model_options={"max_attempts": 1},
                generation=generation, format_retries=0, trace=trace)
        if isinstance(backend, AutomaticBackend) and not check:
            route = backend.routes[backend.preferred_route_id]
            backend = route.backend
            generation = route.generation.model_copy(update={"max_output_tokens": output_tokens})
        if not check and getattr(backend, "max_attempts", 1) != 1:
            raise ConfigurationError("Use a single-attempt backend for evidence comparison.")
        trace.add_secrets(getattr(backend, "_api_key", None))
        trace.write_json("frozen.json", frozen)
        direct = independent_rows(frozen, local_panels=False)
        local = independent_rows(frozen, local_panels=True)
        structured = structure_rows(local, frozen["evidence"])
        jobs, decisions = [], []
        draft = None
        if review_observations and (check or backend is not None):
            jobs, decisions, draft = review_rows(
                text, frozen, structured, passages, backend=None if check else backend, trace=trace,
                generation=generation, context_tokens=context_tokens, recovery=recover_evidence,
                compact="batch_coverage" in refinements)
        elif check or backend is not None:
            eligible = {row["id"]: row for row in structured}
            jobs, decisions, additions = associate(frozen, eligible, generation, None if check else backend,
                                                   trace, context_tokens)
            if not check:
                draft = _combine(structured, additions, decisions)

        # Historical group names belong only to the comparison wire format.
        arms = {"A0": direct, "A1": local, "B": structured}
        if not check and draft is not None:
            arms["C"] = draft
            if refinements:
                ask = make_review_requester(generation, backend, trace, context_tokens, jobs, retry_format=True)
                arms["D"] = refine_rows(refinements, task, frozen, draft, decisions, text, passages, ask)
        summary = {"counts": {k: len(v) for k, v in arms.items()}, "frozen_sha256": frozen["sha256"],
                   "invocations": sum(j.get("attempts", 0) for j in jobs), "jobs": jobs,
                   "semantic_status": "model_proposed" if "C" in arms else "not_run"}
        if recover_evidence:
            summary["recover_evidence"] = recover_evidence
        if refinements:
            summary["refinements"] = list(refinements)
        if check:
            trace.checked(summary)
            return summary
        final_rows = structured if draft is None else draft
        included = {row["id"] for row in final_rows}
        withheld = withheld_ids(frozen, final_rows)
        conflicts = [row["id"] for row in structured if row["id"] not in included]
        report = {**summary, "protocol": "direct-comparison-v1", "status": "research_only",
                  "evidence": frozen["evidence"], "coverage": frozen["coverage"], "withheld": withheld,
                  "field_conflicts": conflicts, "facts": frozen["facts"], "decisions": decisions, "arms": arms}
        if review_observations:
            report["observations"] = frozen["observations"]
            report["reread"] = reread
            if refinements:
                report["observation_trace"] = observation_trace(report, "D")
        trace.finish(report, review_pending=True)
        return report
    except (Exception, KeyboardInterrupt) as exc:
        trace.fail(exc)
        raise
