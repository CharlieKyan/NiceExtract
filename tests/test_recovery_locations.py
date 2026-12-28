"""Offline synthetic evidence tests. Model output never decides its own position."""
import json

import pytest

from niceextract import BackendResponse, compare_evidence, first_read
from niceextract.errors import ConfigurationError, InvalidResponseError
from niceextract.observation_recovery import _anchor, _distinct
from niceextract.recovery_locations import _Point, _positions


def _resolve(text, value, selections):
    return _positions({"quote": text, "start": 0}, [_Point(value=v, excerpt=q) for v, q in selections],
                      text, {"value": value})


def test_raw_math_list_with_one_missing_separator_preserves_immutable_source_offsets():
    text = r"Levels $(12\mathrm{Hz},24\mathrm{Hz},$ $36\mathrm{Hz}48\mathrm{Hz})$ were tested."
    display = "12Hz,24Hz,36Hz,48Hz"
    result = _resolve(text, display, [(display, text)])
    assert [text[i:i + len(point.value)] for i, point in result] == [
        r"12\mathrm{Hz}", r"24\mathrm{Hz}", r"36\mathrm{Hz}", r"48\mathrm{Hz}"]


@pytest.mark.parametrize("source,proposed,points", [
    ("A 5. B 5.", "5", ["5"]),
    ("Level −5", "5", ["5"]),
    ("Rate 0.5", "5", ["5"]),
    ("Cycle 5–9", "5,9", ["5", "9"]),
    ("Cycle 5–9", "5–9", ["5", "9"]),
    ("At 5 and unrelated 9", "5,9", ["5", "9"]),
    ("Count 1,000", "1,000", ["1", "000"]),
    ("Range [5,9]", "5,9", ["5", "9"]),
    ("Options 5,9", "5,9", ["5"]),
    ("Options 5,9", "5,9", ["9", "5"]),
    ("Options 5,9", "5,9", ["5", "6"]),
    (r"$1\mathrm{m},2\mathrm{m}^{-1}$", "1 m, 2 m", ["1 m, 2 m"]),
    (r"$1\mathrm{m},2\mathrm{m}/s$", "1 m, 2 m", ["1 m, 2 m"]),
    (r"$ {-}1\mathrm{m},2\mathrm{m}$", "1 m, 2 m", ["1 m, 2 m"]),
])
def test_ambiguous_incomplete_and_changed_selections_are_never_projected(source, proposed, points):
    assert not _resolve(source, proposed, [(p, source) for p in points])


@pytest.mark.parametrize("value", ["5 m", r"$5^{\circ}C$"])
def test_only_one_observation_cannot_decide_between_two_occurrences(value):
    text = f"A used {value}. B used {value}."
    row = dict(id="f1", field="level", basis="direct", value="5", unit="", issues=[],
               start=text.index("5"), end=text.index("5") + 1, bindings={"value": ["e1"]})
    assert _anchor([row], "level", {"value": "5", "unit": ""},
                   {"quote": text, "start": 0, "end": len(text)}, text) is None


def test_disputed_context_without_an_original_is_held_regardless_of_order():
    one = dict(id="x", field="rate", start=0, end=1, subject="C", conditions="initial")
    two = dict(one, id="y", conditions="final")
    for sequence in ([one, two], [two, one]):
        items = [{"id": row["id"]} for row in sequence]
        assert not _distinct(sequence, items, [])
        assert all(i["status"] == "overlapping_basis" for i in items)


def test_plain_list_spacing_and_separate_values():
    text = "Trials at 5, 10, 15 seconds."
    points = _resolve(text, "5,10,15", [("5,10,15", text)])
    assert [(pos, p.value) for pos, p in points] == [(10, "5"), (13, "10"), (17, "15")]
    assert not _resolve("Between 5 10", "5,10", [("5", "5 10"), ("10", "5 10")])


def test_units_inside_a_value_and_in_their_own_column_do_not_duplicate_a_reading():
    row = dict(id="x", field="length", start=0, end=4, subject="C", value="+5 m", unit="")
    proposed = dict(row, id="y", end=2, value="+5", unit="m")
    item = {"id": "y"}
    assert not _distinct([proposed], [item], [row])
    assert item["status"] == "overlapping_basis"


TASK = {"columns": ["sensor", "delay"], "prompt_description": "Find delay for each sensor."}
TEXT = "North sent at 7 ms. South sent at 7 ms."


class _Backend:
    name = "mock"

    def __init__(self, skip=False):
        self.calls = []
        self.skip = skip

    def generate(self, request):
        self.calls.append(request.chunk_id)
        key = request.chunk_id
        if key == "repair":
            result = {"claims": [], "disputes": []}
        elif key == "independent":
            result = {"claims": [dict(field="delay", value="7", source="s1", unit="ms",
                                      owners=[dict(name="South", ref="s1")], evidence=[])]}
        elif key == "locate-1":
            point = dict(value="7", excerpt="South sent at 7 ms.")
            result = {"answers": [] if self.skip else [dict(id="loc-reread-1-1", points=[point])]}
        elif key == "recover-context-verify-1":
            question, = json.loads(request.messages[1]["content"])["questions"]
            assert question["exact_location"] == "South sent at 7 ms."
            result = {"answers": [dict(id=question["id"], decision="yes", evidence=["s1"],
                                       reason="Direct timing for South.")]}
        else:
            result = {"records": [dict(record_type="sensor", values={"entity": "North", "value": "North"},
                                       quotes={"entity": TEXT, "value": TEXT})]}
        return BackendResponse(text=json.dumps(result))


def test_recovery_is_opt_in_and_adds_only_the_verified_second_reading():
    prior = first_read(TEXT, TASK, backend=_Backend())
    adapter = _Backend()
    opts = dict(backend=adapter, review_observations=True, reread=True)
    baseline = compare_evidence(TEXT, TASK, prior, **opts)
    assert adapter.calls == ["repair", "independent"]
    out = compare_evidence(TEXT, TASK, prior, recover_evidence="context", **opts)
    assert out["recover_evidence"] == "context" and out["status"] == "research_only"
    assert out["frozen_sha256"] == baseline["frozen_sha256"]
    assert out["arms"]["C"][:-1] == baseline["arms"]["C"]
    row = out["arms"]["C"][-1]
    assert (row["subject"], row["value"], row["unit"], row["start"]) == ("South", "7", "ms", TEXT.rindex("7"))
    assert out["decisions"][0]["status"] == "ambiguous_or_missing_value"
    assert out["decisions"][-1]["review"]["decision"] == "yes"
    assert adapter.calls[-2:] == ["locate-1", "recover-context-verify-1"]


def test_invalid_location_reply_fails_explicitly_and_preflight_sends_nothing():
    prior = first_read(TEXT, TASK, backend=_Backend())
    adapter = _Backend(skip=True)
    opts = dict(backend=adapter, review_observations=True, reread=True, recover_evidence="context")
    planned = compare_evidence(TEXT, TASK, prior, check=True, **opts)
    assert planned["invocations"] == 0 and adapter.calls == []
    with pytest.raises(InvalidResponseError, match="locations"):
        compare_evidence(TEXT, TASK, prior, **opts)
    assert adapter.calls[-1] == "locate-1"


@pytest.mark.parametrize("mode,reread", [("context", False), ("reuse", False), ("all", True), (True, True)])
def test_invalid_recovery_options_fail_before_dispatch(mode, reread):
    with pytest.raises(ConfigurationError, match="recovery"):
        compare_evidence(TEXT, TASK, {}, check=True, review_observations=True, reread=reread, recover_evidence=mode)
