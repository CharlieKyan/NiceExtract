"""Thread coordination tested independently of model latency."""

from concurrent.futures import wait
from threading import Barrier, Event, Lock, Thread

import pytest

from attestextract.errors import ConfigurationError
from attestextract.parallel_runtime import current_run, run_jobs, run_scope


def test_window_rolls_past_a_slow_paper_without_opening_every_paper():
    release_first = Event()
    admit_fifth = Event()
    order = []
    lock = Lock()

    def job(doc, task):
        assert current_run().max_concurrency == 4
        with lock:
            order.append(("start", doc, task))
            if doc >= 4:
                finished = [d for event, d, _ in order if event == "end"]
                assert any(finished.count(previous) == 2 for previous in range(1, 4))
        if doc == 0:
            assert release_first.wait(10)
        if doc == 4:
            admit_fifth.set()
        with lock:
            order.append(("end", doc, task))
        return doc, task

    results = []
    thread = Thread(target=lambda: results.extend(run_jobs(6, 2, 4, job)))
    thread.start()
    try:
        assert admit_fifth.wait(10)
    finally:
        release_first.set()
        thread.join(10)
    assert results == [(doc, task) for doc in range(6) for task in range(2)]


@pytest.mark.parametrize("value", [True, 0, -1, 0.5])
def test_invalid_limits(value):
    with pytest.raises(ConfigurationError):
        with run_scope(value):
            pass


def test_nested_scope_shares_slots_and_cancel_stops_new_requests():
    started, release = Event(), Event()

    class SlowBackend:
        def generate(self, request):
            started.set()
            assert release.wait(5)

    with run_scope(1) as outer, run_scope(8) as inner:
        assert outer is inner
        active = inner.submit_request(SlowBackend(), None)
        try:
            assert started.wait(5)
            queued = inner.submit_request(SlowBackend(), None)
            outer.stop()
            assert queued.cancelled() and wait([queued], timeout=1).done == {queued}
            with pytest.raises(KeyboardInterrupt):
                inner.submit_request(None, None)
        finally:
            release.set()
            active.result(timeout=5)
    assert current_run() is None


def test_another_papers_request_gets_a_turn_before_a_long_backlog():
    busy = Event()
    queued = Event()
    release = Event()
    order = []
    lock = Lock()

    class Backend:
        def generate(self, name):
            with lock:
                order.append(name)
                if len(order) == 2:
                    busy.set()
            assert release.wait(5)
            return name

    backend = Backend()

    class ReadyBackend:
        def generate(self, request):
            return None

    def work(doc, task):
        run = current_run()
        # Exercise steady-state fairness after the initial per-task allocation.
        run.submit_request(ReadyBackend(), None).result(timeout=5)
        if doc == 0:
            jobs = [run.submit_request(backend, f"A{i}") for i in range(10)]
            queued.set()
        else:
            assert busy.wait(5) and queued.wait(5)
            jobs = [run.submit_request(backend, "B")]
            release.set()
        return [job.result() for job in jobs]

    outputs = run_jobs(2, 1, 2, work)
    assert outputs[1] == ["B"]
    assert order.index("B") <= 4


def test_first_requests_spread_across_papers_and_tasks():
    first_four = Barrier(4)
    seen = []
    lock = Lock()

    class Backend:
        def generate(self, key):
            with lock:
                seen.append(key)
                first = len(seen) <= 4
            if first:
                first_four.wait(5)

    backend = Backend()

    def job(doc, task):
        calls = [current_run().submit_request(backend, (doc, task)) for _ in range(4)]
        for call in calls:
            call.result(timeout=6)

    run_jobs(2, 2, 4, job)
    assert set(seen[:4]) == {(0, 0), (0, 1), (1, 0), (1, 1)}


def test_stop_releases_a_granted_worker_before_the_coordinator_can_send():
    with run_scope(1) as run:
        turn = run.request_turn().result(timeout=5)
        run.stop()
        with pytest.raises(KeyboardInterrupt):
            turn.send(None, None)
        closing = Thread(target=run.close, daemon=True)
        closing.start()
        closing.join(2)
        if closing.is_alive():
            turn.release()
            pytest.fail("A granted worker kept waiting after cancellation")
