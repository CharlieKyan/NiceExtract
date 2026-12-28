"""Run comparable, isolated first passes over Markdown documents."""

import json
from pathlib import Path

from .diagnostics import RunTrace
from .envconfig import load_env_file
from .errors import ConfigurationError
from .first_read import STRATEGIES, TABLE_POLICIES, VIEWS, first_read
from .first_read_audit import compare_views
from .pipeline import load_task


def add_parser(commands):
    parser = commands.add_parser("first-read", help="Compare Markdown reading strategies before recovery")
    parser.add_argument("--task", type=Path, required=True)
    parser.add_argument("--input", type=Path, nargs="+", required=True, help="Markdown files or folders")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--strategy", choices=(*STRATEGIES, "all"), default="original")
    parser.add_argument("--table-policy", choices=TABLE_POLICIES, default="native",
                        help="Keep each strategy's default, read tables separately, or read them inline")
    parser.add_argument("--table-data-rows", type=int, help="Limit data rows per separate table answer")
    parser.add_argument("--retry-tables-from", type=Path, help="Retry only failed table batches of a prior first read")
    parser.add_argument("--view", choices=(*VIEWS, "all"), default="direct")
    parser.add_argument("--numeric-focus-from", type=Path, metavar="PATH",
                        help="With --view facts, select jobs from one prior direct run directory")
    parser.add_argument("--max-calls", type=int, help="Reject the entire batch before dispatch if exceeded")
    _reading_options(parser)
    review = commands.add_parser("review-descriptions", help="Discover or independently check prose descriptions")
    review.add_argument("--task", type=Path, required=True)
    review.add_argument("--input", type=Path, required=True, help="One original Markdown file")
    review.add_argument("--output-dir", type=Path, required=True)
    review.add_argument("--prior", type=Path, help="Trusted original/descriptions directory to review")
    review.add_argument("--resolve-from", type=Path, help="Trusted description review directory for targeted follow-up")
    review.add_argument("--batch-size", type=int, default=8)
    _reading_options(review)
    link = commands.add_parser("compare-evidence", help="Compare projections over a saved original direct read")
    link.add_argument("--input", type=Path, required=True)
    link.add_argument("--task", type=Path, required=True)
    link.add_argument("--prior", type=Path, required=True, help="Original direct first-read directory")
    link.add_argument("--output-dir", type=Path, required=True)
    link.add_argument("--context-tokens", type=int, default=128000)
    link.add_argument("--output-tokens", type=int, default=16384)
    link.add_argument("--model-id", help="Enable the optional semantic arm. Omit for offline comparison")
    link.add_argument("--review-observations", action="store_true", help="Compare targeted observation repairs")
    link.add_argument("--reread", action="store_true", help="Also send indexed Markdown for independent rereading")
    link.add_argument("--recover-evidence", choices=("reuse", "context", "coverage", "grounded", "reconciled"),
                      help="With --reread, recover evidence, check coverage, ground or reconcile observations")
    link.add_argument("--base-url")
    from .compare_evidence import REFINEMENTS
    link.add_argument("--refine", action="append", choices=REFINEMENTS, default=[],
                      help="Optional research checks on the reconciled result. Repeat for separate axes.")
    link.add_argument("--api-key-env")
    link.add_argument("--env-file", type=Path)
    link.add_argument("--check", action="store_true", help="Validate and plan only, without a provider")


def run_comparison(args, trace):
    from .compare_evidence import compare_evidence
    from .json_validation import load_json

    if not args.input.is_file() or args.input.suffix.lower() not in (".md", ".markdown"):
        raise ConfigurationError("Supply one original Markdown file.")
    if not args.check and args.env_file:
        trace.add_env_secrets(load_env_file(args.env_file), args.api_key_env)
    prior = {key: load_json((args.prior / name).read_text(encoding="utf-8-sig"))
             for key, name in (("result", "result.json"), ("audit", "initial-audit.json"), ("plan", "initial-plan.json"))}
    result = compare_evidence(
        args.input.read_bytes().decode("utf-8-sig"), load_task(args.task), prior, model=args.model_id,
        review_observations=args.review_observations, reread=args.reread,
        recover_evidence=args.recover_evidence, refinements=args.refine,
        api_key_env=args.api_key_env, env_file=args.env_file, base_url=args.base_url, output_dir=args.output_dir,
        secrets=trace._secrets, check=args.check, context_tokens=args.context_tokens, output_tokens=args.output_tokens)
    print(json.dumps({k: result[k] for k in ("counts", "invocations", "semantic_status", "frozen_sha256")}))
    return 0 if args.check else 3


def _reading_options(parser):
    parser.add_argument("--context-tokens", type=int, default=128000)
    parser.add_argument("--output-tokens", type=int, default=8192)
    parser.add_argument("--max-chunk-chars", type=int, default=6000)
    parser.add_argument("--model-id")
    parser.add_argument("--base-url")
    parser.add_argument("--api-key-env")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--check", action="store_true", help="Save plans offline without loading credentials")


def run_descriptions(args, trace):
    from .json_validation import load_json
    from .qualitative import review_descriptions

    if not args.input.is_file() or args.input.suffix.lower() not in (".md", ".markdown"):
        raise ConfigurationError("Supply one Markdown file to review-descriptions.")
    if not args.check and args.env_file:
        trace.add_env_secrets(load_env_file(args.env_file), args.api_key_env)
    prior = None
    if args.prior is not None:
        prior = {"plan": load_json((args.prior / "initial-plan.json").read_text(encoding="utf-8-sig")),
                 "result": load_json((args.prior / "result.json").read_text(encoding="utf-8-sig"))}
    resolve = None
    if args.resolve_from is not None:
        resolve = load_json((args.resolve_from / "result.json").read_text(encoding="utf-8-sig"))
    report = review_descriptions(
        args.input.read_bytes().decode("utf-8-sig"), load_task(args.task), prior=prior,
        check=args.check, output_dir=args.output_dir, model=args.model_id, base_url=args.base_url,
        env_file=args.env_file, api_key_env=args.api_key_env, secrets=trace._secrets,
        context_tokens=args.context_tokens, output_tokens=args.output_tokens,
        max_chunk_chars=args.max_chunk_chars, batch_size=args.batch_size, resolve_from=resolve)
    summary = {k: v for k, v in report.items() if k not in ("claims", "jobs", "review_groups")}
    print(json.dumps(trace._mask(summary), ensure_ascii=False, indent=2))
    return 0 if args.check else 3


def _inputs(paths):
    files = []
    for path in paths:
        items = sorted(path.iterdir()) if path.is_dir() else [path]
        for item in items:
            if item.is_file() and item.suffix.lower() in (".md", ".markdown"):
                files.append(item.resolve())
            elif item == path:
                raise ConfigurationError("first-read accepts only existing Markdown files or folders.")
    if not files or len(files) != len(set(files)):
        raise ConfigurationError("Supply a nonempty set of distinct Markdown files.")
    return files


def _direct_report(args):
    path = args.numeric_focus_from or args.retry_tables_from
    if path is None:
        return None
    if args.retry_tables_from and (args.numeric_focus_from or "all" in (args.strategy, args.view)):
        raise ConfigurationError("Table retries require one strategy and view without numeric focus.")
    if args.numeric_focus_from and (args.view != "facts" or args.strategy == "all"):
        raise ConfigurationError("--numeric-focus-from requires --view facts and one strategy.")
    if path.is_file() and path.name == "initial-audit.json":
        path = path.parent
    try:
        return {key: json.loads((path / f"initial-{key}.json").read_text(encoding="utf-8-sig"))
                for key in ("plan", "audit")}
    except (OSError, ValueError) as exc:
        raise ConfigurationError("Supply a first read with initial-plan.json and initial-audit.json.") from exc


def _schedule(args, root, task, settings, focus_from):
    strategies = STRATEGIES if args.strategy == "all" else [args.strategy]
    views = list(VIEWS) if args.view == "all" else [args.view]
    files = _inputs(args.input)
    if (focus_from is not None or args.retry_tables_from) and len(files) != 1:
        raise ConfigurationError("Targeted reading requires one source document.")
    for i, path in enumerate(files, 1):
        text = path.read_bytes().decode("utf-8-sig")
        for strategy in strategies:
            for view in views:
                directory = root / f"document-{i:04d}" / strategy / view
                planned = first_read(text, task, strategy=strategy, view=view, check=True,
                                     api_key_env=args.api_key_env, focus_from=focus_from,
                                     output_dir=directory if args.check else None, **settings)["plan"]
                yield {"source": path.name, "source_sha256": planned["source_sha256"],
                       "task_sha256": planned["task_sha256"], "strategy": strategy, "view": view,
                       "directory": directory.relative_to(root).as_posix(), "jobs": len(planned["jobs"]),
                       "planned_calls": planned["planned_calls"],
                       "skipped_by_focus": sum(j["status"] == "skipped_by_focus" for j in planned["jobs"]),
                       "overflows": sum(j["status"] == "context_overflow" for j in planned["jobs"])}, text


def run(args, trace):
    if not args.check and not args.model_id:
        raise ConfigurationError("Supply --model-id for execution or --check for offline planning.")
    if args.max_calls is not None and args.max_calls < 0:
        raise ConfigurationError("--max-calls must be nonnegative.")
    if not args.check and args.env_file:
        trace.add_env_secrets(load_env_file(args.env_file), args.api_key_env)
    task = load_task(args.task)
    root = args.output_dir
    batch = RunTrace(root, secrets=trace._secrets)
    settings = dict(context_tokens=args.context_tokens, output_tokens=args.output_tokens,
                    table_policy=args.table_policy, table_data_rows=args.table_data_rows,
                    max_chunk_chars=args.max_chunk_chars)
    try:
        focus_from = _direct_report(args)
        if args.retry_tables_from:
            settings["retry_tables_from"], focus_from = focus_from, None
        schedule = list(_schedule(args, root, task, settings, focus_from))
        rows = [row for row, _ in schedule]
        calls = sum(r["planned_calls"] for r in rows)
        partial = False
        summary = {"mode": "check" if args.check else "initial", "planned_calls": calls,
                   "model_id": args.model_id, "runs": rows,
                   "limits": {k: v for k, v in settings.items() if k != "retry_tables_from"}}
        if args.check:
            summary["network_calls"] = 0
            batch.checked(trace._mask(summary))
        else:
            if args.max_calls is not None and calls > args.max_calls:
                raise ConfigurationError(f"Batch needs {calls} calls, above --max-calls. No requests sent.")
            batch.write_json("schedule.json", trace._mask(summary))
            audits = {}
            for row, text in schedule:
                path = root / row["directory"]
                report = first_read(text, task, strategy=row["strategy"], view=row["view"],
                                    model=args.model_id, base_url=args.base_url, env_file=args.env_file,
                                    api_key_env=args.api_key_env, source_name=row["source"], focus_from=focus_from,
                                    output_dir=path, max_calls=row["planned_calls"], secrets=trace._secrets, **settings)
                audit = report["audit"]
                row.update(status=report["status"], job_statuses=audit["job_statuses"],
                           cell_statuses=audit["cell_statuses"], deferred=audit["deferred_count"],
                           attempts=report["result"]["run"]["request_attempts"],
                           usage=audit["usage"], elapsed_seconds=audit["elapsed_seconds"], cost=audit["cost"])
                audits.setdefault(path.parent, []).append(audit)
                batch.write_json("summary.json", trace._mask(summary), atomic=True)
                if any(r.get("code") in {"authentication_error", "billing_error"} for r in audit["jobs"]):
                    raise ConfigurationError("Cannot continue this batch. Check provider authentication and billing.")
            for directory, group in audits.items():
                target = (directory / "views.json").relative_to(root)
                batch.write_json(target.as_posix(), trace._mask(compare_views(group)))
            partial = any(r["status"] not in ("complete", "needs_check") for r in rows)
            review = any(r["status"] == "needs_check" for r in rows)
            batch.finish(trace._mask({**summary, "format_status": "partial_execution" if partial else "complete"}),
                         review_pending=review)
        print(json.dumps(trace._mask(summary), ensure_ascii=False, indent=2))
        return 3 if not args.check and (partial or review) else 0
    except (Exception, KeyboardInterrupt) as exc:
        batch.fail(exc)
        raise
