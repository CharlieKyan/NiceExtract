"""Command line extraction and explicitly labelled offline replay examples."""

from __future__ import annotations

import argparse
import getpass
import json
import re
import os
import sys
import threading
import warnings
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from . import __version__, extract, load_task
from .backends import OpenAICompatibleBackend, ReplayBackend
from .responses_backend import DeepSeekResponsesBackend
from .capabilities import check_structured_output
from .config import load_profile, resolve_backend_config
from .d1_examples import d1_example_names, load_d1_example
from .diagnostics import RunTrace
from .envconfig import connection_env_prefix, load_env_file
from .errors import NiceExtractError, ConfigurationError, InvalidResponseError
from .execution import _read_state, check_resume_paths, digest, prepare_execution
from .models import ExecutionOptions, ExtractionResult, TaskSpec
from .documents import Document
from .structure import build_structure
from .contextual_chunking import coverage_report
from .storage import _reject_constant, _unique_object
from .providers import available_models, resolve_model_config, resolve_model_credentials
from .progress import ConsoleProgress
from .reporting import render_markdown_report
from .run_output import prepare_run_directory, save_run_result
from .registry import BackendRegistry, default_registry
from .automatic import AutomaticBackend, ModelConnection, build_automatic_backend
from .task_input import task_summary
from .output_names import article_names, article_title, batch_name, main_table, table_names, task_file_label


def _output_token_limit(value: str) -> int | str:
    if value == "provider":
        return value
    try:
        limit = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Use a positive integer or 'provider' for the service default.") from None
    if limit <= 0:
        raise argparse.ArgumentTypeError("Use a positive integer or 'provider' for the service default.")
    return limit


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="niceextract",
        description="Schema-driven extraction with source-linked evidence (early prototype).",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    from . import first_read_cli, quality_cli, task_chat
    task_chat.add_parser(commands)
    first_read_cli.add_parser(commands)
    quality_cli.add_parser(commands)
    commands.add_parser("models", help="List built-in model selectors without network access or credentials")
    field_task = commands.add_parser("prepare-task", help="Prepare shared field types once for a batch of papers")
    field_task.add_argument("--task", required=True, type=Path)
    field_task.add_argument("--joint", action="store_true", help="Draft row rules from a joint project without opening papers")
    regrade = commands.add_parser("regrade-dataset", help="Offline graded export from an archived dataset")
    regrade.add_argument("--project", type=Path, required=True)
    regrade.add_argument("--table", required=True)
    regrade.add_argument("--input", type=Path, required=True)
    regrade.add_argument("--dataset", type=Path, required=True)
    regrade.add_argument("--output-dir", type=Path, required=True)
    field_task.add_argument("--model-id", help="Provider:model selector to interpret any undeclared fields")
    field_task.add_argument("--env-file", type=Path)
    field_task.add_argument("--output-dir", type=Path, required=True, help="New directory for task.json and model receipts")

    assemble = commands.add_parser("assemble-dataset", help="Build a dataset offline from a frozen run")
    assemble.add_argument("--input", required=True, type=Path, help="Original UTF-8 text or Markdown")
    assemble.add_argument("--run-dir", required=True, type=Path, help="Run containing result.json and analysis/analysis.json")
    assemble.add_argument("--output-dir", required=True, type=Path, help="New directory for the dataset")
    assemble.add_argument("--result", type=Path, help="Override the result.json path")
    assemble.add_argument("--analysis", type=Path, help="Override the analysis.json path")
    assemble.add_argument("--reading-review", type=Path, help="Apply saved source-grounded reading decisions to the frozen observations")
    assemble.add_argument("--organize-subjects", action="store_true", help="Organize a historical run into concrete-subject rows")
    assemble.add_argument("--subject-decisions", type=Path, help="Optional JSON list of source-bound identity decisions")
    assemble.add_argument("--raw-only", action="store_true", help="Explicitly assemble from raw candidates without analysis")
    assemble.add_argument("--dataset-config", type=Path, help="JSON with row subject, identity options and field policies")

    query = commands.add_parser("query-dataset", help="Browse a subject and its evidenced descendants offline")
    query.add_argument("--dataset", type=Path, required=True, help="dataset.json or its directory")
    query.add_argument("--subject", required=True, help="Subject label or ID")
    query.add_argument("--field", help="Optional extracted field")
    query.add_argument("--self-only", action="store_true", help="Only observations directly about this subject")
    query.add_argument("--output", type=Path, help="Save the selection to a new UTF-8 CSV file")

    supplement = commands.add_parser("supplement-dataset", help="Check unresolved evidence with an explicit cumulative model budget")
    supplement.add_argument("--input", required=True, type=Path)
    supplement.add_argument("--run-dir", required=True, type=Path)
    supplement.add_argument("--dataset-config", type=Path)
    supplement.add_argument("--raw-only", action="store_true", help="Review a dataset built without a saved analysis")
    supplement.add_argument("--ledger", required=True, type=Path, help="Dedicated .sqlite ledger for this review")
    supplement.add_argument("--max-calls", type=int, required=True, help="Cumulative generation limit, including previous attempts")
    supplement.add_argument("--model-id", help="Built-in provider:model preset; required with a positive budget")
    supplement.add_argument("--env-file", type=Path, help="Explicit credentials file")
    supplement.add_argument("--statements-out", type=Path, help="Review qualitative findings and write a new source-bound reading-review JSON")

    jev = commands.add_parser("review-dataset", help="Score every pending observation using local Intern-Decision-4B and write a new final table")
    jev.add_argument("--input", required=True, type=Path, help="Original UTF-8 source")
    jev.add_argument("--dataset", required=True, type=Path, help="Frozen dataset.json or its directory")
    jev.add_argument("--checkpoint", type=Path, help="Trusted local model directory with inference.py (or NICEEXTRACT_JEV_CHECKPOINT)")
    jev.add_argument("--output-dir", required=True, type=Path, help="Fresh final dataset directory outside the baseline")
    jev.add_argument("--ledger", type=Path, help="Reusable local .sqlite ledger; defaults to a sibling of the output")
    jev.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    jev.add_argument("--jev-trial-axis", action="append", default=[],
                     choices=("direct_owner", "row_subject", "field_fit", "same_measurement", "shared_scope"),
                     help="Include this axis in the experimental decisions report of a formal dataset")

    review = commands.add_parser("export-review", help="Export compact expert review rows from an existing result; no model calls")
    review.add_argument("--input", type=Path, required=True, help="Saved result.json or its run directory")
    review.add_argument("--output-dir", type=Path, help="New empty directory outside the original run; default: a new sibling")

    prepare = commands.add_parser("prepare-decisions", help="Prepare offline decision materials from a successful checkpointed run")
    prepare.add_argument("--run", type=Path, required=True, help="Successful run directory or its diagnostics directory")
    prepare.add_argument("--output", type=Path, help="New output directory; default: a new sibling of the run")
    check = commands.add_parser("check-decisions", help="Validate simulated decision suggestions without applying them")
    check.add_argument("--bundle", type=Path, required=True, help="decision-input.json prepared offline")
    check.add_argument("--responses", type=Path, required=True, help="JSON envelope with bundle_id and results")
    check.add_argument("--output", type=Path, help="New output directory; default: a new sibling of the bundle directory")

    demo = commands.add_parser("demo", help="Replay bundled synthetic responses without a model or API key")
    demo.add_argument("--example", choices=("ccus", "procurement", "all"), default="all")
    demo.add_argument("--output", type=Path, help="Write JSON here instead of printing it")

    d1 = commands.add_parser(
        "d1", help="Replay synthetic manual expected examples; no real expert validation",
    )
    d1.add_argument("--example", choices=(*d1_example_names(), "all"), default="all")
    d1.add_argument("--output", type=Path, help="Write archive JSON here instead of printing it")

    live = commands.add_parser("extract", help="Extract UTF-8 text or Markdown using a configured model")
    live.add_argument("--input", type=Path, action="append", help="PDF, UTF-8 .txt/.md, or a directory; repeat for several inputs")
    live.add_argument("--project", type=Path, help="Run the documents and individual budgets in a project JSON file")
    live.add_argument("--passes", type=int, default=1, metavar="N",
                      help="Maximum reading rounds including the initial extraction (default: 1)")
    live.add_argument("--pass-calls", type=int, metavar="N",
                      help="Maximum additional requests per rereading round; 0 only rebuilds the final table")
    live.add_argument("--pass-read-timeout", type=float, metavar="SECONDS",
                      help="HTTP read timeout for supplemental rounds only (default: inherit extraction timeout)")
    live.add_argument("--pass-mode", choices=("adaptive", "discovery", "statements"),
                      help="Review source gaps (default), all prose windows, or qualitative findings")
    live.add_argument("--final-dataset-config", type=Path,
                      help="Row options for the final research table after all requested rounds")
    live.add_argument("--recursive", action="store_true", help="Include source files in subdirectories")
    live.add_argument("--mineru-executable", type=Path, help="MinerU 3.4.4 executable in the PDF environment")
    live.add_argument("--pdf-backend", choices=("pipeline", "hybrid-engine", "auto"), default="pipeline",
                      help="Use the CPU pipeline by default; select hybrid-engine for GPU parsing")
    live.add_argument("--ocr-language", default="ch", help="MinerU OCR language")
    live.add_argument("--pdf-method", choices=("auto", "ocr", "txt"), default="auto")
    live.add_argument("--table-name", help="Table label in output directory names (one task)")
    live.add_argument("--task", type=Path, action="append",
                      help="Task JSON (field list or TaskSpec); repeat to run each target table on every input")
    live.add_argument("--max-concurrency", type=int,
                      help="Maximum simultaneous model requests across all inputs, tasks and chunks (default: single 1, multiple 4)")
    live.add_argument("--output", type=Path, help="Destination JSON; omitted: new outputs/<run>/ beside input (a sibling of inputs/ when applicable), with report and diagnostics")
    live.add_argument("--output-dir", type=Path,
                      help="Exact new or empty run directory for result.json, report.md and diagnostics; cannot combine with --output, --report or --log-dir")
    live.add_argument("--report", type=Path, help="Also write a readable Markdown review of candidates and evidence")
    live.add_argument("--base-url", help="OpenAI-compatible API base URL, or NICEEXTRACT_BASE_URL")
    live.add_argument("--model", help="Model name, or NICEEXTRACT_MODEL")
    live.add_argument("--model-id", help="Select a built-in provider:model preset; see 'niceextract models'")
    live.add_argument("--region", help="Region for --model-id (Qwen: beijing; other regions use a profile)")
    live.add_argument("--config", type=Path, help="TOML file containing named backend profiles")
    live.add_argument("--profile", help="Profile name in --config; explicit CLI values override it")
    live.add_argument("--adapter", help="Registered backend name (default: openai-compatible)")
    live.add_argument("--api-key-env", help="Environment variable containing the API key (default: NICEEXTRACT_API_KEY)")
    live.add_argument("--fallback-base-url", help="Optional explicitly chosen backup API address")
    live.add_argument("--fallback-model", help="Optional backup model's raw name")
    live.add_argument("--fallback-api-key-env", help="Environment variable holding the backup's own key")
    live.add_argument("--timeout", type=float, help="Override all HTTP phase timeouts, 0 < seconds <= 600 (defaults: connect 15, read 180, write 30, pool 15)")
    live.add_argument("--read-timeout", type=float, help="Override only the HTTP read timeout, 0 < seconds <= 600")
    live.add_argument("--tls-mode", choices=("auto", "1.2", "auto_fallback", "tls12_fallback"), help="Connection policy (default: tls12_fallback, TLS 1.2 first with a bounded automatic negotiation fallback)")
    live.add_argument("--max-attempts", type=int, help="Maximum HTTP attempts per generation (default: 1; uncertain request outcomes are never automatically retried)")
    live.add_argument("--temperature", type=float, help="Sampling temperature (presets: 0; profiles/legacy: provider default)")
    live.add_argument("--max-output-tokens", type=_output_token_limit, metavar="N|provider",
                      help="Positive output token ceiling, or 'provider' to omit it from the request (not unlimited). Default: presets 8192; profiles/legacy provider default")
    live.add_argument("--env-file", type=Path, help="Explicit KEY=value configuration file; existing environment takes precedence")
    live.add_argument("--log-dir", type=Path, help="Empty directory for source, prompts, responses and diagnostic events")
    live.add_argument(
        "--structured-output", choices=("auto", "off", "json_object", "json_schema"),
        help="Output mode (explicit address/model: automatic; presets/profiles retain fixed settings)",
    )
    live.add_argument(
        "--format-retries", type=int, choices=(0, 1),
        help="Allow one format regeneration per prose chunk and verification job within existing budgets (default: 0); old failed analysis jobs also require --retry-analysis-job",
    )
    live.add_argument("--progress", choices=("normal", "quiet", "verbose"), default="normal",
                      help="Terminal detail level (default: normal); raw text stays in diagnostic files")
    live.add_argument("--check", action="store_true", help="Validate local configuration/task and show the chunk plan; no model/network calls")
    live.add_argument("--chunking", choices=("adaptive", "fixed"), default="adaptive",
                      help="Output-complexity planning (default: adaptive); fixed retains the character target")
    live.add_argument("--max-chunk-chars", type=int, default=6000, help="Initial chunk character target (default: 6000; atomic table rows may exceed it)")
    live.add_argument("--context", choices=("none", "structure", "neighbors"),
                      help="New observation tasks include adjacent paragraphs; resume keeps the saved context policy")
    live.add_argument("--tables", choices=("auto", "text"), default="auto",
                      help="auto reads valid grids by cell and keeps damaged-table text for review; text reads the whole document as prose")
    live.add_argument("--neighbor-chars", type=int, help="Maximum characters per neighboring paragraph side (default: 500)")
    live.add_argument("--mineru-content-list", type=Path, help="Optional MinerU content_list JSON mapped to the unchanged input")
    live.add_argument("--structure-hints", type=Path, help="Optional JSON table header_rows/row_header_columns hints")
    live.add_argument("--max-model-calls", type=int, help="Generation-call budget per input/task, including retries and prior resumed calls (default: 3 x initial planned chunks)")
    live.add_argument("--share-recovery-budget", action="store_true",
                      help="Fresh runs with --table-subject and explicit --max-model-calls only. "
                      "Allow primary work displaced by a truncation split or format retry to draw on other stages without "
                      "increasing the per-document total. Reserve up to one full verification job.")
    live.add_argument("--max-split-depth", type=int, default=3, help="Maximum subdivision depth for truncation or two verified prose JSON syntax errors (default: 3; 0 disables subdivision)")
    live.add_argument("--resume", type=Path, help="Previous run directory, diagnostics directory or execution/checkpoint.json; saves a new run")
    live.add_argument("--recover-format-from", type=Path, help="Revalidate both saved prose attempts from an exhausted legacy format failure in a fresh run; their calls count against the total budget")
    live.add_argument("--retry-prose-syntax", action="store_true",
                      help="Require a verified double JSON syntax failure on resume. Ordinary source-v2 runs and resumes already split eligible prose automatically.")
    live.add_argument("--retry-tables", action="store_true", help="With --resume, explicitly retry quarantined table responses once within the cumulative budget; never retry unknown outcomes")
    live.add_argument("--retry-unsent", action="store_true",
                      help="Reconnect once before sending. With --resume, also recover verified unsent "
                           "verification and supplemental work. Never resend a lost reply.")
    recovery = live.add_mutually_exclusive_group()
    recovery.add_argument("--retry-unknown-chunk", metavar="ID",
                          help="With --resume, authorize one potentially duplicate charge for this lost response only. "
                               "Other work stays pending. Use --check first.")
    recovery.add_argument("--split-unknown-table", metavar="ID",
                          help="With --resume, explicitly replace a lost table response with smaller requests "
                               "within the remaining budget. The original request may have been billed.")
    live.add_argument("--table-subject", help="Enable extra document-level identity/binding analysis; describe what one output table row represents")
    live.add_argument("--row-relation-evidence", action="store_true", default=None,
                      help="Select the earlier evidence-v1 wire format for source-cited row links")
    live.add_argument("--observation-protocol", choices=("source-v2", "source-v1", "legacy"),
                      help="New field-list tasks use source-v2; earlier saved protocols can be selected explicitly")
    live.add_argument("--dataset-config", type=Path,
                      help="JSON for offline assembly of a simple task; adds no model calls")
    live.add_argument("--max-analysis-calls", type=int, default=12,
                      help="Separate cumulative analysis generation budget (default: 12), in addition to extraction's --max-model-calls")
    live.add_argument("--analysis-max-steps", type=int, default=4,
                      help="Maximum model steps per verification job, including search/read decisions (default: 4)")
    live.add_argument("--analysis-input-budget", type=int, default=48000,
                      help="Maximum serialized analysis request UTF-8 bytes, not tokens (default: 48000); source is read on demand")
    live.add_argument("--analysis-resume", type=Path,
                      help="Prior analysis checkpoint; normally inferred from --resume; unknown requests are not resent")
    live.add_argument("--retry-analysis-job", action="append", dest="retry_analysis_jobs",
                      help="With --resume and --format-retries 1, explicitly regenerate one eligible failed verification job; prior calls remain spent")
    return parser


def _export_review(args: argparse.Namespace) -> int:
    from .expert_review import save_expert_review

    source = args.input.resolve()
    if source.is_dir():
        source = source / "result.json"
    try:
        payload = json.loads(source.read_bytes().decode("utf-8-sig"),
                             object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        result = ExtractionResult.model_validate(payload)
        if result.run.routes:
            from .automatic_provenance import validate_automatic_provenance
            validate_automatic_provenance(result)
    except (OSError, ValueError, TypeError):
        raise ConfigurationError("Could not read a supported, valid extraction result; no review was exported.") from None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
    target = (args.output_dir or source.parent.with_name(source.parent.name + "-review-" + stamp)).resolve()
    if target.is_relative_to(source.parent) or source.parent.is_relative_to(target):
        raise ConfigurationError("Review output must be outside the original run; choose a new sibling directory.")
    directory = prepare_run_directory(target)
    save_expert_review(result, directory, source_result=str(source))
    print(f"Wrote {directory / 'review.json'}")
    print(f"Wrote {directory / 'review.md'}")
    print(f"Start with {directory / 'annotation.md'} or {directory / 'annotation.json'}")
    print("Offline display only; observations were not merged, corrected or accepted.")
    return 0


def _demo(example: str) -> dict:
    resources = files("niceextract").joinpath("examples")
    task = TaskSpec.model_validate_json(resources.joinpath(f"{example}.task.json").read_text(encoding="utf-8"))
    extension = "txt" if example == "ccus" else "md"
    source_name = f"{example}.{extension}"
    text = resources.joinpath(source_name).read_bytes().decode("utf-8")
    response = json.loads(resources.joinpath(f"{example}.response.json").read_text(encoding="utf-8"))
    # These published demo responses use the historical prose protocol.
    result = extract(text, task, backend=ReplayBackend([response]), source_name=source_name, table_mode="text")
    return result.model_dump(mode="json")


def _write(payload: dict, output: Path | None, *, announce: bool = True) -> None:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if output is None:
        print(serialized, end="")
    else:
        output.write_bytes(serialized.encode("utf-8"))
        if announce:
            print(f"Wrote {output}", file=sys.stderr)


def _default_outputs(args: argparse.Namespace, naming_trace: RunTrace) -> Path | None:
    if args.output_dir is not None:
        if any(value is not None for value in (args.output, args.report, args.log_dir)):
            raise ConfigurationError("--output-dir cannot be combined with --output, --report or --log-dir.")
        directory = args.output_dir.resolve()
        args.output = directory / "result.json"
        args.report = directory / "report.md"
        args.log_dir = directory / "diagnostics"
        return directory
    if args.output is not None:
        return
    source_directory = args.input.resolve().parent
    root = source_directory.parent if source_directory.name.casefold() == "inputs" else source_directory
    parent = root / "outputs"
    label = naming_trace._mask_text(args.table_name or task_file_label(args.task))
    directory = parent / batch_name([label], article=naming_trace._mask_text(article_title(args.input)),
                                    parent=parent)
    args.output = directory / "result.json"
    if args.report is None:
        args.report = directory / "report.md"
    if args.log_dir is None:
        args.log_dir = directory / "diagnostics"
    return directory


def _check_output_paths(args: argparse.Namespace, *, require_parents: bool = True) -> None:
    """Reject accidental input overwrites and unwritable layouts before model calls."""
    outputs = [args.output.resolve()]
    if args.report is not None:
        outputs.append(args.report.resolve())
    if len(set(outputs)) != len(outputs):
        raise ConfigurationError("--output and --report must use different files.")
    protected = {args.input.resolve(), args.task.resolve()}
    if args.env_file is not None:
        protected.add(args.env_file.resolve())
    if args.config is not None:
        protected.add(args.config.resolve())
    for name in ("mineru_content_list", "structure_hints", "dataset_config", "final_dataset_config"):
        path = getattr(args, name, None)
        if path is not None:
            protected.add(path.resolve())
    for target in outputs:
        if target in protected:
            raise ConfigurationError("Output files must differ from the input, task, environment and configuration files.")
        if args.log_dir is not None and target.is_relative_to(args.log_dir.resolve()):
            label = "Output" if target == args.output.resolve() else "Report"
            raise ConfigurationError(f"{label} must be outside --log-dir; diagnostics writes its own result.json.")
        if args.log_dir is not None and args.log_dir.resolve().is_relative_to(target):
            raise ConfigurationError("Output files cannot be parent directories of --log-dir.")
        if target.is_dir() or (require_parents and not target.parent.is_dir()):
            raise ConfigurationError("Output files need an existing parent directory and cannot be directories.")


def _pooled_resume_limits(args, checkpoint):
    """Quote ordinary cumulative limits without granting the same calls twice."""
    from contextlib import closing
    import sqlite3

    state = _read_state(json.loads(checkpoint.read_bytes()))
    receipt = checkpoint.parent.parent / "field-preparation.json"
    prepared = json.loads(receipt.read_bytes())["calls_reserved"] if receipt.is_file() else 0
    extraction = state.max_model_calls + prepared
    available = args.recovery_call_limit - extraction
    spent = 0
    passes = checkpoint.parents[2] / "passes"
    if passes.exists():
        config = json.loads((passes/"pass-config.json").read_bytes())
        if (passes/"ledger.sqlite").exists() or (config["calls_per_pass"] and config["passes"] > 1):
            ledger = (passes/"ledger.sqlite").resolve()
            if config["ledger"] != str(ledger):
                raise ValueError("Unexpected supplement ledger")
            # Charge 'started' and unconfirmed calls too, even if interruption
            # prevented the final passes.json receipt from being written.
            try:
                with closing(sqlite3.connect(ledger.as_uri()+"?mode=ro", uri=True)) as db:
                    spent, = db.execute("SELECT COALESCE(SUM(calls),0) FROM attempts").fetchone()
            except sqlite3.Error as exc:
                raise ValueError("Cannot verify supplement reservations") from exc
    if type(spent) is not int or not 0 <= spent < available:
        raise ValueError("No verified remaining allowance")
    analysis = min(args.max_analysis_calls, available - spent)
    # The prior ledger is reused. Keep a positive per-round allowance when
    # it has entries, so those responses can still be replayed.
    rounds = min(args.passes - 1, available - analysis) if spent else args.passes - 1
    if rounds and (available - analysis) // rounds * rounds < spent:
        # Integer division must not strand a confirmed unsent reservation.
        rounds = 1
    return dict(max_model_calls=extraction, max_analysis_calls=analysis, passes=1 + rounds,
                pass_calls=(available - analysis) // max(1, rounds))


def _resume_command(args: argparse.Namespace, checkpoint: Path) -> str:
    """Quote local arguments for the host shell; never embed credential values."""
    import shlex

    command = [str(Path(sys.executable).resolve()), "-m", "niceextract", "extract"]
    omitted = {"command", "output", "output_dir", "report", "log_dir", "resume", "recover_format_from", "retry_prose_syntax",
               "share_recovery_budget", "recovery_call_limit", "retry_unknown_chunk", "split_unknown_table",
               "check", "input_origin", "compiled_task", "row_options"}
    values = vars(args).copy()
    if values.get("share_recovery_budget"):
        try:
            values.update(_pooled_resume_limits(args, checkpoint))
        except (ConfigurationError, OSError, ValueError, TypeError, KeyError, RecursionError):
            return "Resume command unavailable: check the saved shared budget and reservations."
    for name, value in values.items():
        if name in omitted or value is None:
            continue
        if name == "retry_analysis_jobs":
            for job_id in value:
                command.extend(["--retry-analysis-job", job_id])
            continue
        if name in {"input", "task"} and isinstance(value, list):
            for path in value:
                command.extend(["--" + name, str(path.resolve())])
            continue
        if isinstance(value, bool):
            if value:
                command.append("--" + name.replace("_", "-"))
            continue
        if isinstance(value, Path):
            value = value.resolve()
        command.extend(["--" + name.replace("_", "-"), str(value)])
    command.extend(["--resume", str(checkpoint.resolve())])
    if args.output_dir is not None:
        directory = args.output_dir.resolve()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
        destination = directory.with_name(f"{directory.name}-resume-{stamp}")
        if os.name == "nt" and len(str(destination).encode("utf-16-le")) // 2 + 84 > 259:
            # Keep enough room for the resumed run's nested diagnostics.
            destination = directory.with_name("r-" + stamp[-8:])
        command.extend(["--output-dir", str(destination)])
    if any(any(ord(ch) < 32 for ch in part) for part in command):
        return "Resume command unavailable: an argument contains control characters; use the saved checkpoint path."
    if os.name == "nt":
        return "& " + " ".join("'" + part.replace("'", "''") + "'" for part in command)
    return shlex.join(command)


def _format_resume_state(checkpoint: Path, exc: InvalidResponseError) -> tuple[str, int | None]:
    """Read bounded retry metadata for guidance, never authorize or load a run."""
    try:
        envelope = json.loads(checkpoint.read_bytes().decode("utf-8"),
                              object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        state = _read_state(envelope)
        if state.checkpoint_version != "3":
            return "unknown", None
        # Missing fields must not become an unused allowance through model defaults.
        raw = envelope["state"]
        if not {"format_retries", "calls_used", "max_model_calls"}.issubset(raw):
            return "unknown", None
        if exc.validation_artifact:
            key = Path(exc.validation_artifact).name.removesuffix(".errors.json").removesuffix(".format-2")
        else:
            failed = [key for key, node in state.nodes.items()
                      if node.status == "failed" and node.format_failures]
            if len(failed) != 1:
                return "unknown", None
            key = failed[0]
        node = state.nodes[key]
        required = {"status", "error_code", "calls", "format_failures", "format_retries_reserved"}
        if (not required.issubset(raw["nodes"][key]) or node.status != "failed"
                or node.error_code not in {"invalid_response", "format_retry_exhausted"}
                or node.children or node.calls < node.format_failures or not node.format_failures
                or state.calls_used != sum(item.calls for item in state.nodes.values())):
            return "unknown", None
        if node.format_retries_reserved:
            return "spent", None
        if state.format_retries != 0 or node.format_failures != 1:
            return "unknown", None
        if state.calls_used >= state.max_model_calls:
            return "budget", None
        return "available", state.max_model_calls
    except (OSError, ValueError, KeyError, TypeError, RecursionError, ConfigurationError):
        return "unknown", None


def _show_analysis_retry(args: argparse.Namespace, trace: RunTrace | None, analysis: dict) -> None:
    """Offer an explicit choice only for tail failures validated by the executor."""
    if args.retry_unknown_chunk or args.split_unknown_table:
        return
    jobs = analysis.get("retryable_jobs", [])
    if (trace is None or trace.directory is None or not isinstance(jobs, list) or len(jobs) != 1
            or not isinstance(jobs[0], str) or not re.fullmatch(r"verify-[0-9]{4,}", jobs[0])):
        return
    checkpoint = trace.directory / "execution/checkpoint.json"
    if not checkpoint.is_file():
        return
    opted_in = argparse.Namespace(**{**vars(args), "format_retries": 1,
        "retry_analysis_jobs": jobs, "analysis_resume": trace.directory / "analysis/checkpoint.json",
        "max_analysis_calls": analysis["budget"]["limit"]})
    if getattr(args, "share_recovery_budget", False):
        try:
            limits = _pooled_resume_limits(opted_in, checkpoint)
        except (ConfigurationError, OSError, ValueError, TypeError, KeyError, RecursionError):
            print("No retry suggested: could not verify the saved shared budget.", file=sys.stderr)
            return
        if analysis["budget"]["reserved"] >= limits["max_analysis_calls"]:
            print("No verification retry fits the remaining shared budget.", file=sys.stderr)
            return
        vars(opted_in).update(limits, share_recovery_budget=False)
    print("Optional explicit verification recovery: one format regeneration for the selected job, "
          "within the saved cumulative analysis budget. Completed work is reused; pending jobs may also make calls.",
          file=sys.stderr)
    print(trace._mask_text(_resume_command(opted_in, checkpoint)), file=sys.stderr)


def _incomplete_analysis_exit(args, trace, analysis):
    print("niceextract: extraction saved; analysis incomplete; inspect analysis/analysis.md and diagnostics/analysis/checkpoint.json.", file=sys.stderr)
    _show_analysis_retry(args, trace, analysis)
    return 130 if any(job.get("error_code") == "interrupted" for job in analysis.get("jobs", [])) else 2


def _show_resume(args: argparse.Namespace, trace: RunTrace | None,
                 exc: Exception | None = None) -> None:
    if trace is None or trace.directory is None:
        return
    checkpoint = trace.directory / "execution/checkpoint.json"
    if checkpoint.is_file():
        print(trace._mask_text(f"Resume checkpoint: {checkpoint}"), file=sys.stderr)
        if args.retry_unknown_chunk or args.split_unknown_table:
            return
        if (trace.directory / "analysis/checkpoint.json").is_file():
            # Explicit recovery flags describe the old run. A continuation
            # must infer the newest decisions, including in-flight requests.
            args = argparse.Namespace(**{**vars(args), "analysis_resume": None, "retry_analysis_jobs": None})
        elif args.resume and args.table_subject:
            from .execution import _checkpoint_path
            try:
                old = _checkpoint_path(args.resume).parent.parent / "analysis/checkpoint.json"
            except ConfigurationError:
                print("Cannot verify the previous checkpoint. No resume command was generated.", file=sys.stderr)
                return
            if args.analysis_resume or old.is_file():
                print("The new run has no verification checkpoint. Use the latest run with the saved "
                      "verification decisions to avoid repeating requests.", file=sys.stderr)
                return
        if isinstance(exc, InvalidResponseError) and (
                exc.validation_details is not None or exc.code == "format_retry_exhausted"):
            status, budget = _format_resume_state(checkpoint, exc)
            if status == "available":
                print("Ordinary resume cannot advance this failed chunk with format retries disabled. "
                      "No additional model call was made.", file=sys.stderr)
                print("Optional: explicitly allow one format regeneration per chunk, keeping the saved total "
                      "call budget. This command may make additional model calls and also processes pending chunks; "
                      "success is not guaranteed:", file=sys.stderr)
                opted_in = argparse.Namespace(**{**vars(args), "format_retries": 1, "max_model_calls": budget})
                print(trace._mask_text(_resume_command(opted_in, checkpoint)), file=sys.stderr)
            elif status == "spent":
                print("This chunk's single format regeneration has already been reserved. Ordinary resume "
                      "cannot repair this failure, and increasing the total budget does not reset it. "
                      "Saved responses and completed chunks are retained; inspect the validation details "
                      "before choosing a new run.", file=sys.stderr)
            elif status == "budget":
                print("Format retries are disabled and the saved total call budget is exhausted. "
                      "No actionable resume command is offered: inspect the saved failure before explicitly "
                      "choosing both a retry allowance and a larger cumulative budget.", file=sys.stderr)
            else:
                print("Could not verify an unused format regeneration allowance for this failure. "
                      "Inspect the saved diagnostics; no retry command was inferred from missing or unsupported metadata.",
                      file=sys.stderr)
            return
        print("Resume in a new run (may make additional model calls):", file=sys.stderr)
        print(trace._mask_text(_resume_command(args, checkpoint)), file=sys.stderr)


def _decision_output(output: Path | None, sibling: Path, suffix: str, protected: list[Path]) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
    target = (output if output is not None else sibling.with_name(f"{sibling.name}-{suffix}-{stamp}")).resolve()
    for source in protected:
        source = source.resolve()
        if target == source or target.is_relative_to(source) or source.is_relative_to(target):
            raise ValueError("Decision output must be separate from all input files and run directories.")
    if target.exists():
        raise ValueError("Decision output directory already exists; use a new directory.")
    target.mkdir(parents=True, exist_ok=False)
    return target


def _offline_decisions(args: argparse.Namespace) -> int:
    # Import only on these local paths; no model construction or credentials.
    from .decision_bundle import (decision_bundle_summary, load_decision_bundle,
                                  prepare_decision_bundle, save_decision_bundle)
    from .decision_ledger import (check_decisions, decision_ledger_summary,
                                  load_decision_responses, save_decision_ledger)
    from .decision_reporting import render_decision_bundle, render_decision_ledger

    if args.command == "prepare-decisions":
        bundle = prepare_decision_bundle(args.run)
        source = args.run.resolve()
        if source.name == "diagnostics":
            source = source.parent
        directory = _decision_output(args.output, source, "decisions", [source])
        save_decision_bundle(bundle, directory / "decision-input.json")
        (directory / "decision-report.md").write_text(render_decision_bundle(bundle), encoding="utf-8")
        summary = decision_bundle_summary(bundle)
        code = 0
    else:
        bundle = load_decision_bundle(args.bundle)
        ledger = check_decisions(bundle, load_decision_responses(args.responses))
        directory = _decision_output(args.output, args.bundle.resolve().parent, "checked",
                                     [args.bundle.resolve().parent, args.responses])
        save_decision_ledger(ledger, directory / "decision-ledger.json")
        (directory / "decision-report.md").write_text(render_decision_ledger(ledger), encoding="utf-8")
        summary = decision_ledger_summary(ledger)
        code = 0 if summary["status"] == "valid" else 2
    print(json.dumps({**summary, "output_directory": str(directory)}, ensure_ascii=False, indent=2))
    return code


def _show_readable_table(directory):
    for name in ("annotation.json", "annotation.partial.json"):
        path = directory / name
        if path.is_file():
            print("Readable main table:", path)
            return


def _dataset_summary(dataset: dict) -> str:
    rows = dataset["lineage"]["rows"]
    confirmed = sum(row["delivery"] == "confirmed" for row in rows)
    detail = sum(obs["delivery"] == "detail" for obs in dataset["observations"])
    return f"Main rows: {confirmed} confirmed, {len(rows) - confirmed} provisional | detail-only observations: {detail}"


def _supplement_dataset(args: argparse.Namespace, registry: BackendRegistry | None, environment, trace: RunTrace) -> int:
    from .dataset_io import assemble_from_files, load_dataset_options
    from .dataset_supplement import run_supplement

    if args.max_calls < 0:
        raise ConfigurationError("--max-calls must be nonnegative.")
    if args.max_calls and not args.model_id:
        raise ConfigurationError("A positive --max-calls budget requires --model-id.")
    ledger = args.ledger.resolve()
    protected = [args.input, args.run_dir / "result.json", args.run_dir / "analysis/analysis.json",
                 args.env_file, args.dataset_config]
    if ledger.suffix.lower() != ".sqlite" or ledger in [path.resolve() for path in protected if path is not None]:
        raise ConfigurationError("Use a separate .sqlite path for the supplement ledger.")
    if args.statements_out and args.statements_out.exists():
        raise ConfigurationError("Choose a new path for --statements-out.")
    data = assemble_from_files(args.input, args.run_dir, raw_only=args.raw_only, **load_dataset_options(args.dataset_config))
    source = args.input.read_bytes().decode("utf-8")
    backend = None
    if args.max_calls:
        config = resolve_model_config(args.model_id, environment=environment, overrides={"max_attempts": 1})
        key = resolve_model_credentials(config, environment)
        trace.add_secrets(key)
        backend = (registry if registry is not None else default_registry()).create(
            config.adapter, config=config, api_key=key)
    import sqlite3
    try:
        report = run_supplement(data, source, ledger_path=ledger, max_calls=args.max_calls,
                                backend=backend, secrets=trace._secrets, statements=bool(args.statements_out))
    except sqlite3.Error as exc:
        raise ConfigurationError("Could not access the supplement ledger.") from exc
    if args.statements_out:
        readings = [{**{k: v for k, v in d.items() if k not in {"attempt", "provider_id", "job_id"}},
                     "review_job_id": d["job_id"], "review_provider_id": d["provider_id"]} for d in report["decisions"]]
        with args.statements_out.open("x", encoding="utf-8") as stream:
            json.dump({"source_sha256": data["source_sha256"], "reviewed_by": args.model_id or "saved statement review",
                       "readings": readings}, stream, ensure_ascii=False, indent=2)
    print(trace._mask_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)))
    unresolved_failures = {entry["job_id"] for entry in report["failures"]} & {
        entry["job_id"] for entry in report["pending"]}
    return 2 if unresolved_failures else 0


def _prepare_task(args, registry, environment, command_trace):
    from .field_planning import missing_types, prepare_types
    task = load_task(args.task)
    if not task.input_materials:
        raise ConfigurationError("prepare-task requires a field_list task.")
    from .dataset_io import run_row_options
    row_options = run_row_options(task, None, None)
    missing = missing_types(task)
    backend = config = None
    key = None
    if missing:
        if not args.model_id:
            raise ConfigurationError("Supply --model-id to prepare undeclared field types.")
        config = resolve_model_config(args.model_id, environment=environment, overrides={"max_attempts": 1})
        key = resolve_model_credentials(config, environment)
        command_trace.add_secrets(key)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    trace = RunTrace(args.output_dir / "diagnostics", secrets=command_trace._secrets)
    try:
        if missing:
            backend = (registry or default_registry()).create(config.adapter, config=config, api_key=key, trace=trace)
        prepared = prepare_types(task, backend, generation=config.generation if config else None, trace=trace)
    except (Exception, KeyboardInterrupt) as exc:
        trace.fail(exc)
        raise
    (args.output_dir / "task.json").write_text(prepared.model_dump_json(indent=2), encoding="utf-8")
    receipt = {"calls_reserved": int(bool(missing)), "model_id": args.model_id if missing else None,
               "user_fields": list(task.input_materials.field_types), "model_fields": missing}
    if row_options is not None:
        receipt["row_contract"] = row_options
    (args.output_dir / "preparation.json").write_text(trace._mask_text(json.dumps(receipt, ensure_ascii=False, indent=2)), encoding="utf-8")
    trace.finish(receipt)
    print(trace._mask_text(f"Prepared {args.output_dir / 'task.json'}; model calls reserved: {receipt['calls_reserved']}"))
    return 0


def _prompt_key(key_name: str) -> str:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass("API key (hidden): ")
    except (EOFError, getpass.GetPassWarning):
        raise ConfigurationError(f"No credential supplied; set {key_name} or enter a key in an interactive terminal.") from None


def _pdf_options(args):
    return dict(executable=args.mineru_executable, backend=args.pdf_backend,
                language=args.ocr_language, method=args.pdf_method, offline=args.check)


def _output_environment(args, trace):
    environment = load_env_file(args.env_file) if args.env_file else os.environ
    trace.add_env_secrets(os.environ, args.api_key_env, args.fallback_api_key_env)
    trace.add_env_secrets(environment, args.api_key_env, args.fallback_api_key_env)
    if args.config is not None and args.profile is not None:
        profile = load_profile(args.config, args.profile)
        trace.add_env_secrets(environment, profile.get("api_key_env"))
    return environment


def _multiple_extract(args, registry, limit: int, sources, batch_trace: RunTrace) -> int:
    from .parallel_runtime import run_jobs
    from .input_paths import load_source, write_batch, default_path_output, needs_attention

    inputs, tasks = args.input, args.task
    if any((args.output, args.report, args.log_dir)):
        raise ConfigurationError("With multiple inputs or tasks, use --output-dir for separate run directories or omit it.")
    if any((args.resume, args.recover_format_from, args.analysis_resume)):
        raise ConfigurationError("To resume, select the one --input and --task belonging to the saved checkpoint.")
    if len(inputs) > 1 and (args.mineru_content_list or args.structure_hints):
        raise ConfigurationError("Source-specific structure sidecars require a single --input.")
    environment = _output_environment(args, batch_trace)
    directory = args.output_dir
    has_pdf = any(path.suffix.lower() == ".pdf" for path in inputs)
    labels = [batch_trace._mask_text(args.table_name or task_file_label(task)) for task in tasks]
    tables = table_names(labels)
    if directory is None:
        root = default_path_output(args.input_origin, labels)
        root.mkdir(parents=True, exist_ok=False)
    else:
        root = prepare_run_directory(directory)
    titles = {p: batch_trace._mask_text(article_title(p)) for p in inputs}
    articles = article_names(inputs, titles=titles, parent=root, child_names=tables)
    write_batch(root, sources, [], trace=batch_trace)
    from .dataset_io import load_dataset_options, run_row_options
    shared_options = load_dataset_options(args.dataset_config) if args.dataset_config else None
    task_inputs = {}
    for task_path in tasks:
        try:
            compiled = load_task(task_path)
            contract = run_row_options(compiled, shared_options, args.table_subject)
            task_inputs[task_path] = (compiled, contract, None)
        except (NiceExtractError, OSError, ValueError) as exc:
            task_inputs[task_path] = (None, None, str(exc))
    key_lock = threading.Lock()
    entered_key = None

    def prompt_once(key_name):
        nonlocal entered_key
        with key_lock:
            if entered_key is None:
                entered_key = _prompt_key(key_name)
                batch_trace.add_secrets(entered_key)
            return entered_key

    def prepare(di):
        if inputs[di].suffix.lower() == ".pdf":
            return load_source(inputs[di], root / articles[di] / "source", **_pdf_options(args))
        return None

    def run_one(di, ti, source=None):
        item = argparse.Namespace(**vars(args))
        item.input, item.task = inputs[di], tasks[ti]
        item.compiled_task, item.row_options, error = task_inputs[item.task]
        if error:
            return {"input": str(item.input), "task": str(item.task), "exit_code": 1, "output_dir": None, "error": error}
        item.max_concurrency = limit
        item.output_dir = root / articles[di] / tables[ti]
        plans = []
        errors = []
        fallbacks = []
        document = None
        if source is not None:
            try:
                document = source.result()
            except (ConfigurationError, OSError, ValueError) as exc:
                return {"input": str(item.input), "task": str(item.task), "exit_code": 1,
                        "output_dir": None, "error": str(exc)}
            except Exception as exc:
                return {"input": str(item.input), "task": str(item.task), "exit_code": 1,
                        "output_dir": None, "error": f"Source preparation: {type(exc).__name__}"}
        try:
            code = _run_command(item, registry, plans=plans, prompt_key=prompt_once,
                                prepared=document, errors=errors, fallback_summary=fallbacks,
                                batch_trace=batch_trace, batch_environment=environment)
        except Exception as exc:
            # Third-party backends may include credentials in exception messages.
            errors.append(type(exc).__name__)
            code = 1
        row = {"input": str(item.input), "task": str(item.task), "table_label": labels[ti], "exit_code": code,
               "output_dir": str(item.output.parent) if item.output else None}
        if plans:
            row["plan"] = plans[0]
        if fallbacks:
            row["table_fallbacks"] = fallbacks
        if code:
            row["error"] = errors[0] if errors else {
                2: "Extraction or analysis failed; see the saved diagnostics.",
                3: "Review required; see the saved report.", 4: "Extraction incomplete; see the saved results.",
                130: "Interrupted."
            }.get(code, "Job failed; see the saved diagnostics.")
        return row

    prepare_pdf = has_pdf and any(error is None for _, _, error in task_inputs.values())
    results = run_jobs(len(inputs), len(tasks), limit, run_one, prepare=prepare if prepare_pdf else None)
    for row in results:
        row["article_title"] = titles[Path(row["input"])]
        if not args.check:
            row.update(main_table(row["output_dir"], passes=args.passes > 1 or args.final_dataset_config is not None))
    write_batch(root, sources, [{k: v for k, v in row.items() if k != "plan"} for row in results],
                table_label=args.table_name, trace=batch_trace)
    attention = batch_trace._mask(needs_attention(results))
    if args.check:
        print(json.dumps({"mode": "local_check", "network_calls": 0, "max_concurrency": limit,
                          "job_count": len(results), "jobs": batch_trace._mask(results),
                          "needs_attention": attention,
                          "skipped": batch_trace._mask(sources.skipped)}, ensure_ascii=False, indent=2))
    elif args.progress != "quiet":
        print(f"Batch: {len(results)} job(s), {len(attention)} need attention. "
              f"See {batch_trace._mask_text(str(root / 'index.html'))}", file=sys.stderr)
    for row in attention:
        print(f"input={row['input']}  task={row['task']}  exit={row['exit_code']}  output={row['output_dir']}", file=sys.stderr)
        if row.get("error"):
            print(row["error"], file=sys.stderr)
        for table in row.get("table_fallbacks", []):
            print(_table_fallback_message(table), file=sys.stderr)
    codes = {row["exit_code"] for row in results}
    return next((code for code in (130, 1, 2, 4, 3) if code in codes), 0)


def main(argv: list[str] | None = None, *, registry: BackendRegistry | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command != "extract":
        return _run_command(args, registry)
    if args.passes < 1:
        parser.error("--passes must be at least 1 (the initial extraction).")
    if args.pass_calls is not None and args.pass_calls < 0:
        parser.error("--pass-calls must be zero or greater.")
    if args.pass_read_timeout is not None and not 0 < args.pass_read_timeout <= 600:
        parser.error("--pass-read-timeout must be greater than zero and at most 600 seconds.")
    if args.project is None and not (args.input and args.task):
        parser.error("extract requires --input and --task, or --project.")
    if args.table_name is not None and (not args.table_name.strip() or len(args.task or []) != 1):
        parser.error("--table-name requires exactly one task and a nonempty table label.")
    from .parallel_runtime import run_scope, validate_concurrency

    batch_trace = RunTrace(None)
    batch_trace.add_env_secrets(os.environ, args.api_key_env, args.fallback_api_key_env)
    try:
        if args.project is not None:
            from .dataset_io import _read_json_object
            project = _read_json_object(args.project)
            if "joint" in project:
                from .joint_project import run_joint
                if any(arg.startswith("-") and arg.partition("=")[0] not in {"--project", "--passes", "--check", "--resume"}
                       for arg in argv):
                    raise ConfigurationError("Only --passes, --check and --resume may override a joint project.")
                return run_joint(args.project, project, passes=args.passes, check=args.check,
                                 registry=registry, trace=batch_trace, resume=args.resume)
            if any(arg.startswith("-") and arg.partition("=")[0] not in {"--project", "--passes", "--check"}
                   for arg in argv):
                raise ConfigurationError("Only --passes and --check can override a project. Put other options in the project file.")
            from .extract_project import run_project
            return run_project(args.project, passes=args.passes, check=args.check,
                               run_command=lambda command: main(command, registry=registry), trace=batch_trace)
        from .input_paths import discover_inputs
        args.input_origin = args.input[0]
        sources = discover_inputs(args.input, args.recursive, exclude=args.output_dir)
        args.input = sources.paths
        if any(p.suffix.lower() == ".pdf" for p in args.input) and (args.mineru_content_list or args.structure_hints):
            raise ConfigurationError("Automatic PDF conversion supplies its own structure; sidecars require a text input.")
        if args.max_concurrency is not None:
            validate_concurrency(args.max_concurrency)
        if sources.folder or len(args.input) > 1 or len(args.task) > 1:
            return _multiple_extract(args, registry, args.max_concurrency or 4, sources, batch_trace)
        args.input, args.task = args.input[0], args.task[0]
        if args.max_concurrency is not None:
            with run_scope(args.max_concurrency):
                return _run_command(args, registry)
        return _run_command(args, registry)
    except (NiceExtractError, OSError, ValueError) as exc:
        print(batch_trace._mask_text(f"niceextract: {exc}"), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("niceextract: interrupted; inspect the individual run checkpoints before resuming.", file=sys.stderr)
        return 130


def _table_fallback_message(table):
    page = f" page={table['page']}" if table.get("page") is not None else ""
    return f"{table['table_id']}{page}  {table['reason']}  route={table['route']}"


def _enable_unsent_recovery(backend):
    routes = [r.backend for r in backend.routes.values()] if isinstance(backend, AutomaticBackend) else [backend]
    for route in routes:
        if not isinstance(route, OpenAICompatibleBackend):
            raise ConfigurationError("--retry-unsent requires a built-in HTTP adapter.")
        route.retry_unsent = True


def _prior_pass_config(resume):
    """Check a previous ledger read-only before even the first extraction request."""
    from contextlib import closing
    import sqlite3
    from .dataset_supplement import _APPLICATION_ID
    from .execution import _checkpoint_path

    checkpoint = _checkpoint_path(resume)
    root = checkpoint.parents[2] / "passes"
    try:
        if not root.exists():
            # A continuation interrupted during verification may not have
            # reached the pass writer yet. Keep the preceding ledger.
            history = _read_state(json.loads(checkpoint.read_bytes())).history
            prior = [Path(path).parent / "passes" for path in reversed(history)]
            root = next((directory for directory in prior if directory.exists()), None)
            if root is None:
                return None
        receipt = root / "pass-config.json"
        if not receipt.exists() and not any(root.iterdir()):
            return None
        config = json.loads(receipt.read_bytes())
        ledger = Path(config["ledger"])
        if (not ledger.is_absolute() or ledger.suffix.lower() != ".sqlite"
                or type(config["passes"]) is not int or type(config["calls_per_pass"]) is not int):
            raise ValueError("pass configuration")
        if ledger.exists() or config["passes"] > 1 and config["calls_per_pass"] > 0:
            frozen = json.loads((root / "pass-001/dataset/dataset.json").read_bytes())
            expected = digest([frozen["document_id"], frozen["source_sha256"]])
            with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
                if (db.execute("PRAGMA application_id").fetchone() != (_APPLICATION_ID,)
                        or db.execute("PRAGMA user_version").fetchone() != (1,)
                        or db.execute("SELECT id FROM document").fetchall() != [(expected,)]):
                    raise ValueError("supplement ledger identity")
                used, = db.execute("SELECT COALESCE(SUM(calls),0) FROM attempts").fetchone()
                if type(used) is not int or used < 0:
                    raise ValueError("supplement ledger reservations")
                summary = root / "passes.json"
                if summary.is_file() and used < json.loads(summary.read_bytes())["attempts_used"]:
                    raise ValueError("supplement ledger lost reservations")
        return config
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ConfigurationError("Cannot verify the prior supplement ledger. Restore the saved pass "
                                 "directory and ledger before resuming.") from None


def _finish_passes(args, text, final_options, calls_per_pass, registry, config, api_key, secrets,
                   *, additional_call_limit=None, transport_paused=False, service_blocked=False):
    from .diagnostics import redact_text
    from .extraction_passes import run_extraction_passes

    run = args.output.resolve().parent
    source = args.input
    if source.suffix.lower() == ".pdf":
        source = run / "source" / "source.md"
        if not source.is_file():  # Multi-task PDF jobs share the prepared document.
            source = run.parent / "source" / "source.md"
        if source.read_bytes().decode("utf-8") != text:
            raise ConfigurationError("Prepared PDF text differs from the original extraction.")
    ledger = None
    mode = args.pass_mode
    if args.resume:
        # All continuations share reservations, even if an earlier worker was interrupted.
        prior = _prior_pass_config(args.resume)
        if prior is not None:
            ledger = Path(prior["ledger"])
            if mode is None:
                mode = prior["mode"]
    backend = None
    if args.passes > 1 and calls_per_pass and additional_call_limit != 0:
        settings = {"max_attempts": 1, "format_retries": 0}
        if args.pass_read_timeout is not None:
            settings["read_timeout"] = args.pass_read_timeout
        backend = (registry or default_registry()).create(
            config.adapter, config=config.model_copy(update=settings),
            api_key=api_key, trace=None)
        if args.retry_unsent:
            _enable_unsent_recovery(backend)
    summary = run_extraction_passes(source, run, output_dir=run / "passes", passes=args.passes,
        calls_per_pass=calls_per_pass, mode=mode, dataset_options=final_options, backend=backend,
        additional_call_limit=additional_call_limit, transport_paused=transport_paused, service_blocked=service_blocked,
        secrets=secrets, ledger_path=ledger, raw_only=args.table_subject is None)
    if args.progress != "quiet" or summary["status"] != "complete":
        location = main_table(run, passes=True)["main_table"] or "unavailable"
        print(f"Final table: {redact_text(location, secrets)} "
              f"({summary['stop_reason']}, {summary['attempts_used']} supplemental calls)", file=sys.stderr)
    if summary.get("transport_paused"):
        print("Supplemental calls paused after repeated connection failures. Saved results were kept. "
              "Use --resume with --retry-unsent after the connection recovers.", file=sys.stderr)
    if summary.get("service_blocked"):
        print("Supplemental calls stopped. Check credentials, account access and certificates before resuming.",
              file=sys.stderr)
    return summary["review_status"] == "complete"


def _run_command(args, registry, *, plans=None, prompt_key=_prompt_key, prepared=None, errors=None,
                 fallback_summary=None, batch_trace=None, batch_environment=None) -> int:
    api_key = None
    trace = None
    progress = None
    try:
        if args.command == "task-chat":
            from . import task_chat
            return task_chat.run(args)
        if args.command == "quality":
            from . import quality_cli
            trace = RunTrace(None)
            trace.add_env_secrets(os.environ, args.api_key_env)
            return quality_cli.run(args, trace)
        if args.command in ("first-read", "review-descriptions", "compare-evidence"):
            from . import first_read_cli
            trace = RunTrace(None)
            trace.add_env_secrets(os.environ, args.api_key_env)
            if args.command == "compare-evidence":
                return first_read_cli.run_comparison(args, trace)
            if args.command == "review-descriptions":
                return first_read_cli.run_descriptions(args, trace)
            return first_read_cli.run(args, trace)
        if args.command == "regrade-dataset":
            from .dataset_io import _read_json_object
            from .joint_config import load_tables
            from .joint_export import write_dataset
            from .legacy_delivery import regrade
            table = next((t for t in load_tables(args.project) if t["id"] == args.table), None)
            path = args.dataset / "dataset.json" if args.dataset.is_dir() else args.dataset
            data = _read_json_object(path)
            if not table or list(table["fields"]) != data.get("schema"):
                raise ConfigurationError("Select the original table with the same columns.")
            source = args.input.read_bytes().decode("utf-8-sig")
            write_dataset(regrade(data, source, table), args.output_dir)
            return 0
        if args.command == "prepare-task" and args.joint:
            from .joint_project import prepare_joint
            if args.model_id or args.env_file:
                raise ConfigurationError("Set model_id and env_file in the joint project.")
            trace = RunTrace(None)
            return prepare_joint(args.task, args.output_dir, registry, trace)
        if args.command in ("prepare-task", "supplement-dataset"):
            trace = RunTrace(None)
            trace.add_env_secrets(os.environ)
            environment = load_env_file(args.env_file) if args.env_file else os.environ
            trace.add_env_secrets(environment)
            if args.command == "prepare-task":
                return _prepare_task(args, registry, environment, trace)
            return _supplement_dataset(args, registry, environment, trace)
        if args.command == "query-dataset":
            from .dataset import query_dataset
            from .dataset_io import export_observations
            path = args.dataset / "dataset.json" if args.dataset.is_dir() else args.dataset
            dataset = json.loads(path.read_text(encoding="utf-8-sig"))
            filters = {"field": args.field, "include_descendants": True, "self_only": args.self_only}
            if args.output:
                print(export_observations(dataset, args.output, args.subject, **filters))
            else:
                scope = {"self": "本级", "descendant": "下属", "associated": "关联", "pending": "归属待定"}
                for item in query_dataset(dataset, args.subject, **filters):
                    subject = (item.get("research_subject") or {}).get("direct_label") or item["entity"]
                    notes = [n["text"] for n in item.get("research_notes", ())]
                    line = (f"{scope[item['query_scope']]} | {subject} | {item['field']} | "
                            f"{item['value']} {item.get('unit') or ''} | {item['observation_id']}")
                    print(" | ".join([line, *notes]))
            return 0
        if args.command == "assemble-dataset":
            from .dataset_io import assemble_from_files, load_dataset_options
            options = load_dataset_options(args.dataset_config)
            if args.reading_review is not None:
                options["reading_review"] = args.reading_review
            if args.organize_subjects or args.subject_decisions:
                options["organize_subjects"] = True
            if args.subject_decisions:
                options["subject_decisions"] = json.loads(args.subject_decisions.read_bytes().decode("utf-8-sig"),
                                                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            dataset = assemble_from_files(args.input, args.run_dir, result_path=args.result,
                analysis_path=args.analysis, output_dir=args.output_dir, raw_only=args.raw_only, **options)
            print(f"Wrote {len(dataset['rows'])} rows and {len(dataset['observations'])} observations to {args.output_dir}")
            _show_readable_table(args.output_dir)
            print(_dataset_summary(dataset))
            return 0
        if args.command == "review-dataset":
            import sqlite3
            from .jev_backend import LocalJev
            from .jev_review import review_dataset
            checkpoint = args.checkpoint or os.environ.get("NICEEXTRACT_JEV_CHECKPOINT", os.environ.get("ATTESTEXTRACT_JEV_CHECKPOINT"))
            if not checkpoint:
                raise ConfigurationError("Specify --checkpoint or NICEEXTRACT_JEV_CHECKPOINT.")
            def notify(done, total, state):
                if done in (1, total) or done % 10 == 0 or state == "error":
                    print(f"Jev {done}/{total} | {state}", flush=True)
            try:
                output, report = review_dataset(args.input, args.dataset, args.output_dir,
                                                LocalJev(checkpoint, device=args.device),
                                                ledger_path=args.ledger, progress=notify, trial_axes=args.jev_trial_axis)
            except (sqlite3.Error, RuntimeError) as exc:
                raise ConfigurationError(f"Local Jev review stopped; completed ledger entries can be reused: {exc}") from exc
            print(f"Wrote {output} | rows {report['baseline_rows']} -> {report['final_rows']} | scored {report['scored']}/{report['queued']} | "
                  f"cached {report['cached']} | errors {report['errors']}")
            _show_readable_table(output)
            return 2 if report["errors"] else 0
        if args.command == "export-review":
            return _export_review(args)
        if args.command in {"prepare-decisions", "check-decisions"}:
            return _offline_decisions(args)
        if args.command == "models":
            print("Built-in model presets (offline list; not a live availability check):")
            for selector in available_models():
                print(selector)
            return 0

        if args.command == "d1":
            print(
                "Synthetic manual expected examples: fixed replay and explicit fixture labels; "
                "no model inference or real expert validation.",
                file=sys.stderr,
            )
            if args.example == "all":
                payload = {"examples": {
                    name: load_d1_example(name).model_dump(mode="json")
                    for name in d1_example_names()
                }}
            else:
                payload = load_d1_example(args.example).model_dump(mode="json")
            _write(payload, args.output)
            return 0

        if args.command == "demo":
            print("Offline replay of fixed synthetic responses; no model inference is performed.", file=sys.stderr)
            if args.example == "all":
                payload = {"examples": {name: _demo(name) for name in ("ccus", "procurement")}}
            else:
                payload = _demo(args.example)
            _write(payload, args.output)
            return 0

        naming_trace = batch_trace or RunTrace(None)
        if args.output_dir is None and args.output is None:
            batch_environment = _output_environment(args, naming_trace)
        default_directory = _default_outputs(args, naming_trace)
        multi_pass = args.passes > 1 or args.final_dataset_config is not None
        if multi_pass:
            run = args.output.resolve().parent
            if (args.output.name != "result.json" or args.log_dir is None
                    or args.log_dir.resolve() != run / "diagnostics"):
                raise ConfigurationError("Rereading needs a saved run. Use --output-dir or omit output options.")
            if (run / "passes").exists() or any(
                    path and path.resolve().is_relative_to(run / "passes") for path in (args.output, args.report)):
                raise ConfigurationError("Rereading needs a new, separate passes/ directory.")
        if args.recover_format_from is not None and args.resume is not None:
            raise ConfigurationError("Choose either --recover-format-from or --resume.")
        prior = args.resume or args.recover_format_from
        targeted = args.retry_unknown_chunk is not None or args.split_unknown_table is not None
        if targeted and (
                args.resume is None or args.max_model_calls is None or args.passes != 1
                or args.retry_tables or args.retry_prose_syntax or args.retry_analysis_jobs):
            raise ConfigurationError("Targeted transport recovery requires --resume, an explicit cumulative "
                                     "--max-model-calls and --passes 1 without other regeneration options.")
        if args.share_recovery_budget and (prior or args.table_subject is None or args.max_model_calls is None):
            raise ConfigurationError("--share-recovery-budget requires a fresh run with --table-subject and explicit --max-model-calls.")
        if prior is not None:
            check_resume_paths(prior, [path for path in (args.output, args.report, args.log_dir) if path is not None])
        if args.resume and multi_pass:
            _prior_pass_config(args.resume)
        if default_directory is not None:
            if args.output_dir is not None:
                _check_output_paths(args, require_parents=False)
                prepare_run_directory(default_directory, resume_from=prior)
            else:
                default_directory.mkdir(parents=True, exist_ok=False)
        _check_output_paths(args)
        if args.analysis_resume is not None and (args.resume is None or args.table_subject is None):
            raise ConfigurationError("--analysis-resume requires --resume and --table-subject.")
        if args.retry_analysis_jobs and (args.resume is None or args.table_subject is None):
            raise ConfigurationError("--retry-analysis-job requires --resume and --table-subject.")
        if args.retry_analysis_jobs and (
                len(set(args.retry_analysis_jobs)) != len(args.retry_analysis_jobs)
                or any(not re.fullmatch(r"verify-[0-9]{4,}", key) for key in args.retry_analysis_jobs)):
            raise ConfigurationError("--retry-analysis-job requires distinct verification job IDs.")
        if args.table_subject is not None:
            if (args.output.resolve().parent / "analysis").exists():
                raise ConfigurationError("Analysis output directory already exists; choose a new --output-dir.")
            if args.max_attempts not in (None, 1):
                raise ConfigurationError("Document analysis requires --max-attempts 1.")
        if args.table_subject is not None or args.dataset_config is not None:
            bundle = args.output.resolve().parent / "dataset"
            reserved = (args.report, args.output, args.log_dir)
            if (bundle.exists() or bundle.is_symlink()
                    or any(path and path.resolve().is_relative_to(bundle) for path in reserved)):
                raise ConfigurationError("Dataset output needs a new, separate dataset/ directory.")
        if args.max_chunk_chars < 1:
            raise ConfigurationError("--max-chunk-chars must be positive.")
        if prior is not None and args.log_dir is None:
            raise ConfigurationError("Resume requires persistent diagnostics: omit --output or supply a new --log-dir.")
        execution = ExecutionOptions(adaptive_chunking=args.chunking == "adaptive",
                                     max_model_calls=args.max_model_calls, max_split_depth=args.max_split_depth)
        progress = ConsoleProgress(args.progress)
        trace = RunTrace(args.log_dir, on_event=progress)
        key_names = (args.api_key_env, args.fallback_api_key_env)
        trace.add_env_secrets(os.environ, *key_names)
        trace.event("configuration", "started")
        environment = batch_environment if batch_environment is not None else (
            load_env_file(args.env_file) if args.env_file else os.environ)
        trace.add_env_secrets(environment, *key_names)
        overrides = {name: getattr(args, name) for name in (
            "adapter", "base_url", "model", "api_key_env", "timeout", "read_timeout", "tls_mode", "max_attempts",
            "structured_output", "format_retries", "temperature", "max_output_tokens",
        ) if getattr(args, name) is not None}
        if overrides.get("max_output_tokens") == "provider":
            # A nested explicit null clears preset/profile limits. A top-level
            # None would mean "no override" to the existing config resolver.
            overrides.pop("max_output_tokens")
            overrides["generation"] = {"max_output_tokens": None}
        if args.model_id is not None and any(value is not None for value in (
            args.config, args.profile, args.model, args.adapter,
        )):
            raise ConfigurationError("--model-id cannot be combined with --config, --profile, --model or --adapter.")
        profile_config = None
        if args.config is not None or args.profile is not None:
            profile_config = resolve_backend_config(overrides=overrides, environment=environment,
                                                    config_path=args.config, profile=args.profile)
            trace.add_secrets(environment.get(profile_config.api_key_env))
        trace.event("configuration", "task_validation_started")
        task = getattr(args, "compiled_task", None) or load_task(args.task)
        from .field_planning import inherited_preparation, account_preparation, missing_types
        preparation_receipt = None
        if args.resume:
            task, preparation_receipt = inherited_preparation(task, args.resume)
        from .dataset_io import load_dataset_options, run_row_options
        if hasattr(args, "row_options"):
            dataset_options = args.row_options
        else:
            dataset_options = load_dataset_options(args.dataset_config) if args.dataset_config else None
            dataset_options = run_row_options(task, dataset_options, args.table_subject, prior)
        final_options = None
        if multi_pass:
            final_overrides = load_dataset_options(args.final_dataset_config) if args.final_dataset_config else {}
            final_options = run_row_options(task, {**(dataset_options or {}), "row_policy": "research",
                                                   **final_overrides}, args.table_subject)
            if final_options["row_policy"] != "research":
                raise ConfigurationError("Final pass tables require row_policy=research.")
            if dataset_options is None and args.final_dataset_config is None:
                # Ask for source ownership on the first read of a legacy field list too.
                dataset_options = final_options
        trace.write_json("task.json", task.model_dump(mode="json"))
        automatic_backend = None
        automatic = (registry is None and args.base_url is not None and args.model is not None
                     and args.config is None and args.adapter is None and args.model_id is None
                     and args.structured_output in (None, "auto") and args.max_attempts in (None, 1))
        backup_values = (args.fallback_base_url, args.fallback_model, args.fallback_api_key_env)
        if any(value is not None for value in backup_values) and (not automatic or not all(backup_values)):
            raise ConfigurationError("A backup requires all three fallback options and the automatic address/model entry point.")
        if args.structured_output == "auto" and not automatic:
            raise ConfigurationError("Automatic output selection requires --base-url and --model, without a fixed profile, adapter or repeated HTTP attempts.")
        if automatic:
            if args.region is not None:
                raise ConfigurationError("Use the explicit API address for a region on the automatic entry point.")
            key_name = args.api_key_env or f"{connection_env_prefix(environment)}_API_KEY"
            api_key = environment.get(key_name)
            if api_key is None and not args.check and sys.stdin.isatty():
                api_key = prompt_key(key_name)
            primary = ModelConnection(base_url=args.base_url, model=args.model,
                                      api_key=api_key if api_key is not None else "offline-check" if args.check else None,
                                      api_key_env=key_name)
            fallback = None
            if all(backup_values):
                fallback_key = environment.get(args.fallback_api_key_env)
                fallback = ModelConnection(base_url=args.fallback_base_url, model=args.fallback_model,
                                           api_key=fallback_key if fallback_key is not None else "offline-check" if args.check else None,
                                           api_key_env=args.fallback_api_key_env)
            automatic_options = {key: value for key, value in overrides.items()
                                 if key not in {"base_url", "model", "api_key_env", "format_retries", "structured_output",
                                                "temperature", "max_output_tokens"}}
            generation = dict(automatic_options.pop("generation", {}))
            for name in ("temperature", "max_output_tokens"):
                if name in overrides:
                    generation[name] = overrides[name]
            if generation:
                automatic_options["generation"] = generation
            automatic_backend = build_automatic_backend(primary, fallback=fallback, trace=trace,
                                                         environment=environment, overrides=automatic_options)
            config = automatic_backend.routes[automatic_backend.preferred_route_id].config.model_copy(
                update={"format_retries": args.format_retries or 0})
        elif args.model_id is not None:
            config = resolve_model_config(args.model_id, environment=environment,
                                          overrides=overrides, region=args.region)
            api_key = resolve_model_credentials(config, environment)
        else:
            if args.region is not None:
                raise ConfigurationError("--region requires --model-id; advanced profiles declare their full endpoint.")
            config = profile_config or resolve_backend_config(overrides=overrides, environment=environment)
            api_key = environment.get(config.api_key_env)
        trace.add_secrets(api_key)
        if batch_trace is not None:
            batch_trace.add_secrets(*trace._secrets)
        capability = check_structured_output(
            config.base_url, config.model, config.structured_output,
            provider_options=config.provider_options, adapter=config.adapter,
        )
        if trace is not None:
            trace.event("document", "started")
        if args.input.suffix.lower() not in {".txt", ".md", ".pdf"}:
            raise ValueError("Input must be a PDF or a UTF-8 .txt/.md file.")
        if prepared is None and args.input.suffix.lower() == ".pdf":
            from .input_paths import load_source
            bundle_parent = default_directory or args.log_dir
            destination = (bundle_parent / "source" if bundle_parent else
                           args.output.with_name(args.output.name + ".source"))
            prepared = load_source(args.input, destination, prior=prior, **_pdf_options(args))
        text = prepared.text if prepared is not None else args.input.read_bytes().decode("utf-8")
        # Estimate a bounded number of packets from the same immutable text in check and live modes.
        calls_per_pass = args.pass_calls if args.pass_calls is not None else max(1, (len(text) + 2999) // 3000)
        args.recovery_call_limit = None
        if args.share_recovery_budget:
            args.recovery_call_limit = args.max_model_calls + args.max_analysis_calls + (args.passes - 1) * calls_per_pass
        sidecars = {}
        for name in ("mineru_content_list", "structure_hints"):
            path = getattr(args, name)
            sidecars[name] = (json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=_unique_object,
                                         parse_constant=_reject_constant) if path is not None else None)
        if trace is not None:
            trace.event("configuration", "backend_validation_started")
        backend = automatic_backend or (registry if registry is not None else default_registry()).create(
            config.adapter, config=config, api_key=api_key, trace=trace,
        )
        if args.retry_unsent:
            _enable_unsent_recovery(backend)
        from .pipeline import configure_observation_task
        task = configure_observation_task(task, row_subject=args.table_subject, row_relation_evidence=args.row_relation_evidence,
                                          dataset_row_subject=(dataset_options or {}).get("row_subject"),
                                          observation_protocol=args.observation_protocol, resume_from=args.resume,
                                          replay=getattr(backend, "mode", None) == "replay")
        from .contextual_chunking import extraction_context
        context = extraction_context(task, resume_from=args.resume, mode=args.context, neighbor_chars=args.neighbor_chars)
        structure = prepared.structure if prepared is not None else None
        if structure is None and (context.mode != "none" or any(value is not None for value in sidecars.values())):
            structure = build_structure(text, mineru_content=sidecars["mineru_content_list"],
                                        hints=sidecars["structure_hints"])
        elif structure is None and args.tables == "auto":
            detected = build_structure(text)
            # A no-context run without tables historically has no structure in its checkpoint.
            if detected.tables:
                structure = detected
        from .document_routing import table_fallbacks
        tables_to_review = table_fallbacks(structure, args.tables)
        trace.record_table_fallbacks(tables_to_review)
        if fallback_summary is not None:
            fallback_summary.extend(tables_to_review)
        elif not args.check:
            for table in tables_to_review:
                print(_table_fallback_message(table), file=sys.stderr)
        document = prepared or Document.from_text(text, source_name=args.input.name,
                                      representation="text/markdown" if args.input.suffix.lower() == ".md" else "text/plain",
                                      structure=structure)
        trace.write_json("task.json", task.model_dump(mode="json"))
        if isinstance(backend, AutomaticBackend):
            backend_identity = None
        elif type(backend) in (OpenAICompatibleBackend, DeepSeekResponsesBackend):
            backend_identity = None
            # Only for verifying a dev19 CLI fingerprint; never persisted.
            backend._legacy_cli_config = config.model_dump(
                mode="json", exclude={"api_key_env", "format_retries", "read_timeout"})
        else:
            backend_identity = digest(config.model_dump(mode="json", exclude={
                "api_key_env", "format_retries", "timeout", "read_timeout", "tls_mode", "max_attempts"}))
        if trace is not None:
            trace.write_json("backend.json", {
                "backend": backend.name, "model": config.model, "timeout": config.timeout,
                "read_timeout": config.read_timeout,
                "max_attempts": config.max_attempts, "api_key_configured": bool(api_key),
                "env_file_used": args.env_file is not None,
                "profile": args.profile, "adapter": config.adapter,
                "model_id": args.model_id,
                "selection_mode": "automatic" if automatic else "preset" if args.model_id is not None else "profile" if args.profile else "legacy",
                "structured_output": config.structured_output,
                "output_protocol": "flat-v1",
                "structured_output_capability": capability,
                "format_retries": config.format_retries,
                "generation": config.generation.model_dump(mode="json"),
                "output_token_parameter": config.output_token_parameter,
                "tls_mode": config.tls_mode,
            })
            trace.event("configuration", "completed", model=config.model,
                        output_protocol="flat-v1",
                        structured_output=config.structured_output,
                        max_output_tokens=config.generation.max_output_tokens,
                        max_attempts=config.max_attempts, format_retries=config.format_retries,
                        read_timeout=config.read_timeout or config.timeout or 180,
                        tls_mode=config.tls_mode)
        if args.check:
            pending_plan = bool(registry is None and prior is None and task.statement_protocol == "source-v2"
                                and missing_types(task))
            preparation_cost = int(pending_plan) if not preparation_receipt else preparation_receipt["calls_reserved"]
            preparation_bound = (len(backend.routes) if pending_plan and automatic and args.max_model_calls is None
                                 else preparation_cost)
            execution = account_preparation(execution, preparation_cost)
            if args.table_subject is not None:
                from .pipeline import validate_analysis_request
                validate_analysis_request(text, task, args.table_subject, args.max_analysis_calls,
                    max_steps=args.analysis_max_steps, input_budget=args.analysis_input_budget)
                routes = [route.backend for route in backend.routes.values()] if isinstance(backend, AutomaticBackend) else [backend]
                if any(getattr(route, "max_attempts", 1) != 1 for route in routes):
                    raise ConfigurationError("Document analysis requires max_attempts=1, including configuration profiles.")
            trace.event("configuration", "task_ready", **task_summary(task))
            prepare = prepare_execution
            if automatic:
                if args.retry_prose_syntax:
                    raise ConfigurationError("Prose syntax recovery requires the original single backend.")
                if args.recover_format_from is not None:
                    raise ConfigurationError("Format recovery requires a single named backend.")
                from .automatic_execution import prepare_automatic_execution
                prepare = prepare_automatic_execution
            session = prepare(text, task, backend, config.generation, execution,
                                        max_chars=args.max_chunk_chars, format_retries=config.format_retries,
                                        source_name=args.input.name, backend_identity=backend_identity,
                                        resume_from=args.resume, context=context, structure=structure, table_mode=args.tables,
                                        retry_tables=args.retry_tables, **({"retry_prose_syntax": True} if args.retry_prose_syntax else {}),
                                        **({"recover_format_from": args.recover_format_from} if args.recover_format_from else {}))
            from .pipeline import _validate_cached_responses
            from .document_routing import table_input_for_chunk
            table_inputs = {key: value for key, chunk in session.chunks.items()
                            if (value := table_input_for_chunk(text, chunk, session.structure)) is not None}
            _validate_cached_responses(task, session, table_inputs)
            plan = {"mode": "local_check", "network_calls": 0, "model": config.model,
                    "task": task_summary(task),
                    "character_count": len(text), "chunk_count": len(session.leaves()),
                    "context": context.model_dump(),
                    "table_routing": {"mode": args.tables,
                                      "table_chunks": [key for key in session.leaves() if key in table_inputs],
                                      "table_count": len({value["table_id"] for value in table_inputs.values()}),
                                      "processing_policy": "observe_only", "table_fallbacks": tables_to_review,
                                      "notice": "Known table length truncation may split row/cell ownership within the call budget and depth limit; unknown transport outcomes are not resent."},
                    "coverage": coverage_report(text, [session.chunks[key] for key in session.leaves()], max_chars=args.max_chunk_chars),
                    "structure_diagnostics": structure.diagnostics if structure is not None else [],
                    "execution": session.summary(), "execution_options": execution.model_dump(mode="json"),
                    "resume": {"requested": args.resume is not None,
                               "reusable_chunks": sum(key in session.cached for key in session.leaves()),
                               "remaining_chunks": sum(key not in session.cached for key in session.leaves()),
                               "remaining_call_budget": session.state.max_model_calls - session.state.calls_used},
                    "max_http_attempts_upper_bound": (session.state.request_attempts +
                                                      (session.state.max_model_calls - session.state.calls_used) * backend.max_attempts
                                                      if hasattr(backend, "max_attempts") else None),
                    "http_bound_basis": "Observed prior model POST attempts plus remaining reservations times current max_attempts; excludes TLS probes and unobserved interrupted work.",
                    "structured_output": config.structured_output, "output_protocol": "flat-v1", "tls_mode": config.tls_mode,
                    "structured_output_capability": capability,
                    "timeout": config.timeout, "read_timeout": config.read_timeout,
                    "effective_timeouts": {"connect": config.timeout or 15,
                                           "read": config.read_timeout or config.timeout or 180,
                                           "write": config.timeout or 30, "pool": config.timeout or 15},
                    "max_attempts": config.max_attempts,
                    "format_retries": config.format_retries,
                    "generation": config.generation.model_dump(mode="json"),
                    "output": str(args.output.resolve()), "report": str(args.report.resolve()) if args.report else None,
                    "diagnostics": str(trace.directory) if trace.directory else None,
                    "notice": "Local validation only; credentials, endpoint availability and model output are not verified."}
            if pending_plan or preparation_receipt:
                plan["field_preparation"] = {"additional_calls": int(pending_plan),
                                             "generation_reservations_upper_bound": preparation_bound,
                                             "prior_calls_reserved": preparation_receipt["calls_reserved"] if preparation_receipt else 0,
                                             "fields_needing_interpretation": missing_types(task)}
                if pending_plan and plan["max_http_attempts_upper_bound"] is not None:
                    plan["max_http_attempts_upper_bound"] += (len(backend.routes) if automatic and
                        args.max_model_calls is None else backend.max_attempts)
            if args.recover_format_from:
                plan["format_recovery"] = {
                    "prior_calls_charged": session.state.calls_used,
                    "source": str(args.recover_format_from.resolve()),
                    "chunks": {key: {"original_attempts": len(bundle["attempts"]),
                                     "input_records": sum(map(len, bundle["record_origins"])),
                                     "merged_records": len(bundle["record_origins"])}
                               for key, bundle in session.format_recoveries.items()}}
            if args.table_subject is not None:
                plan["analysis"] = {"enabled": True, "table_subject": args.table_subject,
                    "max_analysis_calls": args.max_analysis_calls,
                    "format_retries": config.format_retries,
                    "retry_jobs": args.retry_analysis_jobs or [],
                    "request_plan": "bounded verification jobs over extracted observations; model may request local source search/read",
                    "max_steps_per_job": args.analysis_max_steps,
                    "request_utf8_byte_limit": args.analysis_input_budget,
                    "combined_generation_limit": session.state.max_model_calls + args.max_analysis_calls,
                    "notice": "Additional model-proposed verification, not expert approval. Request bytes are not model tokens; exact jobs depend on observations. Historical checkpoints retain their saved policy."}
                from .pipeline import check_analysis_resume
                analysis_check = check_analysis_resume(
                    text, task, backend=backend, generation=config.generation,
                    table_subject=args.table_subject, max_calls=args.max_analysis_calls,
                    label_field=(dataset_options or {}).get("subject_label_field"),
                    resume_from=args.resume, analysis_resume_from=args.analysis_resume,
                    backend_identity=backend_identity, extraction_reserved=session.state.calls_used,
                    max_steps=args.analysis_max_steps, input_budget=args.analysis_input_budget,
                    format_retries=config.format_retries, retry_failed_jobs=args.retry_analysis_jobs,
                    replay_only=targeted,
                )
                if analysis_check is not None:
                    plan["analysis"]["resume"] = analysis_check
            if args.table_subject is not None or dataset_options is not None:
                plan["dataset"] = {"output": str(args.output.resolve().parent / "dataset"),
                                   "additional_model_calls": 0}
                if dataset_options and dataset_options.get("row_policy") in ("formal", "research"):
                    plan["dataset"]["row_contract"] = {k: dataset_options[k] for k in (
                        "subject_label_field", "row_subject", "context_fields", "row_policy")}
            plan["max_concurrency"] = args.max_concurrency or 1
            if args.share_recovery_budget:
                floor = min(args.max_analysis_calls, args.analysis_max_steps)
                plan["recovery_budget"] = {"combined_generation_limit": args.recovery_call_limit,
                    "minimum_analysis_allocation": floor,
                    "maximum_extraction_allocation": args.recovery_call_limit - floor,
                    "notice": "Unread primary work displaced by splits or format retries may borrow. "
                              "analysis has priority over rereads after extraction."}
                plan["analysis"]["combined_generation_limit"] = args.recovery_call_limit
                plan["max_http_attempts_upper_bound"] = args.recovery_call_limit
                plan["http_bound_basis"] = "All extraction, analysis and reread POSTs share one task cap, excluding probes."
            if args.retry_unsent:
                plan["retry_unsent"] = True
            if targeted:
                from .transport_recovery import plan_retry
                replacement = plan_retry(session, args.retry_unknown_chunk or args.split_unknown_table,
                                         backend, config.generation, table_inputs, split=args.split_unknown_table is not None)
                plan["transport_replacement"] = replacement.summary()
                plan["max_http_attempts_upper_bound"] = session.state.request_attempts + replacement.post_limit
                plan["http_bound_basis"] = ("Recorded extraction POST attempts plus the selected recovery only. "
                                            "Excludes preparation, verification and optional passes. "
                                            "The original may have been billed.")
                plan["table_routing"]["notice"] = "Only the named transport failure is selected."
                if "analysis" in plan:
                    plan["analysis"]["notice"] = "Replay stored decisions only. New verification work remains pending."
            if multi_pass:
                extra = (args.passes - 1) * calls_per_pass
                analysis_limit = args.max_analysis_calls if args.table_subject is not None else 0
                plan["passes"] = {"max_passes": args.passes, "first_pass_included": True,
                                  "calls_per_pass": calls_per_pass, "max_additional_calls": extra,
                                  "mode": args.pass_mode or "adaptive", "combined_generation_limit":
                                      session.state.max_model_calls + preparation_bound + analysis_limit + extra}
            trace.checked(plan)
            if plans is None:
                print(json.dumps(trace._mask(plan), ensure_ascii=False, indent=2))
            else:
                plans.append(trace._mask(plan))
            return 0
        result = extract(document, task, backend=backend, source_name=args.input.name, trace=trace,
                         format_retries=config.format_retries, generation=config.generation,
                         execution=execution, resume_from=args.resume, recover_format_from=args.recover_format_from,
                         backend_identity=backend_identity,
                         max_chunk_chars=args.max_chunk_chars, context=context, table_mode=args.tables,
                         retry_tables=args.retry_tables, retry_prose_syntax=args.retry_prose_syntax, table_subject=args.table_subject,
                         retry_unknown_chunk=args.retry_unknown_chunk, split_unknown_table=args.split_unknown_table,
                         observation_protocol=args.observation_protocol, row_relation_evidence=args.row_relation_evidence,
                         prepare_field_types=registry is None,
                         max_analysis_calls=args.max_analysis_calls, analysis_resume_from=args.analysis_resume,
                         recovery_call_limit=args.recovery_call_limit,
                         analysis_max_steps=args.analysis_max_steps, analysis_input_budget=args.analysis_input_budget,
                         retry_analysis_jobs=args.retry_analysis_jobs, dataset_options=dataset_options)
        if (default_directory is not None
                and args.report.resolve() == (default_directory / "report.md").resolve()):
            save_run_result(result, default_directory.resolve(), trace)
            if args.progress != "quiet":
                print(trace._mask_text(f"Wrote {args.output}"), file=sys.stderr)
                print(trace._mask_text(f"Wrote {args.report}"), file=sys.stderr)
        else:
            if trace is not None:
                trace.event("output", "started")
            payload = result.model_dump(mode="json")
            # Explicit output preserves ordinary source quotations byte-for-byte.
            # New review and failure receipts follow the diagnostic masking rule.
            for field in ("chunk_failures", "table_fallbacks"):
                if field in payload:
                    payload[field] = trace._mask(payload[field])
            _write(payload, args.output, announce=False)
            if args.progress != "quiet":
                print(trace._mask_text(f"Wrote {args.output}"), file=sys.stderr)
            if args.report is not None:
                report = render_markdown_report(result, secrets=trace._secrets)
                args.report.write_bytes(report.encode("utf-8"))
                if args.progress != "quiet":
                    print(trace._mask_text(f"Wrote {args.report}"), file=sys.stderr)
            if default_directory is not None:
                from .expert_review import save_expert_review
                save_expert_review(result, default_directory.resolve(), secrets=trace._secrets)
            if result.analysis is not None:
                from .analysis_export import save_analysis
                save_analysis(result.analysis, args.output.resolve().parent / "analysis", secrets=trace._secrets)
            if result.dataset is not None:
                from .dataset_io import save_dataset
                save_dataset(trace._mask(result.dataset), args.output.resolve().parent / "dataset",
                             document=trace._mask(result.source.name))
                if args.progress != "quiet":
                    print(_dataset_summary(result.dataset), file=sys.stderr)
            if trace is not None:
                trace.finish(payload, analysis=result.analysis)
        if trace is not None:
            if trace.directory is not None and args.progress != "quiet":
                print(trace._mask_text(f"Run diagnostics: {trace.directory}"), file=sys.stderr)
                print(trace._mask_text(f"Resume checkpoint: {trace.directory / 'execution/checkpoint.json'}"), file=sys.stderr)
        transport_paused = bool(result.analysis and result.analysis.get("transport_paused"))
        service_blocked = bool(result.analysis and result.analysis.get("service_blocked"))
        if service_blocked:
            print("Verification stopped. Check credentials, account access and certificates.", file=sys.stderr)
        if transport_paused:
            print("Verification paused after repeated connection failures. Pending groups have been saved.",
                  file=sys.stderr)
        passes_complete = True
        if multi_pass:
            remaining = None
            if args.share_recovery_budget:
                remaining = 0
                if result.analysis is not None:
                    budget = result.analysis["budget"]
                    remaining = args.recovery_call_limit - budget["total_reserved"] - budget["recovery"]["preparation_reserved"]
            passes_complete = _finish_passes(args, text, final_options, calls_per_pass,
                                            registry, config, api_key, trace._secrets, additional_call_limit=remaining,
                                            transport_paused=transport_paused, service_blocked=service_blocked)
        if result.analysis and not service_blocked and (transport_paused or any(
                job.get("steps") and job["steps"][-1].get("unsent_receipt")
                for job in result.analysis.get("jobs", []))):
            if args.retry_unsent:
                _show_resume(args, trace)
            else:
                print("Use --resume with --retry-unsent to recover confirmed unsent verification work.",
                      file=sys.stderr)
        if result.format_status in ("partial_execution", "failed_execution"):
            failed_chunks = ", ".join(f"{item['chunk_id']} ({item['code']})" for item in result.chunk_failures)
            failed_chunks = trace._mask_text(failed_chunks)
            print(f"niceextract: {result.format_status}; unfinished chunks: {failed_chunks}. "
                  "See result.json (chunk_failures) for source ranges. "
                  "Recover this input/task with its own checkpoint; unknown outcomes are never resent automatically.",
                  file=sys.stderr)
            if trace is not None and trace.directory is not None:
                print(trace._mask_text(f"Checkpoint: {trace.directory / 'execution/checkpoint.json'}"), file=sys.stderr)
            from .models import only_table_fallback_failures
            if (result.analysis and result.analysis["status"] != "complete" and
                    only_table_fallback_failures(result.format_status, result.chunk_failures, result.prose_gaps)):
                from .analysis import only_analysis_review_remains
                if not only_analysis_review_remains(result.analysis):
                    return _incomplete_analysis_exit(args, trace, result.analysis)
            return 4 if result.format_status == "partial_execution" else 2
        if result.prose_gaps:
            print(f"niceextract: partial extraction; {len(result.prose_gaps)} uncovered prose chunk(s). "
                  "See result.json (prose_gaps) for source ranges and recovery state.", file=sys.stderr)
            if trace is not None and trace.directory is not None:
                checkpoint = trace.directory / "execution/checkpoint.json"
                if not targeted and checkpoint.is_file() and any(gap["retry_status"] == "available" for gap in result.prose_gaps):
                    state = _read_state(json.loads(checkpoint.read_bytes()))
                    if state.calls_used < state.max_model_calls:
                        print(trace._mask_text(_resume_command(args, checkpoint)), file=sys.stderr)
                    else:
                        print(f"Cumulative budget exhausted ({state.calls_used}/{state.max_model_calls}). "
                              "An additional recovery call requires an explicitly larger --max-model-calls.",
                              file=sys.stderr)
            return 4
        if result.format_status != "complete":
            print("niceextract: " + result.format_status + "; legal records saved; inspect table_results.rejections.", file=sys.stderr)
            return 2
        if not passes_complete:
            return 2
        if result.analysis is not None and result.analysis["status"] != "complete":
            from .analysis import is_review_only_partial
            if is_review_only_partial(result.analysis):
                print("niceextract: analysis partial; all groups processed, with isolated proposals requiring review. "
                      "Exit code 3 permits explicit batch continuation; it does not mean full acceptance. "
                      "Inspect analysis/analysis.md and analysis/review_groups.json.", file=sys.stderr)
                return 3
            return _incomplete_analysis_exit(args, trace, result.analysis)
        if result.table_fallbacks:
            return 3
        return 0
    except KeyboardInterrupt as exc:
        if trace is not None:
            trace.fail(exc)
        print("niceextract: interrupted; any in-flight call keeps its budget reservation.", file=sys.stderr)
        if trace is not None and trace.directory is not None and (trace.directory / "execution/checkpoint.json").is_file():
            _show_resume(args, trace)
        else:
            print("No execution checkpoint was saved yet.", file=sys.stderr)
        return 130
    except (NiceExtractError, OSError, ValueError) as exc:
        if trace is not None:
            trace.fail(exc)
        message = trace._mask_text(str(exc)) if trace is not None else str(exc)
        if errors is not None:
            errors.append(message if isinstance(exc, (ConfigurationError, UnicodeDecodeError, OSError))
                          else type(exc).__name__)
        print(f"niceextract: {message}", file=sys.stderr)
        if trace is not None and trace.directory is not None:
            print(trace._mask_text(f"Run diagnostics: {trace.directory}"), file=sys.stderr)
            if (trace.directory / "execution/checkpoint.json").is_file():
                _show_resume(args, trace, exc)
            if getattr(exc, "http_details", None):
                print(trace._mask_text(f"HTTP diagnostics: {trace.directory / exc.http_details}"), file=sys.stderr)
            artifact = getattr(exc, "validation_artifact", None)
            if artifact:
                stem = Path(artifact).name.removesuffix(".errors.json")
                print(trace._mask_text(f"Original model output: {trace.directory / 'responses' / (stem + '.txt')}"), file=sys.stderr)
                print(trace._mask_text(f"Validation details: {trace.directory / artifact}"), file=sys.stderr)
        return 1
    finally:
        if progress is not None:
            progress.close()
