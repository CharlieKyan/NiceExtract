"""A task column can be spelled like a request-local model code."""

import json

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.backends import ReplayBackend


@pytest.mark.parametrize(("columns", "speed", "index", "reply", "speed_code", "index_code"), [
    (["speed", "index"], "speed", "index", "k1", "k1", "k2"),
    (["speed", "k1"], "speed", "k1", "k1", "k1", "k2"),
    (["k1", "speed"], "speed", "k1", "k2", "k2", "k1"),
    (["k2", "speed"], "speed", "k2", "k2", "k2", "k1"),
    (["速度", "编号"], "速度", "编号", "速度", "k1", "k2"),
])
def test_unresolved_speed_hint_and_reported_index_stay_in_their_columns(
        columns, speed, index, reply, speed_code, index_code):
    text = "A reached speed 8 with index 3."
    task = {"columns": columns, "prompt_description": "Report the speed and index for each subject."}
    record = {"record_type": index, "values": {"entity": "A", "value": "3"},
              "quotes": {"entity": text, "value": text}}
    prior = first_read(text, task, backend=ReplayBackend([{"records": [record]}]))
    prompts = {}

    class Reader:
        name = "synthetic"

        def generate(self, request):
            stage = request.chunk_id
            data = prompts[stage] = json.loads(request.messages[1]["content"])
            if stage == "repair":
                result = {"claims": [], "disputes": []}
            elif stage == "independent":
                # The unit is absent in the source, so this becomes a hint.
                result = {"claims": [dict(field=reply, value="8", unit="m/s", source="s1",
                                          owners=[dict(name="A", ref="s1")], evidence=[])]}
            elif stage == "coverage-find-1":
                member = dict(parts=[dict(text="A", ref="s1")], proof=["s1"])
                result = {"claims": [dict(parent="reread-1-1", field=data["hints"][0][1], relation="individual",
                                          members=[member], value=dict(text="8", ref="s1"),
                                          support=["s1"], conditions="")]}
            else:
                assert stage.startswith("coverage-check-")
                result = {"answers": [dict(id=q["id"], decision="yes", evidence=["s1"],
                                           participation=["s1"], reason="Direct reading without a unit.")
                                      for q in data["questions"]]}
            return BackendResponse(text=json.dumps(result))

    report = compare_evidence(text, task, prior, backend=Reader(), review_observations=True,
                              reread=True, recover_evidence="coverage")
    prompt = prompts["coverage-find-1"]
    assert prompt["ledger"] == [["f1", index_code, "A", "3", "", "", ["s1"]]]
    assert prompt["hints"] == [["reread-1-1", speed_code, "A", "8", "m/s", "", ["s1"]]]
    assert prompt["fields"][speed_code][0] == speed
    assert [(r["field"], r["value"], r["unit"]) for r in report["arms"]["C"]] == [
        (index, "3", ""), (speed, "8", "")]


def test_unknown_code_is_logged_without_becoming_a_coverage_parent():
    text = "A reached speed 8."
    task = {"columns": ["speed", "k1"], "prompt_description": "Report each speed and index."}
    claim = dict(field="k9", value="8", source="s1", owners=[dict(name="A", ref="s1")], evidence=[])
    backend = ReplayBackend([{"records": []}, {"claims": [], "disputes": []}, {"claims": [claim]}])
    prior = first_read(text, task, backend=backend)
    report = compare_evidence(text, task, prior, backend=backend, review_observations=True,
                              reread=True, recover_evidence="coverage")
    decision, = report["decisions"]
    assert decision["status"] == "unknown_field_or_evidence"
    assert decision["proposal"]["field"] == "k9"
    assert report["arms"]["C"] == []
