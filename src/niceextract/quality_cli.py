"""Generate a single reviewable draft through the quality-first bridge."""

import json
import os
from pathlib import Path

import httpx

from .automatic import AutomaticBackend
from .errors import ConfigurationError
from .first_read import first_read
from .pipeline import _model_environment, _selected_backend, load_task


def add_parser(commands):
    parser = commands.add_parser("quality", help="Extract a pending draft with independent rereading and field checks")
    parser.add_argument("--input", type=Path, required=True, help="One UTF-8 Markdown file")
    parser.add_argument("--task", type=Path, required=True, help="Confirmed JSON task")
    parser.add_argument("--output", type=Path, required=True, help="New draft JSON file, never overwritten")
    parser.add_argument("--model-id", help="Live model preset or model name with --base-url. Sends the paper and task")
    parser.add_argument("--base-url")
    parser.add_argument("--api-key-env", help="Environment variable name for the API key")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--max-calls", type=int, help="Positive model call limit including rereading and review")
    parser.add_argument("--check", action="store_true", help="Validate offline and count first-pass calls without writing")


def _require_https(address):
    try:
        url = httpx.URL(address)
    except (httpx.InvalidURL, ValueError):
        raise ConfigurationError("Quality extraction requires a valid HTTPS base URL.") from None
    if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
        raise ConfigurationError("Use an HTTPS base URL without credentials, query or fragment.")


def _backend(args, trace):
    environment = _model_environment(args.env_file, trace, None, args.api_key_env, None, None)
    backend, _ = _selected_backend(
        args.model_id, environment=environment, env_file_used=args.env_file is not None, api_key=None,
        api_key_env=args.api_key_env, base_url=args.base_url, region=None, model_options={"max_attempts": 1},
        generation=None, format_retries=0, trace=trace,
    )
    # Freeze the same single-attempt route as first-read for the entire review.
    if isinstance(backend, AutomaticBackend):
        backend = backend.routes[backend.preferred_route_id].backend
    _require_https(backend.base_url)
    return backend


def _write_draft(args, text, task, backend, trace):
    from .bridge import ExtractionError, extract_quality

    # Reserve the destination before spending any calls, including in concurrent runs.
    args.output.parent.mkdir(parents=True, exist_ok=True)
    stream = args.output.open("x", encoding="utf-8", newline="\n")
    reservation = os.fstat(stream.fileno())
    try:
        with stream:
            try:
                draft = extract_quality(text, task, backend=backend, max_calls=args.max_calls)
            except ExtractionError as exc:
                raise ConfigurationError(f"Quality extraction failed at {exc.stage}/{exc.code}.") from None
            if trace._mask(draft) != draft:
                # Replacing text in evidence would invalidate the source offsets.
                raise ConfigurationError("Draft contains a configured credential. Output withheld.")
            json.dump(draft, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
    except (Exception, KeyboardInterrupt):
        if args.output.exists() and os.path.samestat(reservation, args.output.lstat()):
            args.output.unlink()
        raise
    return draft


def run(args, trace):
    if not args.check and not args.model_id:
        raise ConfigurationError("Supply --model-id for live quality extraction or --check for offline planning.")
    if args.max_calls is not None and args.max_calls < 1:
        raise ConfigurationError("--max-calls must be positive.")
    if args.base_url is not None:
        _require_https(args.base_url)
    if args.output.exists() or args.output.is_symlink():
        raise ConfigurationError("Output already exists. Choose a new --output file.")
    if not args.input.is_file() or args.input.suffix.lower() not in (".md", ".markdown"):
        raise ConfigurationError("Supply one original Markdown file.")
    text = args.input.read_bytes().decode("utf-8-sig")
    task = load_task(args.task)
    if args.check:
        plan = first_read(text, task, check=True, table_data_rows=5, output_tokens=16384)["plan"]
        if args.max_calls is not None and plan["planned_calls"] > args.max_calls:
            raise ConfigurationError("The first read alone exceeds --max-calls. No requests sent.")
        print(json.dumps({"status": "checked", "network_calls": 0, "first_read_calls": plan["planned_calls"]}))
        return 0

    backend = _backend(args, trace)
    draft = _write_draft(args, text, task, backend, trace)
    print(json.dumps({"status": draft["status"], "rows": len(draft["rows"]),
                      "calls": draft["calls"], "review": "pending"}))
    return 3 if draft["status"] == "partial" else 0
