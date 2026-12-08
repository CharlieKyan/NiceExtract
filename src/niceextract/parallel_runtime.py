"""One call-wide limit for model requests and a rolling window of documents."""

from __future__ import annotations

from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from threading import Event, Lock

from .errors import ConfigurationError
from .models import ExtractionResult
from .output_names import article_names, article_title, main_table, table_names


_current = ContextVar("extraction_run", default=None)
_job = ContextVar("extraction_job", default=(0, 0))


def validate_concurrency(value):
    if type(value) is not int or value < 1:
        raise ConfigurationError("max_concurrency must be a positive integer.")
    return value


class RequestTurn:
    """A granted worker waits for the coordinator's durable reservation."""

    def __init__(self, run):
        self._run = run
        self._submitted = Event()
        self._call = None
        self._response = Future()

    def send(self, backend, request):
        with self._run._lock:
            if self._run._stopped:
                raise KeyboardInterrupt
            self._call = (backend, request)
            self._submitted.set()
        return self._response

    def release(self):
        self._submitted.set()

    def serve(self, ready):
        with self._run._lock:
            if self._run._stopped:
                ready.set_exception(KeyboardInterrupt())
                return
            self._run._granted.add(self)
        ready.set_result(self)
        self._submitted.wait()
        with self._run._lock:
            self._run._granted.discard(self)
        if self._call is not None and self._response.set_running_or_notify_cancel():
            backend, request = self._call
            _complete(self._response, backend, request)


def _complete(future, backend, request):
    try:
        response = backend.generate(request)
    except BaseException as exc:
        future.set_exception(exc)
    else:
        future.set_result(response)


class ParallelRun:
    def __init__(self, limit):
        self.max_concurrency = validate_concurrency(limit)
        self._pool = ThreadPoolExecutor(max_workers=limit, thread_name_prefix="extract-request")
        self._workers = 0
        self._lock = Lock()
        self._stopped = False
        self._granted = set()
        self._waiters = {}
        self._turns = deque()
        self._initial_share = None
        self._first_requests = Counter()

    def start_papers(self, job_count):
        # Give every starting task a chance before one task fills the whole pool.
        # The first returning request unlocks all spare capacity.
        if job_count > 1:
            self._initial_share = max(1, self.max_concurrency // job_count)

    def submit_request(self, backend, request):
        return self._enqueue(lambda future: _complete(future, backend, request))

    def request_turn(self):
        return self._enqueue(RequestTurn(self).serve)

    def _enqueue(self, operation):
        # Choose a job *before* assigning a free worker. One long paper cannot
        # fill a FIFO pool with its backlog while other papers have ready work.
        key = _job.get()
        future = Future()
        with self._lock:
            if self._stopped:
                raise KeyboardInterrupt
            if key not in self._waiters:
                self._waiters[key] = deque()
                self._turns.append(key)
            self._waiters[key].append((future, copy_context(), operation))
            if self._workers < self.max_concurrency:
                self._workers += 1
                self._pool.submit(self._serve)
        return future

    def _serve(self):
        while True:
            with self._lock:
                key = next((key for key in self._turns if self._initial_share is None
                            or self._first_requests[key] < self._initial_share), None)
                if key is None:
                    self._workers -= 1
                    return
                self._turns.remove(key)
                if self._initial_share is not None:
                    self._first_requests[key] += 1
                queue = self._waiters[key]
                future, context, operation = queue.popleft()
                if queue:
                    self._turns.append(key)
                else:
                    del self._waiters[key]
            if future.set_running_or_notify_cancel():
                context.run(operation, future)
            with self._lock:
                if self._initial_share is not None:
                    self._initial_share = None
                    waiting = sum(len(queue) for queue in self._waiters.values())
                    for _ in range(min(waiting, self.max_concurrency - self._workers)):
                        self._workers += 1
                        self._pool.submit(self._serve)

    def stop(self):
        with self._lock:
            self._stopped = True
            for turn in self._granted:
                turn.release()
            for queue in self._waiters.values():
                for future, *_ in queue:
                    future.cancel()
                    # These cancelled futures will never be claimed by a worker.
                    # Notify concurrent.futures.wait() just as a worker would.
                    future.set_running_or_notify_cancel()
            self._waiters.clear()
            self._turns.clear()

    def close(self):
        # CLI handlers can translate Ctrl+C into an exit code inside the scope.
        # Release a grant even if that handler consumed the exception.
        self.stop()
        self._pool.shutdown(wait=True)


def current_run():
    return _current.get()


@contextmanager
def run_scope(limit):
    validate_concurrency(limit)
    run = current_run()
    if run is not None:
        yield run
        return
    run = ParallelRun(limit)
    token = _current.set(run)
    try:
        yield run
    except BaseException:
        run.stop()
        raise
    finally:
        run.close()
        _current.reset(token)


def generate(backend, request):
    run = current_run()
    if run is None:
        return backend.generate(request)
    return run.submit_request(backend, request).result()


def job_directory(root, document_index, task_index):
    return Path(root) / f"document-{document_index + 1:04d}" / f"task-{task_index + 1:04d}"


def run_jobs(document_count, task_count, max_concurrency, worker, *, prepare=None):
    """Return results in input order. Admit another paper once all its tasks finish."""
    with run_scope(max_concurrency) as run:
        limit = run.max_concurrency
        window = min(4, limit, document_count)
        run.start_papers(min(limit, window * task_count))
        next_document = window
        ready = deque(range(window))
        next_task = [0] * document_count
        remaining = [task_count] * document_count
        results = [None] * (document_count * task_count)
        pending = {}
        # One conversion lane, with one paper of lookahead even for serial replay.
        converter = ThreadPoolExecutor(max_workers=1, thread_name_prefix="prepare-paper") if prepare else None
        prepared = {}
        def prefetch(index):
            if converter and index < document_count and index not in prepared:
                prepared[index] = converter.submit(prepare, index)

        def invoke(document, task):
            token = _job.set((document, task))
            try:
                if converter:
                    return worker(document, task, prepared[document])
                return worker(document, task)
            finally:
                _job.reset(token)

        pool = ThreadPoolExecutor(max_workers=limit, thread_name_prefix="extract-task")
        try:
            for index in range(window + 1):
                prefetch(index)
            while ready or pending:
                while ready and len(pending) < limit:
                    doc = ready.popleft()
                    task = next_task[doc]
                    next_task[doc] += 1
                    if next_task[doc] < task_count:
                        ready.append(doc)
                    future = pool.submit(copy_context().run, invoke, doc, task)
                    pending[future] = (doc, task)
                finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    doc, task = pending.pop(future)
                    results[doc * task_count + task] = future.result()
                    remaining[doc] -= 1
                    if remaining[doc] == 0:
                        prepared.pop(doc, None)
                        if next_document < document_count:
                            ready.append(next_document)
                            next_document += 1
                            prefetch(next_document)
        except BaseException:
            run.stop()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            if converter:
                converter.shutdown(wait=True, cancel_futures=True)
    return results


@dataclass(frozen=True)
class ExtractionJobResult:
    """Zero-based input indices; saved artifacts use the ordinary single-run format."""

    document_index: int
    task_index: int
    status: str
    result: ExtractionResult | None
    output_dir: Path | None
    error: str | None = None
    table_fallbacks: list[dict] = field(default_factory=list)


def parallel_inputs(extract_one):
    @wraps(extract_one)
    def extract(text=None, task=None, *, input_path=None, recursive=False, max_concurrency=None,
                mineru_executable=None, pdf_backend="pipeline", ocr_language="ch", pdf_method="auto", **options):
        from .backends import ReplayBackend
        from .input_paths import default_path_output, discover_inputs, load_source, write_batch
        sources = None
        conversion = dict(executable=mineru_executable, backend=pdf_backend, language=ocr_language, method=pdf_method)
        if input_path is not None:
            if text is not None:
                raise ConfigurationError("Supply either text or input_path.")
            sources = discover_inputs([input_path], recursive, exclude=options.get("output_dir"))
            if sources.folder:
                text = sources.paths
            else:
                text = sources.paths[0]
        elif text is None or recursive or mineru_executable or pdf_backend not in ("auto", "pipeline") or (ocr_language, pdf_method) != ("ch", "auto"):
            raise ConfigurationError("Supply text or use input_path for file options.")
        multi = isinstance(text, (list, tuple)) or isinstance(task, (list, tuple))
        positional_replay = isinstance(options.get("backend"), ReplayBackend)
        if not multi:
            if sources:
                options.update(input_path=text, mineru_executable=mineru_executable, pdf_backend=pdf_backend,
                               ocr_language=ocr_language, pdf_method=pdf_method)
                text = None
            if max_concurrency is None:
                return extract_one(text, task, **options)
            limit = validate_concurrency(max_concurrency)
            with run_scope(1 if positional_replay else limit):
                return extract_one(text, task, **options)

        documents = list(text) if isinstance(text, (list, tuple)) else [text]
        tasks = list(task) if isinstance(task, (list, tuple)) else [task]
        if not documents or not tasks:
            raise ConfigurationError("Supply at least one document and one task.")
        limit = validate_concurrency(4 if max_concurrency is None else max_concurrency)
        if positional_replay:
            limit = 1
        backend = options.get("backend")
        from .automatic import AutomaticBackend
        routes = [route.backend for route in backend.routes.values()] if isinstance(backend, AutomaticBackend) else [backend]
        if any(getattr(route, "_trace", None) is not None for route in routes):
            raise ConfigurationError("A backend-owned trace covers one document/task. Use model selection for multi-run traces.")
        if any(options.get(key) is not None for key in
               ("trace", "resume_from", "recover_format_from", "analysis_resume_from")):
            raise ConfigurationError("Supply an individual document and task for a prior checkpoint or an owned trace.")
        from .dataset_io import run_row_options
        from .errors import TaskValidationError
        from .task_input import resolve_task
        task_inputs = {key: options.pop(key) for key in (
            "columns", "row_definition", "field_list", "prompt_description", "examples", "field_types") if key in options}
        row_options = options.pop("dataset_options", None)
        contracts = []
        for raw_task in tasks:
            try:
                compiled = resolve_task(raw_task, **task_inputs)
                contract = run_row_options(compiled, row_options, options.get("table_subject"))
                contracts.append((compiled, contract, None))
            except (ConfigurationError, TaskValidationError, ValueError) as exc:
                contracts.append((None, None, str(exc)))
        root = options.pop("output_dir", None)
        labels = [compiled.name if compiled is not None else f"task-{i+1}" for i, (compiled, _, _) in enumerate(contracts)]
        if sources:
            from .diagnostics import RunTrace
            from .pipeline import _model_environment

            batch_trace = RunTrace(None)
            _model_environment(options.get("env_file"), batch_trace, options.get("api_key"),
                               options.get("api_key_env"), options.get("model_options"), options.get("fallback"))
            batch_trace.add_secrets(*(getattr(route, "_api_key", None) for route in routes))
            labels = [batch_trace._mask_text(label) for label in labels]
        if sources and root is None:
            root = default_path_output(input_path, labels)
            root.mkdir(parents=True, exist_ok=False)
        elif root is not None:
            from .run_output import prepare_run_directory
            root = prepare_run_directory(root)

        if sources:
            task_folders = table_names(labels)
            titles = {p: batch_trace._mask_text(article_title(p)) for p in documents}
            articles = article_names(documents, titles=titles, parent=root, child_names=task_folders)
            write_batch(root, sources, [], trace=batch_trace)

        def prepare(di):
            return load_source(documents[di], root / articles[di] / "source", **conversion)

        def worker(di, ti, source=None):
            from .document_routing import table_fallbacks
            from .documents import Document
            from .structure import build_structure

            if sources:
                output = root / articles[di] / task_folders[ti]
            else:
                # In-memory strings have no filenames and retain their positional layout.
                output = job_directory(root, di, ti) if root is not None else None
            compiled, contract, error = contracts[ti]
            if error:
                return ExtractionJobResult(di, ti, "failed", None, output, error)
            if source is not None:
                try:
                    document = source.result()
                except (ConfigurationError, OSError, ValueError) as exc:
                    return ExtractionJobResult(di, ti, "failed", None, output, str(exc))
                except Exception as exc:
                    return ExtractionJobResult(di, ti, "failed", None, output, f"Source preparation: {type(exc).__name__}")
            else:
                document = documents[di]
            try:
                result = extract_one(document, compiled, output_dir=output, dataset_options=contract, **options)
            except Exception as exc:
                # Arbitrary backend exception messages can contain raw headers and credentials.
                error = type(exc).__name__
                if sources and output and (output / "diagnostics/error.json").is_file():
                    error += "; see diagnostics/error.json in the task output."
                tables = []
                if options.get("table_mode", "auto") == "auto" and isinstance(document, (str, Document)):
                    text = document.text if isinstance(document, Document) else document
                    structure = document.structure if isinstance(document, Document) else None
                    try:
                        tables = table_fallbacks(structure or build_structure(text), "auto")
                    except (ValueError, TypeError):
                        # Unreadable text or invalid structure was itself a job failure.
                        # Reporting it must not stop the other documents.
                        pass
                return ExtractionJobResult(di, ti, "failed", None, output, error, tables)
            tables = [{k: v for k, v in table.items() if k != "candidates"} for table in result.table_fallbacks]
            complete = (result.format_status == "complete" and not result.prose_gaps
                        and (result.analysis is None or result.analysis.get("status") == "complete"))
            status = "complete" if complete else "partial"
            if complete and tables:
                status = "review_required"
            if result.format_status in {"failed_execution", "format_error"}:
                status = "failed"
            return ExtractionJobResult(di, ti, status, result, output, table_fallbacks=tables)

        prepare_sources = sources and any(error is None for _, _, error in contracts)
        results = run_jobs(len(documents), len(tasks), limit, worker, prepare=prepare if prepare_sources else None)
        if sources:
            write_batch(root, sources, [{"document_index": r.document_index, "task_index": r.task_index,
                                        "input": str(sources.paths[r.document_index]), "output_dir": str(r.output_dir),
                                        "article_title": titles[sources.paths[r.document_index]],
                                        "task": labels[r.task_index], "table_label": labels[r.task_index],
                                        **main_table(r.output_dir),
                                        "status": r.status, "error": r.error,
                                        **({"table_fallbacks": r.table_fallbacks} if r.table_fallbacks else {})}
                                       for r in results], trace=batch_trace)
        return results

    return extract
