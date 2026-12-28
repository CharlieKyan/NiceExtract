"""Explicitly replace one lost response, optionally as disjoint table windows."""

from dataclasses import dataclass
import json
import os
from pathlib import Path

from .errors import ConfigurationError
from .execution import _read_state, digest
from .json_validation import load_json


@dataclass(frozen=True)
class TransportRetry:
    chunk_id: str
    marker: Path
    payload_hash: str
    headers_received: bool
    split: bool
    post_limit: int

    def allows(self, key):
        if self.split:
            return key.startswith(self.chunk_id + ".") and not key.endswith(".coverage")
        return key == self.chunk_id

    def summary(self):
        return {"chunk_id": self.chunk_id, "max_new_model_posts": self.post_limit,
                "strategy": "split_table" if self.split else "same_request",
                "original_request_sha256": self.payload_hash, "headers_received": self.headers_received,
                "new_verification_calls": 0, "duplicate_charge_possible": True}

    def reserve(self):
        reserve_marker(self.marker, self.summary())


def reserve_marker(marker, summary):
    # Another process may start from the same old checkpoint. Claim before
    # dispatch and never remove an uncertain reservation on exit.
    try:
        marker.parent.mkdir(exist_ok=True)
        if marker.parent.resolve() != marker.parent:
            raise ConfigurationError("The transport reservation directory cannot be a link.")
        with marker.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise ConfigurationError("This lost response already has a replacement reservation.") from None
    except OSError:
        raise ConfigurationError("Cannot save the transport reservation beside the original run. No request sent.") from None


def _read(directory, name):
    path = (directory / name).resolve()
    if not path.is_relative_to(directory):
        raise ValueError("transport artifact path")
    return load_json(path.read_text(encoding="utf-8"))


def plan_retry(session, key, backend, generation, table_inputs, *, split=False):
    """Match the original request and transport failure before allowing a new charge."""
    from .execution import _CompatibleBackend, _ResponsesBackend
    from .pipeline import _chunk_request

    if (not isinstance(key, str) or key not in session.leaves() or not session.state.history
            or type(backend) not in (_CompatibleBackend, _ResponsesBackend) or backend.max_attempts != 1
            or session.options.max_model_calls is None):
        raise ConfigurationError("A transport replacement needs --resume, one original chunk ID, "
                                 "a named HTTP backend, max_attempts=1 and an explicit cumulative model-call limit.")
    node = session.state.nodes[key]
    if (node.status != "failed" or node.error_code not in {"timeout", "transport_error"}
            or not node.parallel_unconfirmed or node.calls != 1 or node.parallel_not_sent
            or node.prose_gap or node.table_original_hash or node.format_failures):
        raise ConfigurationError("Select an unresolved first submission with a recorded transport failure.")
    remaining = session.state.max_model_calls - session.state.calls_used
    if remaining < (2 if split else 1):
        raise ConfigurationError("No remaining generation reservation for the selected transport replacement.")
    if split and (key not in table_inputs or node.depth >= session.options.max_split_depth
                  or not session._split_children(session.chunks[key])):
        raise ConfigurationError("The selected table cannot be divided within the saved depth and cell boundaries.")
    request = _chunk_request(session.task, session.chunks[key], generation,
                             session.state.output_protocol, table_inputs.get(key))
    payload_hash = digest(backend.prepare_payload(request))
    try:
        for prior in reversed(session.state.history):
            directory = Path(prior).resolve()
            name = f"http/{key}.attempt-1.transport.json"
            if not (directory / name).is_file():
                continue
            receipt = _read(directory, name)
            original = _read_state(_read(directory, "execution/checkpoint.json"))
            old = original.nodes[key]
            observation = receipt["connection_observation"]
            if (original.fingerprint != session.state.fingerprint or old != node
                    or receipt["diagnostic_status"] != "transport_failure"
                    or receipt["request_outcome"] != "unknown" or receipt["model_post_attempts"] != 1
                    or observation["request_kind"] != "model_post" or observation["body_complete"] is not False
                    or observation["request_status"] != "transport_failure"
                    or digest(_read(directory, f"requests/{key}.request.json")) != payload_hash):
                raise ValueError("transport identity")
            run = directory.parent if directory.name == "diagnostics" else directory
            # Renaming or copying the run beside the original must not turn
            # the same lost response into a second authorization.
            token = digest([original.fingerprint, key, payload_hash, receipt])
            marker = run.parent / ".niceextract-recovery" / (token + ".json")
            if marker.parent.resolve() != marker.parent:
                raise ConfigurationError("The transport reservation directory cannot be a link.")
            if marker.exists() or marker.is_symlink():
                raise ConfigurationError("This lost response already has a replacement reservation.")
            return TransportRetry(key, marker, payload_hash, observation["headers_received"] is True,
                                  split, remaining if split else 1)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    raise ConfigurationError("Cannot verify the original transport failure and identical request. No replacement sent.")
