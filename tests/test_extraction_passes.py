import json

import pytest

from niceextract import extract
from niceextract.backends import ReplayBackend
from niceextract.dataset_io import assemble_from_files
from niceextract.dataset_statement_review import checked_statements, statement_packs
from niceextract.dataset_supplement import run_supplement
from niceextract.extraction_passes import run_extraction_passes
from niceextract.models import BackendResponse


class Reader:
    model = "synthetic-reader"

    def __init__(self):
        self.packets = []

    def generate(self, request):
        pack = json.loads(request.messages[-1]["content"])
        self.packets.append(pack)
        findings = []
        for sentence in pack["sentences"]:
            original = sentence["quote"]
            if sentence["already_extracted"]:
                continue
            for name, value in (("Alpha", "7"), ("Beta", "below 12")):
                if f"{name} mass" in original:
                    findings.append({"sentence": sentence["sentence"], "field": "mass", "entity": name,
                                     "source_property": "mass", "value": value, "unit": "kg"})
        return BackendResponse(text=json.dumps({"findings": findings}))


def frozen(tmp_path, text):
    source = tmp_path / "source.md"
    source.write_bytes(text.encode())
    run = tmp_path / "extracted"
    extract(text, {"columns": {"name": "Specimen name", "mass": "Mass of specimen"}},
            backend=ReplayBackend([{"records": []}] * 20), backend_identity="synthetic-empty-extraction",
            observation_protocol="source-v2", output_dir=run, progress="quiet")
    return source, run


def test_missing_values_from_distinct_windows_and_restart(tmp_path):
    padding = " ".join("irrelevant" for _ in range(160)) + ".\n"
    source, run = frozen(tmp_path, "Alpha mass was 7 kg.\r\n" + padding * 4 + "Beta mass was below 12 kg.")
    reader = Reader()
    options = dict(output_dir=tmp_path / "passes", passes=3, calls_per_pass=1, backend=reader)
    result = run_extraction_passes(source, run, **options)
    assert len(reader.packets) == result["attempts_used"] == 2
    assert reader.packets[0]["sentences"][0]["start"] < reader.packets[1]["sentences"][0]["start"]
    assert result["status"] == "complete"
    assert result["extraction_status"] == result["review_status"] == "complete"
    assert result["source_analysis_status"] is None
    assert [r["added"] for r in result["rounds"][1:]] == [1, 1]
    data = json.loads((tmp_path / "passes/final/dataset/dataset.json").read_bytes())
    assert {(r["name"], r["mass"]) for r in data["rows"]} == {("Alpha", "7"), ("Beta", "below 12")}
    assert run_extraction_passes(source, run, **options) == result
    replay = run_extraction_passes(source, run, **{**options, "output_dir": tmp_path / "replay",
                                  "ledger_path": tmp_path / "passes/ledger.sqlite"})
    assert len(reader.packets) == replay["attempts_used"] == 2


def test_no_findings_or_no_budget_or_unknown_outcome(tmp_path):
    source, run = frozen(tmp_path, "Alpha mass decreased.")
    zero = run_extraction_passes(source, run, output_dir=tmp_path / "zero", passes=4, calls_per_pass=0)
    assert zero["attempts_used"] == 0 and zero["stop_reason"] == "zero_budget"
    assert (tmp_path / "zero/final/dataset/main.csv").is_file()
    class Empty(Reader):
        def generate(self, request):
            self.packets.append(request)
            return BackendResponse(text='{"findings": []}')
    reader = Empty()
    data = assemble_from_files(source, run)
    # A prior dev69 statement request has the very same wire contract and ledger key.
    ledger = tmp_path / "saved.sqlite"
    run_supplement(data, source.read_bytes().decode(), ledger_path=ledger, max_calls=1, backend=reader, statements=True)
    result = run_extraction_passes(source, run, output_dir=tmp_path / "compatible", mode="statements",
                                  passes=4, calls_per_pass=1, backend=reader, ledger_path=ledger)
    assert len(reader.packets) == 1 and result["stop_reason"] == "no_new_findings"
    class Broken(Reader):
        def generate(self, request):
            self.packets.append(request)
            raise RuntimeError("sensitive exception")
    broken = Broken()
    for folder in ("attempt", "resume"):
        result = run_extraction_passes(source, run, output_dir=tmp_path / folder, passes=3,
                                      backend=broken, ledger_path=tmp_path / "uncertain.sqlite")
        assert result["status"] == "partial" and result["stop_reason"] == "incomplete_review"
        assert (tmp_path / folder / "final/dataset/main.csv").is_file()
    assert len(broken.packets) == 1
    assert b"sensitive exception" not in (tmp_path / "attempt/pass-002/round.json").read_bytes()


@pytest.mark.parametrize("source,value,unit,valid", [
    ("A mass was 6–12 kg.", "12", "kg", False),
    ("A mass was 6–12 kg.", "6–12", "kg", True),
    ("A mass was below 12 kg.", "12", "kg", False),
    ("A mass was below 12 kg.", "below 12", "kg", True),
    ("A mass was -8 kg.", "8", "kg", False),
    ("A mass was -8 kg.", "-8", "kg", True),
    ("A mass was 8 mg/L.", "8", "mg", False),
    ("A mass was 8 mg/L.", "8", "mg/L", True),
    ("A mass was 8 kg.", "8", None, False),
    ("A mass was 8 kg at 15 K.", "15", "K", False),
    ("A mass was 8 kg at 15 K.", "8", "kg", True),
    ("A mass was 5 kg and B mass was 15 kg.", "15", "kg", False),
    ("A mass was 8,000 kg.", "8", None, False),
    ("A mass was 8,000 kg.", "8,000", "kg", True),
    ("A mass was 6 and 12 kg.", "6", None, False),
    ("A mass decreased and B mass increased.", "increased", None, False),
    ("A mass decreased and B mass increased.", "decreased", None, True),
])
def test_new_numeric_finding_requires_whole_local_quantity(source, value, unit, valid):
    data = {"identity_fields": [], "field_definitions": {"mass": "Mass"}, "observations": []}
    pack, = statement_packs(data, source, discovery=True)
    proposal = {"sentence": 1, "entity": "A", "field": "mass", "source_property": "mass",
                "value": value, "unit": unit}
    assert bool(checked_statements(source, pack, json.dumps({"findings": [proposal]}))) is valid


def test_discovery_keeps_raw_table_cells_on_their_original_route():
    source = "B mass was 21 kg.\n\n<table><tr><th>id</th><th>mass</th></tr><tr><td>A</td><td>12 kg</td></tr></table>"
    data = {"identity_fields": [], "field_definitions": {"mass": "Mass"}, "observations": []}
    packs = list(statement_packs(data, source, discovery=True))
    assert [s["quote"].strip() for pack in packs for s in pack["sentences"]] == ["B mass was 21 kg."]


def test_adaptive_reading_stops_at_a_proven_cell_and_keeps_other_findings(tmp_path):
    source, run = frozen(tmp_path, "Alpha mass was 7 kg.")
    reader = Reader()
    result = run_extraction_passes(source, run, output_dir=tmp_path / "adaptive", passes=4, backend=reader)
    assert result["attempts_used"] == 1
    data = json.loads((tmp_path / "adaptive/final/dataset/dataset.json").read_bytes())
    assert list(statement_packs(data, source.read_text(), discovery=True, adaptive=True)) == []
    more = source.read_text() + " Beta mass decreased."
    pack, = statement_packs(data, more, discovery=True, adaptive=True)
    assert [s["quote"].strip() for s in pack["sentences"]] == ["Beta mass decreased."]
    assert list(statement_packs(data, source.read_text(), discovery=True))


def test_adaptive_reading_may_start_with_no_calls_and_old_mode_resumes(tmp_path):
    source, run = frozen(tmp_path, "This paragraph describes the archive.")
    reader = Reader()
    result = run_extraction_passes(source, run, output_dir=tmp_path / "adaptive", backend=reader)
    assert result["attempts_used"] == 0 and not reader.packets
    options = dict(output_dir=tmp_path / "explicit", backend=reader)
    full = run_extraction_passes(source, run, mode="discovery", **options)
    assert full["attempts_used"] == 1
    assert run_extraction_passes(source, run, **options) == full and len(reader.packets) == 1


def test_targeted_answer_resolves_only_the_original_field_at_the_same_occurrence(tmp_path):
    from copy import deepcopy
    from niceextract.dataset_reading_review import apply_reading_review
    source, run = frozen(tmp_path, "Alpha mass was 7 kg. Beta mass was 7 kg.")
    reader = Reader()
    run_extraction_passes(source, run, output_dir=tmp_path / "adaptive", backend=reader)
    data = json.loads((tmp_path / "adaptive/final/dataset/dataset.json").read_bytes())
    obs = next(o for o in data["observations"] if o["entity"] == "Alpha")
    obs["fit"] = {"status": "unknown", "reason": "field_definition_unresolved"}
    obs.pop("source_property")
    data["rows"], data["lineage"]["rows"] = [], []
    text = source.read_text()
    pack, = statement_packs(data, text, discovery=True, adaptive=True)
    answer = {"findings": [{"field": "mass", "entity": "Alpha", "source_property": "mass", "value": "7",
                            "unit": "kg", "sentence": 1}]}
    decision, = checked_statements(text, pack, json.dumps(answer))
    assert decision["observation_id"] == obs["observation_id"]
    report = {"source_sha256": data["source_sha256"], "reviewed_by": "reader", "readings": [decision]}
    second = deepcopy(report)
    second["readings"][0].update(start=text.index("Beta"), end=len(text), quote="Beta mass was 7 kg.")
    apply_reading_review(text, [obs], second, data["field_definitions"], {})
    assert obs["fit"]["status"] == "unknown"
    apply_reading_review(text, [obs], report, data["field_definitions"], {})
    assert (obs["fit"]["status"], obs["fit"]["prior_decision"]["status"]) == ("supported", "unknown")


def test_incompatible_answers_for_one_candidate_leave_unrelated_findings_deliverable():
    from hashlib import sha256
    from niceextract.extraction_passes import _review_sidecar
    from niceextract.dataset_reading_review import apply_reading_review
    source = "A mass was 7 kg in argon and in air. B mass was 8 kg."
    one, two = source.split(". ")
    pack = {"kind":"source_findings", "fields":{"mass":"Mass"}, "sentences":[
        {"sentence":1, "start":0, "end":len(one)+1, "quote":one+".", "already_extracted":[],
         "unresolved":[{"observation_id":"o1","field":"mass","entity":"A","value":"7","unit":"kg"}]},
        {"sentence":2, "start":len(one)+2, "end":len(source), "quote":two, "already_extracted":[]}]}
    base = {"field":"mass","source_property":"mass","unit":"kg"}
    answer = {"findings":[{**base,"entity":"A","value":"7","sentence":1,"conditions":term}
                          for term in ("in argon","in air")] +
                         [{**base,"entity":"B","value":"8","sentence":2}]}
    # Split the answers across packet receipts as can happen with broad or overlapping original citations.
    decisions = checked_statements(source,pack,json.dumps(answer))
    report = {"source_sha256":sha256(source.encode()).hexdigest(), "decisions":[
        {**entry,"job_id":str(i),"provider_id":"synthetic"} for i,entry in enumerate(decisions)]}
    sidecar = _review_sidecar(report)
    assert report["conflicting_reading_ids"] == ["o1"]
    details = []
    apply_reading_review(source,details,sidecar,pack["fields"],{})
    assert [(o["entity"],o["value"]) for o in details] == [("B","8")]


@pytest.mark.parametrize("filename", ["pass-config.json", "passes.json"])
def test_interrupted_metadata_publish_can_resume_without_rebilling(tmp_path, monkeypatch, filename):
    from niceextract import extraction_passes
    source, run = frozen(tmp_path, "Alpha mass was 7 kg.")
    reader = Reader()
    options = dict(output_dir=tmp_path / "pass-run", backend=reader)
    replace = extraction_passes.os.replace
    def interrupt(old, new):
        if new.name == filename:
            raise OSError("interrupted publication")
        return replace(old, new)
    with monkeypatch.context() as patch:
        patch.setattr(extraction_passes.os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted publication"):
            run_extraction_passes(source, run, **options)
    assert not (options["output_dir"] / filename).exists()
    report = run_extraction_passes(source, run, **options)
    assert report["status"] == "complete"
    assert len(reader.packets) == 1


def test_partial_original_analysis_is_visible_even_without_new_failures(tmp_path, monkeypatch):
    from niceextract import extraction_passes
    source, run = frozen(tmp_path, "Alpha mass was 7 kg.")
    assemble = extraction_passes.assemble_from_files
    def partially_verified(*args, **kwargs):
        return {**assemble(*args, **kwargs), "source_analysis_status": "partial"}
    monkeypatch.setattr(extraction_passes, "assemble_from_files", partially_verified)
    report = run_extraction_passes(source, run, output_dir=tmp_path / "passes", passes=1)
    assert (report["status"], report["extraction_status"], report["source_analysis_status"],
            report["review_status"]) == ("partial", "complete", "partial", "complete")
