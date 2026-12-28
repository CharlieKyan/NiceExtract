"""Drive chunk coroutines on one coordinator, offloading only backend calls."""

from collections import deque
from concurrent.futures import FIRST_COMPLETED, wait

from .errors import NiceExtractError, BackendError
from .parallel_runtime import current_run, generate


def receive_response(job, future):
    try:
        response = future.result()
    except NiceExtractError as exc:
        return job.throw(exc)
    except Exception:
        # A custom model adapter can raise arbitrary errors containing private
        # request data. The failed chunk remains attributable without that text.
        return job.throw(BackendError("The model adapter failed during generation.", code="adapter_error"))
    return job.send(response)


def run_inline(job, *, isolate_adapter_errors=False):
    """Run the same chunk protocol synchronously, preserving default failures."""
    run = current_run()
    if run is not None:
        previous = None
        while True:
            turn = run.request_turn().result()
            try:
                call = next(job) if previous is None else receive_response(job, previous)
                previous = turn.send(*call)
            except StopIteration as done:
                return done.value
            finally:
                turn.release()
            # Never hold a second worker while the first request is outstanding.
            wait([previous])
    try:
        call = next(job)
        while True:
            try:
                response = generate(*call)
            except Exception as exc:
                if isolate_adapter_errors and not isinstance(exc, NiceExtractError):
                    exc = BackendError("The model adapter failed during generation.", code="adapter_error")
                call = job.throw(exc)
            else:
                call = job.send(response)
    except StopIteration as done:
        return done.value


def dispatch_chunks(keys, start, record_failure, *, positional_replay, isolate_inline, keep_completed=False):
    """Each job yields (backend, request) and returns (completed value, children)."""
    ready = deque(keys)
    run = current_run()
    if run is None:
        completed = False
        while ready:
            key = ready.popleft()
            try:
                value, children = run_inline(start(key), isolate_adapter_errors=bool(isolate_inline(key)))
            except BackendError as exc:
                if not isolate_inline(key) and not (keep_completed and completed and exc.code == "call_budget_exhausted"):
                    raise
                record_failure(key, exc)
                continue
            ready.extendleft(reversed(children))
            if value is not None:
                completed = True
                yield value
        return

    limit = 1 if positional_replay else run.max_concurrency
    turns = {}
    requests = {}
    resumed = deque()
    try:
        while ready or resumed or turns or requests:
            while (resumed or ready) and len(turns) + len(requests) < limit:
                if resumed:
                    work = resumed.popleft()
                else:
                    key = ready.popleft()
                    work = (key, start(key), None)
                turns[run.request_turn()] = work
            done, _ = wait([*turns, *requests], return_when=FIRST_COMPLETED)
            for future in list(requests):
                if future in done:
                    key, job = requests.pop(future)
                    resumed.append((key, job, future))
            for grant in list(turns):
                if grant not in done:
                    continue
                key, job, previous = turns.pop(grant)
                turn = grant.result()
                value = None
                try:
                    # Only this thread advances the ledger and writes its checkpoint.
                    # A queued task has no reservation until a worker is available.
                    call = next(job) if previous is None else receive_response(job, previous)
                    requests[turn.send(*call)] = (key, job)
                except StopIteration as completed:
                    value, children = completed.value
                    ready.extendleft(reversed(children))
                except BackendError as exc:
                    record_failure(key, exc)
                finally:
                    turn.release()
                if value is not None:
                    yield value
    finally:
        for grant in turns:
            if not grant.cancel() and not grant.cancelled():
                grant.result().release()
        if requests:
            wait(requests)
