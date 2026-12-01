"""Compare serial and concurrent extract() against a delayed loopback HTTP server.

Run with an installed attestextract package. The four fixtures in examples/parallel
are synthetic. Pass --fixtures if running this script outside the checkout.
"""

import argparse
from collections import Counter
from contextlib import contextmanager
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
import json
import math
from pathlib import Path
import re
import tempfile
from threading import Barrier, Thread
import time

from attestextract import ContextOptions, Document, ExecutionOptions, extract


PK = "grid_parameter_unique_id"
GRID_FIELDS = ("grid_parameter_basin_name", "grid_parameter_block_name",
               "grid_type", "grid_dimensions", "grid_count")
TASKS = ("basin_layers", "grid_parameters")
OVERLAP_CASES = ("documents", "target tables within one document", "prose chunks within one target",
                 "source tables within one target")
BASINS = ("Cobalt Basin", "Amber Basin")
LAYERS = (("Cedar Layer", "Pine Layer"), ("Elm Layer", "Ash Layer"))
GRIDS = ((("East Block", "Cartesian", "4 x 3 x 2", "24"),
          ("East Block", "Local refinement", "8 x 3 x 2", "48")),
         (("West Block", "Radial", "5 x 2 x 2", "20"),
          ("West Block", "Nested grid", "5 x 4 x 2", "40")))


def reply(prompt):
    """Emit literal fixture answers under the actual prose or table protocol."""
    task = prompt["task"]["name"]
    if "table" in prompt:
        table = prompt["table"]
        cells = sorted((c for c in table["entries"] if c.get("row") == 1),
                       key=lambda c: c["column"])
        basin = cells[0]["quote"].strip()
        source_id = table["table_id"]
        records = []
        if task == "grid_parameters":
            fields = {PK: {"value": None, "sources": []}}
            for field, cell in zip(GRID_FIELDS, cells, strict=True):
                value = cell["quote"].strip()
                citation = {"ref": cell["ref"], "quote": value, "offset": cell["quote"].index(value)}
                fields[field] = {"value": value, "sources": [citation], "relation": "row"}
            fields["grid_count"]["relation"] = "anchor"
            records.append({"record_id": "grid", "record_type": task, "fields": fields,
                            "anchors": fields["grid_count"]["sources"], "scope": "individual", "scope_sources": []})
    else:
        text = prompt["source"].strip()
        match = re.fullmatch(r"(\w+ Basin) contains (\w+ Layer)\.", text)
        if not match:
            raise ValueError(f"Unexpected synthetic prose {text!r}")
        basin, layer = match.groups()
        source_id = "prose-" + layer.split()[0]
        records = []
        if task == "basin_layers":
            fields = {"basin": basin, "layer": layer}
            records.append({"record_type": "basin_layer", "values": fields, "quotes": fields})
    return (basin, task, source_id), {"records": records}


class LoopbackServer(ThreadingHTTPServer):
    request_queue_size = 32


@contextmanager
def endpoint(delay, *, synchronize_pair=False):
    events = []
    errors = []
    # Focused checks hold the first HTTP response until the second POST arrives.
    # A serial implementation times out. The timed comparison never uses this gate.
    barrier = Barrier(2, timeout=20) if synchronize_pair else None
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            start = time.perf_counter()
            try:
                if self.path != "/v1/chat/completions":
                    raise ValueError(f"Unexpected request path {self.path}")
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                key, response = reply(json.loads(payload["messages"][-1]["content"]))
                if barrier is not None:
                    barrier.wait()
                time.sleep(delay)
                data = json.dumps({"model": payload["model"], "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(response)}}]}).encode()
                events.append((*key, start, time.perf_counter()))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as error:
                errors.append(repr(error))
                self.send_error(500)

        def log_message(self, *_):
            pass

    with LoopbackServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", events, errors
        finally:
            server.shutdown()
            thread.join()


def check_results(items, documents):
    assert [(i.document_index, i.task_index) for i in items] == [(d, t) for d in range(2) for t in range(2)]
    snapshots = []
    rows = []
    for item in items:
        assert item.status == "complete" and item.result is not None, (item.status, item.error, item.output_dir)
        doc, task = item.document_index, TASKS[item.task_index]
        result = item.result
        text = documents[doc].text
        assert result.task.name == task and result.source.sha256 == documents[doc].text_sha256
        assert result.format_status == "complete" and len(result.table_results) == 2
        assert all(not table.rejections for table in result.table_results)
        if task == "basin_layers":
            pairs = [(c.fields["basin"].value, c.fields["layer"].value) for c in result.candidates]
            assert pairs == [(BASINS[doc], layer) for layer in LAYERS[doc]]
            assert all(not table.candidates for table in result.table_results)
            for candidate in result.candidates:
                for field in candidate.fields.values():
                    evidence = field.evidence
                    assert text[evidence.start:evidence.end] == evidence.quote == field.value
        else:
            assert not result.candidates
            for position, table in enumerate(result.table_results):
                candidate, = table.candidates
                fields = candidate["fields"]
                assert fields[PK]["value"] is None and not fields[PK]["sources"]
                values = tuple(fields[field]["value"] for field in GRID_FIELDS)
                assert values == (BASINS[doc], *GRIDS[doc][position])
                for field in GRID_FIELDS:
                    citation, = candidate["resolved_fields"][field]
                    assert text[citation["selected_start"]:citation["selected_end"]] == fields[field]["value"]
                # Example application-owned primary key after extraction in original table order.
                rows.append({"document": documents[doc].source_name, PK: f"GRID-{position + 1:03}",
                             **dict(zip(GRID_FIELDS, values))})
        snapshot = result.model_dump(mode="json")
        del snapshot["run"]["elapsed_seconds"]
        for table in snapshot["table_results"]:
            del table["response"]["elapsed_seconds"]
        snapshots.append(snapshot)
    return snapshots, rows


def measure(limit, documents, tasks, root, delay, *, synchronize_pair=False):
    with endpoint(delay, synchronize_pair=synchronize_pair) as (url, events, errors):
        start = time.perf_counter()
        items = extract(text=documents, task=tasks, max_concurrency=limit, output_dir=root,
                        model="qwen:qwen-plus", api_key="synthetic", api_key_env="SYNTHETIC_KEY",
                        base_url=url, progress="quiet",
                        model_options={"structured_output": "off", "max_attempts": 1},
                        context=ContextOptions(mode="none"), max_chunk_chars=40,
                        execution=ExecutionOptions(adaptive_chunking=False))
        elapsed = time.perf_counter() - start
    events.sort(key=lambda e: e[3])
    peak = max((sum(a <= event[3] < b for *_, a, b in events) for event in events), default=0)
    overlaps = {}
    for left, right in combinations(events, 2):
        if left[:3] != right[:3] and right[3] < left[4]:
            if left[0] != right[0]:
                category = OVERLAP_CASES[0]
            elif left[1] != right[1]:
                category = OVERLAP_CASES[1]
            elif left[2].startswith("prose") and right[2].startswith("prose"):
                category = OVERLAP_CASES[2]
            elif left[2].startswith("table") and right[2].startswith("table"):
                category = OVERLAP_CASES[3]
            else:
                continue
            overlaps.setdefault(category, [list(left[:3]), list(right[:3])])
    timeline = [{"document": doc, "target": task, "source": source,
                 "start_s": round(a - start, 4), "end_s": round(b - start, 4)}
                for doc, task, source, a, b in events]
    print(f"limit={limit}  requests={len(events)}  peak={peak}  total={elapsed:.3f}s")
    for event in timeline:
        print("  {start_s:6.3f}..{end_s:6.3f}s  {document} | {target} | {source}".format(**event))
    report = {"seconds": elapsed, "requests": len(events), "peak": peak, "overlaps": overlaps,
              "timeline": timeline, "errors": errors}
    (root / "http_timeline.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    assert not errors and peak <= limit, report
    return report, items


def timed_comparison(limit, documents, tasks, root, delay):
    report, items = measure(limit, documents, tasks, root, delay)
    expected = [(basin, task, source) for d, basin in enumerate(BASINS) for task in TASKS
                for source in ("table-0001", "table-0002", *("prose-" + layer.split()[0] for layer in LAYERS[d]))]
    observed = [(row["document"], row["target"], row["source"]) for row in report["timeline"]]
    assert Counter(observed) == Counter(expected), observed
    values, rows = check_results(items, documents)
    return report, values, rows


def focused_checks(missing, documents, tasks, root, delay):
    # Each scenario has exactly two possible POSTs and uses the same extract() entry.
    paragraphs = [document.text.strip().split("\n\n") for document in documents]
    first = paragraphs[0]
    cases = (
        ([paper[0] for paper in paragraphs], tasks[:1]),
        ([first[0]], tasks),
        (["\n\n".join(first[:2])], tasks[:1]),
        (["\n\n".join(first[2:])], tasks[1:]),
    )
    reports = {}
    for index, (category, (sources, selected_tasks)) in enumerate(zip(OVERLAP_CASES, cases, strict=True)):
        if category in missing:
            report, items = measure(8, sources, selected_tasks, root / f"focused-{index + 1}", delay,
                                    synchronize_pair=True)
            assert all(item.status == "complete" for item in items), items
            assert category in report["overlaps"] and report["requests"] == report["peak"] == 2, report
            reports[category] = report
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=Path(__file__).resolve().parents[1] / "examples/parallel")
    parser.add_argument("--output-dir", type=Path, help="New directory for both runs and the measured report.")
    parser.add_argument("--delay", type=float, default=0.4, help="Simulated service delay per POST, in seconds.")
    args = parser.parse_args()
    if not math.isfinite(args.delay) or args.delay <= 0:
        parser.error("--delay must be finite and positive")
    documents = [Document.from_text(path.read_text(encoding="utf-8"), source_name=path.name,
                                    representation="text/markdown")
                 for path in (args.fixtures / "paper_a.md", args.fixtures / "paper_b.md")]
    tasks = [json.loads((args.fixtures / (name + ".json")).read_text(encoding="utf-8")) for name in TASKS]
    if args.output_dir is None:
        outputs = Path.cwd() / "outputs"
        outputs.mkdir(exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="parallel-", dir=outputs))
    else:
        root = args.output_dir.resolve()
        root.mkdir(parents=True, exist_ok=False)
    print(f"Evidence directory: {root}", flush=True)
    serial, original, serial_rows = timed_comparison(1, documents, tasks, root / "serial", args.delay)
    parallel, concurrent, rows = timed_comparison(8, documents, tasks, root / "parallel", args.delay)
    assert serial["peak"] == 1 and not serial["overlaps"]
    assert original == concurrent and serial_rows == rows
    focused = focused_checks(set(OVERLAP_CASES) - parallel["overlaps"].keys(), documents, tasks, root, args.delay)
    savings = serial["seconds"] - parallel["seconds"]
    report = {"serial": serial, "parallel": parallel, "seconds_saved": savings, "delay_s": args.delay,
              "percent_saved": 100 * savings / serial["seconds"],
              "speedup": serial["seconds"] / parallel["seconds"], "focused_checks": focused,
              "extra_requests": sum(probe["requests"] for probe in focused.values())}
    for document in documents:
        destination = root / Path(document.source_name).stem / "grid_parameters.csv"
        destination.parent.mkdir()
        with destination.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=(PK, *GRID_FIELDS), extrasaction="ignore")
            writer.writeheader()
            writer.writerows(row for row in rows if row["document"] == document.source_name)
    (root / "parallel_acceptance.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Time saved: {savings:.3f}s ({report['percent_saved']:.1f}%, {report['speedup']:.2f}x). "
          "Both runs used exactly 16 loopback mock requests and yielded identical candidates and citations.")
    for category in OVERLAP_CASES:
        source = focused.get(category, parallel)
        left, right = source["overlaps"][category]
        label = "focused check" if category in focused else "timed comparison"
        print(f"  {category} [{label}]: {' / '.join(left)} overlaps {' / '.join(right)}")
    print(f"Additional focused-check POSTs outside the timing comparison: {report['extra_requests']}")
    print(f"Saved report, timeline, per-paper sample CSVs and ordinary extract outputs in {root}")


if __name__ == "__main__":
    main()
