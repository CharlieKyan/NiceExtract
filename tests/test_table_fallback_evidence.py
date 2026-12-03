"""Review-only table regions are never a source of evidence for ordinary rows."""

from attestextract.dataset_citation import check_reading
from attestextract.dataset_supplement_packs import discover_gaps, review_packs
from attestextract.verification_sources import SourceIndex


TEXT = "Α measured 12 mg.<table><tr><td>Ragged 37 mg</td></tr><tr><td>A</td><td>B</td></tr></table>Ω measured 9 mg."
LEFT, RIGHT = TEXT.index("<table>"), TEXT.index("</table>") + len("</table>")
FALLBACKS = [{"start": LEFT, "end": RIGHT, "table_id": "table-0001"}]


def test_local_search_read_and_replay_passages_omit_only_the_review_range():
    index = SourceIndex(TEXT, table_fallbacks=FALLBACKS)
    assert "".join(p["text"] for p in index.passages) == TEXT[:LEFT] + TEXT[RIGHT:]
    assert index.search("Ragged")["total"] == index.search(".</table>")["total"] == 0
    assert index.search("</table>Ω")["total"] == 0
    assert not index.nearby([{"start": LEFT, "end": RIGHT}])["passages"]
    [hit] = index.search("ω measured")["matches"]
    assert hit["match_start"] == RIGHT
    for p in index.read([hit["passage_id"]], neighbors=1)["passages"]:
        assert p["text"] == TEXT[p["start"]:p["end"]]
        assert p["end"] <= LEFT or RIGHT <= p["start"]
    all_bad = SourceIndex("bad", table_fallbacks=[{"start": 0, "end": 3}])
    assert all_bad.nearby([])["passages"] == [] and all_bad.search("bad")["total"] == 0


def test_gap_review_and_observation_windows_exclude_damaged_table_numbers():
    prefix = {"start": 0, "end": LEFT, "quote": TEXT[:LEFT]}
    obs = {"observation_id": "o", "entity": "Α", "field": "mass", "value": "12", "unit": "mg",
           "conditions": None, "purpose": None, "target": {"status": "unknown"}, "fit": {"status": "supported"},
           "direct": {"status": "unknown"}, "source_evidence": [{"quote": prefix["quote"], "span": prefix,
                                                                  "fields": ["value"]}]}
    data = {"table_fallbacks": FALLBACKS, "observations": [obs]}
    data["coverage_gaps"] = discover_gaps(TEXT, data, data)
    packs = list(review_packs(data, TEXT))
    [missing] = [p for p in packs if p["kind"] == "missing_candidate"]
    assert [s["quote"] for s in missing["uncovered"]] == ["9"]
    assert any(p["kind"] == "existing_observation" for p in packs)
    for p in packs:
        for w in p["windows"]:
            assert w["quote"] == TEXT[w["start"]:w["end"]]
            assert w["end"] <= LEFT or RIGHT <= w["start"]


def test_reassembly_cannot_repair_a_reading_with_an_occurrence_in_a_fallback_table():
    text = "Original quote missing.\nName A measured 37 mg.\nEnd."
    start = text.index("Name")
    end = text.index("\nEnd")
    obs = {"value": "37", "unit": "mg", "source_kind": "prose", "entity": "Name A", "source_evidence": []}
    assert check_reading(text, obs, owners=["Name A"])["citation_status"] == "located"
    checked = check_reading(text, obs, owners=["Name A"], table_fallbacks=[{"start": start, "end": end}])
    assert checked["citation_status"] == "unverified" and checked["citation_candidates"] == []


def test_automatic_owner_lookups_use_only_continuous_eligible_source():
    from attestextract.dataset_extraction_owner import ExtractionOwners
    from attestextract.dataset_resolution import _Document

    bad = "<table><tr><td>Alpha (also called Beta)</td><td>9</td></tr><tr><td>y</td></tr></table>"
    text = "Alpha mass 12" + bad + "Beta sample."
    start, end = text.index(bad), text.index(bad) + len(bad)
    ranges = [{"table_id": "table-0001", "start": start, "end": end}]
    snapshot = {"observations": [{"entity": n, "observation_id": n, "source_evidence": []}
                                 for n in ["Alpha", "Beta"]], "objects": [], "evidence": [],
                "relations": [], "name_resolution_protocol": "scoped-name-v1"}
    doc = _Document(text, {"table_fallbacks": ranges}, snapshot, [])
    assert not doc.aliases
    assert doc.sentence(end, end + 4)["quote"] == "Beta sample."
    assert doc.sentence(start, end) is None
    assert doc.sentence(0, end + 4) is None

    owners = ExtractionOwners(text, snapshot, False, table_fallbacks=ranges)
    observation = {"value": "12", "source_evidence": [
        {"span": {"start": 0, "end": start}, "fields": ["entity", "value"]}]}
    assert owners._local(observation, "Alpha") == {"start": 0, "end": start, "quote": "Alpha mass 12"}


def test_stale_supplement_prior_and_uncovered_spans_cannot_present_a_fallback_table():
    proof = {"start": LEFT, "end": RIGHT, "quote": TEXT[LEFT:RIGHT]}
    prefix = {"start": 0, "end": LEFT, "quote": TEXT[:LEFT]}
    obs = {"observation_id": "o", "value": "12", "direct": {"status": "unknown", "evidence": [proof]},
           "target": {"status": "unknown"}, "fit": {"status": "supported"},
           "source_evidence": [{"fields": ["value"], "quote": prefix["quote"], "span": prefix}]}
    data = {"table_fallbacks": FALLBACKS, "observations": [obs], "coverage_gaps": [
        {"kind": "possible_missing_observation", "evidence": [proof], "uncovered": [proof], "gap_id": "bad"}]}
    assert not list(review_packs(data, TEXT))


def test_saved_analysis_reassembles_when_only_damaged_table_reread_failed(tmp_path):
    import json

    from attestextract import assemble_from_files, extract
    from attestextract.dataset import assemble_dataset
    from attestextract.models import BackendResponse

    prose = "Line K delivered 43 boxes."
    source = TEXT[LEFT:RIGHT] + "\n\n" + prose
    class Logbook:
        name, mode, output_protocol, max_attempts = "fixture", "replay", "flat-v1", 1

        def generate(self, request):
            if request.chunk_id.startswith("fallback-"):
                return BackendResponse(model=self.name, text="invalid response")
            assert request.chunk_id.startswith("prose-")
            return BackendResponse(model=self.name, text=json.dumps({"records": [{
                "record_type": "quantity", "name_handling": "as_reported",
                "values": {"entity": "Line K", "value": "43", "unit": "boxes", "conditions": None},
                "quotes": {"entity": prose, "value": prose, "unit": prose, "conditions": ""}}]}))

    saved = tmp_path / "saved"
    path = tmp_path / "text.md"
    path.write_bytes(source.encode("utf-8"))
    options = {"subject_label_field": "line"}
    result = extract(source, prompt_description="List output by production line.",
                     field_list={"line": "Line name", "quantity": "Delivered boxes"},
                     backend=Logbook(), backend_identity="synthetic-logbook", table_subject="production lines",
                     dataset_options=options, output_dir=saved, progress="quiet")
    assert [failure["kind"] for failure in result.chunk_failures] == ["table_fallback"]
    assert result.analysis and result.analysis["status"] == "complete"
    assert [row["quantity"] for row in result.dataset["rows"]] == ["43"]
    assert assemble_from_files(path, saved, **options) == result.dataset
    payload = result.model_dump(mode="json")
    del payload["table_fallbacks"][0]["page"]
    assert assemble_dataset(source, payload, result.analysis, **options)["table_fallbacks"][0]["page"] is None


def test_legacy_whole_document_checkpoint_cannot_acquire_review_only_source(tmp_path):
    from types import SimpleNamespace

    import pytest

    from attestextract.analysis import build_analysis
    from attestextract.errors import ConfigurationError

    path = tmp_path / "checkpoint.json"
    path.write_text('{"state":{"version":"0.1"}}', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Legacy whole-document analysis cannot resume with review-only"):
        build_analysis(TEXT, SimpleNamespace(table_fallbacks=FALLBACKS),
                       table_subject="specimens", backend=None, resume_from=path)
