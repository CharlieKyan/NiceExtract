"""Independent fixtures for comparison, trace and delivery contracts."""
import json
import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.bridge import ExtractionError, extract_table
from niceextract.errors import ConfigurationError
from niceextract.observation_ledger import measurement_links, observation_trace


class Reader:
    name = "scripted"

    def __init__(self):
        self.stages = []
        self.payloads = {}

    def generate(self, request):
        key = request.chunk_id
        self.stages.append(key)
        if key == "links-fields":
            self.payloads[key] = json.loads(request.messages[1]["content"])
        if key == "chunk-0001":
            reply = {"records": [{"record_type": "site", "values": {"entity": "A", "value": "A"},
                                  "quotes": {"entity": "Site A.", "value": "Site A."}}]}
        elif key == "repair":
            reply = {"claims": [], "disputes": []}
        elif key == "independent" or key.startswith("coverage-find"):
            reply = {"claims": []}
        elif key == "links-fields":
            reply = {"pairs": []}
        else:
            pytest.fail("unexpected request " + key)
        return BackendResponse(text=json.dumps(reply))


def test_optional_research_keeps_control_and_independent_reading():
    text = "Site A."
    task = {"columns": ["site", "season"], "prompt_description": "Record seasons per site."}
    prior = first_read(text, task, backend=Reader())
    backend = Reader()
    result = compare_evidence(text, task, prior, backend=backend, review_observations=True,
                              reread=True, recover_evidence="reconciled", refinements=["links"])
    assert backend.stages.count("independent") == 1
    assert backend.stages[-1] == "links-fields"
    assert result["arms"]["C"] == result["arms"]["D"]
    assert result["observation_trace"]["arm"] == "D"
    assert result["observation_trace"]["facts"][0]["observations"] == [0]
    assert result["observation_trace"]["facts"][0]["output"] == 0
    assert result["decisions"][-1]["status"] == "no_pairs"
    assert "field_types" not in backend.payloads["links-fields"]


def test_research_and_delivery_use_the_confirmed_field_types_without_changing_control():
    text = "Site A."
    task = {"columns": ["site", "k1", "third"], "prompt_description": "Record readings per site.",
            "field_types": {"k1": {"kind": "numeric", "shapes": ["range"]},
                            "site": {"kind": "text", "role": "subject"}}}
    prior = first_read(text, task, backend=Reader())
    research, delivery = Reader(), Reader()
    options = ["types", "links"]
    report = compare_evidence(text, task, prior, backend=research, review_observations=True,
                              reread=True, recover_evidence="reconciled", refinements=options)
    table = extract_table(text, task, backend=delivery, refinements=options)
    assert research.payloads == delivery.payloads
    assert delivery.payloads["links-fields"]["field_types"] == {
        "k1": {"source": "user", "kind": "text", "shapes": [], "role": "subject"},
        "k2": {"source": "user", "kind": "numeric", "shapes": ["range"]},
    }
    assert report["arms"]["C"] == report["arms"]["D"]
    assert table["rows"][0]["review"] == "pending"
    assert table["calls"] == len(delivery.stages)


def test_delivery_rejects_invalid_flags_before_reading():
    backend = Reader()
    with pytest.raises(ExtractionError, match="input/invalid_refinements"):
        extract_table("Site A.", {}, backend=backend, refinements=["types"])
    assert backend.stages == []


@pytest.mark.parametrize("options", ["links", ["links", "positions"], ["members", "free_members"],
                                     ["new"], ["conditions", "conditions"]])
def test_invalid_refinements_fail_before_dispatch(options):
    with pytest.raises(ConfigurationError, match="one refinement"):
        compare_evidence("", {}, {}, check=True, review_observations=True,
                         reread=True, recover_evidence="reconciled", refinements=options)


def test_condition_updates_and_rejections_are_not_silent_losses():
    items = [{"id": "fix", "action": "qualify", "parent": "a", "status": "supported"},
             {"id": "absent", "parent": "a", "status": "missing_verification"},
             {"id": "unsupported", "status": "insufficient"},
             {"id": "wrong", "status": "contradicted"},
             {"id": "unknown", "status": "rejected"},
             {"id": "repeat", "status": "duplicate", "repeats": "fix"},
             {"id": "failed", "status": "unlocated_formula"}]
    trace = observation_trace({"observations": [{"origins": []}], "facts": [], "decisions": items,
                               "arms": {"B": [], "C": [{"id": "a"}, {"id": "b", "target": "a"}]}})
    assert [p["outcome"] for p in trace["proposals"]] == [
        "supported", "unanswered", "insufficient_evidence", "counterevidence",
        "rejected", "already_covered", "location_failed"]
    assert trace["unlinked_observations"] == [0]
    assert trace["proposals"][0]["output"] == 0
    assert trace["proposals"][5]["corroborates"] == "fix"
    assert trace["measurements"] == {"b": "a"}


def test_paired_measurement_requires_one_surviving_parent_in_same_table():
    parent = dict(id="read", basis="direct", origin="t/0", subject="wetland", table="t")
    label = dict(parent, id="label", origin="t/1", paired_reading="t/0")
    assert measurement_links([label, parent]) == {"label": "read"}
    assert not measurement_links([label])
    assert not measurement_links([label, parent, dict(parent, id="other")])
    assert not measurement_links([label, dict(parent, subject="forest")])
    assert not measurement_links([label, dict(parent, table="next")])


def test_retry_has_its_own_request_and_budget_and_does_not_echo_bad_output():
    class Broken(Reader):
        def generate(self, request):
            key = request.chunk_id
            if key == "links-fields":
                self.stages.append(key)
                return BackendResponse(text='{"pairs":[],"pairs":["private marker"]}')
            if key == "links-fields-format":
                self.stages.append(key)
                assert "private marker" not in str(request.messages)
                return BackendResponse(text='{"pairs":[]}')
            return super().generate(request)

    task = {"columns": ["site", "season"], "prompt_description": "Record seasons per site."}
    backend = Broken()
    result = extract_table("Site A.", task, backend=backend, refinements=["links"])
    assert backend.stages[-2:] == ["links-fields", "links-fields-format"]
    assert result["calls"] == len(backend.stages)
    with pytest.raises(ExtractionError, match="review/call_limit"):
        extract_table("Site A.", task, backend=Broken(), refinements=["links"], max_calls=result["calls"] - 1)
