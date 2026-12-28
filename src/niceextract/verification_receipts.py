"""Read a received verification reply after interruption, without generating again."""

from .errors import ConfigurationError
from .execution import digest
from .json_validation import load_json
from .models import BackendResponse


def received_responses(checkpoint, jobs):
    """The checked ledger binds the saved reply to the existing request reservation."""
    responses = {}
    directory = checkpoint.parent.resolve()
    last_sequence = sum(len(job["steps"]) for job in jobs)
    for job in jobs:
        for step in job["steps"]:
            if step["status"] != "reserved" or "received_response_hash" not in step:
                continue
            name = f"{job['job_id']}.step-{step['number']:02d}"
            body = (directory / "responses" / (name + ".txt")).resolve()
            metadata = (directory / "responses" / (name + ".meta.json")).resolve()
            try:
                if (step.get("sequence") != last_sequence or job["status"] != "active"
                        or step.get("outcome_unknown") is not False or step.get("request_outcome") != "response_received"):
                    raise ValueError("response reservation")
                if not all(p.is_relative_to(directory) for p in (body, metadata)):
                    raise ValueError("response path")
                raw = load_json(metadata.read_text(encoding="utf-8"))
                # Preserve the model's exact newlines even on Windows.
                response = BackendResponse.model_validate({**raw, "text": body.read_bytes().decode("utf-8")})
                if digest(response.model_dump(mode="json")) != step["received_response_hash"]:
                    raise ValueError("response checksum")
            except (OSError, ValueError, TypeError):
                raise ConfigurationError(
                    "Verification response receipt is damaged or incompatible; no new model request was sent."
                ) from None
            responses[name] = response
    return responses
