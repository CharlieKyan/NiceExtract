"""Shared requests and reference identities for independent evidence checks."""
import json

from .errors import BackendError, InvalidResponseError, NiceExtractError
from .first_read import _estimate
from .json_validation import digest, load_json
from .models import BackendResponse, ExtractionRequest
from .parallel_runtime import generate


def generate_review(backend, request):
    try:
        return BackendResponse.model_validate(generate(backend, request))
    except NiceExtractError:
        raise
    except Exception:
        raise BackendError("Review adapter failed.", code="adapter_error") from None


def prepare_review(key, data, generation, schema, instruction):
    """Build and size the exact request without registering a job or contacting the backend."""
    req = ExtractionRequest(chunk_id=key, generation=generation, output_schema=schema.model_json_schema(),
                            messages=[{"role": "system", "content": instruction},
                                      {"role": "user", "content": json.dumps(data, ensure_ascii=False)}])
    wire = req.model_dump(mode="json")
    return req, wire, _estimate(wire)


def review_request(key, data, generation, backend, trace, budget, jobs, schema, instruction):
    """One size-checked, traced review. Reject partial output before applying decisions."""
    req, wire, estimate = prepare_review(key, data, generation, schema, instruction)
    job = {"stage": key, "request_sha256": digest(wire), "estimated_input": estimate}
    if key.endswith("-id") and jobs and jobs[-1]["stage"] == key.removesuffix("-id"):
        jobs[-1].update(id_error=True, retry_stage=key)
        job["retry_of"] = jobs[-1]["stage"]
    jobs.append(job)
    if job["estimated_input"] + generation.max_output_tokens > budget:
        raise InvalidResponseError("Evidence exceeds the context budget. Nothing truncated.", code="context_overflow",
                                   attempts=0)
    trace.write_json(f"inputs/{key}.json", wire)
    if backend is None:
        return None
    reply: BackendResponse = generate_review(backend, req)
    job.update(attempts=reply.attempts, usage=reply.usage, model=reply.model)
    trace.write_json(f"responses/{key}.json", reply.model_dump(mode="json"))
    if reply.finish_reason not in (None, "stop", "completed") or reply.attempts != 1:
        raise InvalidResponseError("Incomplete linking response. No proposals applied.")
    try:
        decoded = load_json(reply.text)
        json.dumps(decoded, ensure_ascii=False).encode("utf-8")
        return schema.model_validate(decoded)
    except (ValueError, RecursionError):
        job["format_error"] = True
        raise InvalidResponseError("Invalid linking response. No proposals applied.") from None


def header_aliases(refs):
    """Compare immutable cell identity, never role-specific certainty or equal text alone."""
    groups = {}
    keys = ("table", "ref", "row", "column", "rowspan", "colspan", "start", "end", "quote")
    aliases = {}
    for key, item in refs.items():
        if item.get("kind") != "cell" or not all(k in item for k in keys):
            continue
        identity = tuple(item[k] for k in keys)
        aliases[key] = groups.setdefault(identity, key)
    return aliases
