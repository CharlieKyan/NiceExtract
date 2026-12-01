"""Benchmark a real local parser with the synthetic mineru_acceptance_fixture.

Run each mode in a fresh interpreter. Requires psutil for process-tree memory.
Peak RSS sums the working sets of the parent and descendants, including shared
pages. Optional NVIDIA readings are *whole-device* usage above starting usage.
The delayed empty replay measures scheduling only. Inspect converted bundles
against expected.json separately to evaluate parsing quality.
"""

import argparse
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import psutil

from attestextract import extract
from attestextract.input_paths import load_source
from attestextract.models import BackendResponse


class DelayedReplay:
    name = "mineru-acceptance"
    mode = "replay"

    def __init__(self, delay):
        self.delay = delay

    def generate(self, request):
        time.sleep(self.delay)
        return BackendResponse(text='{"records":[]}', model=self.name)


def gpu_usage():
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        values = subprocess.check_output(
            [smi, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL, text=True, timeout=3,
        )
        return sum(int(value) for value in values.splitlines())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def monitor(stop, stats, output, start, initial_gpu):
    parent = psutil.Process()
    while not stop.is_set():
        if stats["first_result_s"] is None and any(output.glob("document-*/task-*/result.json")):
            stats["first_result_s"] = round(time.perf_counter() - start, 2)
        rss = 0
        for proc in [parent, *parent.children(recursive=True)]:
            try:
                rss += proc.memory_info().rss
            except psutil.Error:
                continue
        stats["tree_peak_rss_mib"] = max(stats["tree_peak_rss_mib"], round(rss / 2**20))
        if initial_gpu is not None:
            used = gpu_usage()
            if used is not None:
                stats["device_peak_delta_mib"] = max(stats["device_peak_delta_mib"], used - initial_gpu)
        stop.wait(.25)


def run(args):
    papers = args.fixtures / "papers"
    task = {"name": "synthetic", "description": "Report labelled samples.",
            "record_types": {"sample": {"fields": {"name": {"type": "string", "required": True}},
                                        "identity_fields": ["name"]}}}
    backend = DelayedReplay(args.delay)
    if args.output.exists():
        raise FileExistsError("Choose a fresh run directory.")
    run = args.output / "jobs"
    initial_gpu = gpu_usage()
    start = time.perf_counter()
    stats = {"backend": args.backend, "method": args.method, "schedule": args.schedule, "replay_delay_s": args.delay,
             "tree_peak_rss_mib": 0, "device_peak_delta_mib": 0 if initial_gpu is not None else None,
             "first_result_s": None}
    stop = threading.Event()
    watcher = threading.Thread(target=monitor, args=(stop, stats, run, start, initial_gpu))
    watcher.start()
    try:
        if args.schedule == "overlap":
            inputs = dict(input_path=papers, mineru_executable=args.mineru, pdf_backend=args.backend,
                          pdf_method=args.method)
        else:
            docs = [load_source(path, args.output / "converted" / path.stem, executable=args.mineru,
                                backend=args.backend, method=args.method) for path in sorted(papers.glob("*.pdf"))]
            inputs = dict(text=docs)
        jobs = extract(**inputs, task=task, backend=backend, backend_identity="synthetic-acceptance",
                       output_dir=run, max_concurrency=1, progress="quiet")
        stats["jobs"] = [{"status": job.status, "error": job.error} for job in jobs]
    finally:
        stop.set()
        watcher.join()
        stats["elapsed_s"] = round(time.perf_counter() - start, 2)
        if stats["first_result_s"] is None and any(run.glob("document-*/task-*/result.json")):
            stats["first_result_s"] = stats["elapsed_s"]
        args.output.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(stats, ensure_ascii=False, indent=2)
        (args.output / "benchmark.json").write_text(payload, encoding="utf-8")
        print(payload)
    return all(job.status == "complete" for job in jobs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--backend", choices=["pipeline", "hybrid-engine"], required=True)
    parser.add_argument("--method", choices=["auto", "txt", "ocr"], default="auto")
    parser.add_argument("--schedule", choices=["barrier", "overlap"], required=True)
    parser.add_argument("--mineru", type=Path, required=True)
    parser.add_argument("--delay", type=float, default=1.0)
    raise SystemExit(0 if run(parser.parse_args()) else 1)
