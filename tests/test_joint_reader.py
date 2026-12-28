"""The test provider supplies synthetic replies and never contacts a service."""

import json

import pytest

from niceextract.errors import BackendError, ConfigurationError, InvalidResponseError
from niceextract.joint_reader import read_document, read_plan


CELLS = {"id": "cells", "name": "Cell settings", "subject": "cell",
         "fields": {"cell": "cell name", "temperature": "reported test temperature"},
         "units": ["temperature"], "shared": ["temperature"]}
CYCLES = {"id": "cycles", "name": "Cycling", "subject": "cell",
          "fields": {"cell": "cell name", "capacity": "measured capacity", "cycle": "cycle number"},
          "partners": {"capacity": "cycle"}, "units": ["capacity"], "required": ["capacity"]}
MEMBERS = "Series X involved cells A and B."
CONDITION = "All participants in Series X were tested at 300 K."
TEST = "A delivered 84 mAh at cycle 20."
SOURCE = "\r\n\r\n".join((MEMBERS, CONDITION, TEST))
ROSTER = {"subjects": [{"label": x, "role": "participant", "quotes": [MEMBERS]} for x in ["A", "B"]],
          "experiments": [{"id": "x", "label": "Series X", "members": ["A", "B"], "exceptions": [],
                           "quotes": [MEMBERS, CONDITION]}]}
TEMP = {"table": "cells", "field": "temperature", "experiment": "x", "kind": "shared",
        "value": "300", "unit": "K", "use": "setting", "fit": "supported", "quotes": [CONDITION]}
CAPACITY = {"table": "cycles", "field": "capacity", "experiment": "x", "subject": "A",
            "value": "84", "unit": "mAh", "use": "measured", "fit": "supported", "quotes": [TEST]}


class Script:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.requests = []

    def __call__(self, stage, prompt):
        request = json.loads(prompt.splitlines()[-1])
        assert request["stage"] == stage
        self.requests.append(request)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return reply


def read(ask, *, source=SOURCE, model=2, analysis=0, extra=0):
    return read_document(source, [CELLS, CYCLES], ask, max_model_calls=model,
                         max_analysis_calls=analysis, pass_calls=extra)


def test_roster_both_tables_review_then_targeted_correction():
    ask = Script(ROSTER, {"readings": [TEMP, CAPACITY]},
                 {"reviews": [{"id": "r1", "status": "supported", "quotes": [CONDITION]}]},
                 {"readings": [{**CAPACITY, "partner": "20", "replaces": "r2"}], "outcome": "found"})
    result = read(ask, analysis=2, extra=1)
    assert [r["stage"] for r in ask.requests] == ["roster", "read", "review", "reread"]
    assert ask.requests[1]["known"]["experiments"][0]["members"] == ["A", "B"]
    assert [t["id"] for t in ask.requests[1]["tables"]] == ["cells", "cycles"]
    first_gap = ask.requests[3]["issues"][0]
    assert first_gap["priority"] == 3 and first_gap["reading_id"] == "r2"
    assert any(g["subject"] == "B" and g["field"] == "capacity" for g in result["gaps"])
    assert result["unread_ranges"] == [] and not result["partial"]
    assert result["experiments"][0]["spans"] == [
        {"start": 0, "end": len(MEMBERS), "quote": MEMBERS},
        {"start": len(MEMBERS) + 4, "end": len(MEMBERS) + 4 + len(CONDITION), "quote": CONDITION}]
    temperature, capacity = result["readings"]
    assert temperature["review"] == "supported" and temperature["subject"] == ""
    assert (capacity["id"], capacity["value"], capacity["partner"]) == ("r3", "84", "20")
    assert capacity["review"] == "unknown"
    assert result["revisions"][0]["old"]["partner"] == ""
    assert result["revisions"][0]["applied"]


def test_single_call_static_object_late_discovery_without_experiment():
    source = "🧪 样品甲的晶型是 X。"
    ask = Script({"subjects": [{"label": "样品甲", "quotes": [source]}],
                  "readings": [{"table": "crystals", "field": "phase", "subject": "样品甲",
                                "value": "X", "quotes": [source[2:]], "fit": "supported"}]})
    tables = [{"id": "crystals", "subject": "name", "fields": {"name": "样品", "phase": "晶型"}}]
    result = read_document(source, tables, ask, max_model_calls=1, max_analysis_calls=0, pass_calls=5)
    assert result["calls"] == {"read": 1} and not result["gaps"]
    assert result["experiments"] == []
    assert result["subjects"][0]["label"] == "样品甲"
    assert result["readings"][0]["spans"] == [{"start": 2, "end": len(source), "quote": source[2:]}]


def test_row_header_data_and_footnote_are_separate_original_ranges():
    source = ("Table D\n\n| Cell | Capacity (mAh) |\n| --- | --- |\n"
              "| A | 84 |\n| B | 72 |\n| C | 74 |\n| D | 84 |\n\n* At cycle 20.\n")
    calls = []

    def ask(stage, prompt):
        packet = json.loads(prompt.splitlines()[-1])["source"]
        calls.append(stage)
        if stage == "roster":
            return {"subjects": [], "experiments": []}
        if "table-0001:row4" not in packet:
            return {"readings": []}
        assert "Capacity" in packet["table-0001:row0"]
        assert any("* At cycle 20." in p for p in packet.values())
        return {"readings": [{**CAPACITY, "subject": "D", "experiment": "", "partner": "20",
                              "quotes": ["* At cycle 20."], "refs": ["table-0001:row0", "table-0001:row4"]}]}

    result = read(ask, source=source, model=12)
    assert calls.count("read") == read_plan(source, 12)["read_calls"]
    item, = result["readings"]
    assert not item["unmatched_quotes"]
    assert [s["quote"].strip() for s in item["spans"]] == ["* At cycle 20.", "| Cell | Capacity (mAh) |", "| D | 84 |"]
    for span in item["spans"]:
        assert source[span["start"]:span["end"]] == span["quote"]


def test_ambiguous_and_fabricated_evidence_are_not_located():
    ask = Script(ROSTER, {"readings": [{**CAPACITY, "quotes": [TEST, "invented text"], "refs": ["body1"]}]})
    result = read(ask, source=SOURCE + "\n" + TEST)
    item, = result["readings"]
    assert item["unmatched_quotes"] == [TEST, "invented text", "body1"]
    assert item["spans"] == [] and result["gaps"][0]["priority"] == 1


def test_conflicting_revision_keeps_both_and_unlocated_vote_cannot_confirm():
    source = SOURCE + " A second report gave 80 mAh."
    ask = Script(ROSTER, {"readings": [CAPACITY]},
                 {"reviews": [{"id": "r1", "status": "supported", "quotes": ["no such phrase"]}],
                  "readings": [{**CAPACITY, "value": "80", "quotes": ["A second report gave 80 mAh."],
                                "replaces": "r1"}]})
    result = read(ask, source=source, analysis=1)
    assert [r["value"] for r in result["readings"]] == ["84", "80"]
    assert all(r["review"] == "uncertain" and r["conflict"] for r in result["readings"])
    assert result["revisions"][0]["applied"] is False


def test_unsupported_shared_identity_never_unions_members_across_experiments():
    ask = Script(ROSTER, {"readings": [TEMP], "experiments": [
        {"id": "x", "label": "Series Y", "members": ["C"], "quotes": ["C was in Series Y."]}]})
    result = read(ask, source=SOURCE + " C was in Series Y.")
    experiment, = result["experiments"]
    assert experiment["members"] == ["A", "B"]
    assert experiment["conflict"] and experiment["alternatives"][0]["label"] == "Series Y"
    assert result["gaps"][0]["priority"] == 2


@pytest.mark.parametrize("failure", [InvalidResponseError("truncated"), {}, {"readings": "3"},
                                     {"readings": [{**CAPACITY, "field": "other"}]},
                                     {"readings": [CAPACITY], "reviews": [{"id": "r1", "status": "supported"}]}])
def test_bad_reply_marks_region_unread_and_retains_roster(failure):
    result = read(Script(ROSTER, failure))
    assert result["partial"] and result["errors"][0]["stage"] == "read"
    assert result["subjects"] and not result["readings"]
    assert result["unread_ranges"] == [{"start": 0, "end": len(SOURCE)}]


def test_unread_ranges_and_coverage_follow_actual_reading_not_just_the_roster():
    source = "Device evidence is available. " * 2400
    plan = read_plan(source, 3)
    assert plan["unread_ranges"]
    ask = Script(ROSTER, ROSTER, {"readings": []})
    result = read(ask, source=source, model=3, analysis=0, extra=0)
    assert result["unread_ranges"] == plan["unread_ranges"] and result["partial"]
    assert result["calls"] == {"roster": 2, "read": 1}
    result = read(Script(), source=source, model=0, analysis=5, extra=5)
    assert sum(g["end"] - g["start"] for g in result["unread_ranges"]) == len(source)
    assert result["calls"] == {}


def test_network_failures_and_invalid_allowance_do_not_trigger_extra_requests():
    ask = Script(BackendError("access denied"))
    with pytest.raises(BackendError):
        read(ask)
    assert len(ask.requests) == 1
    with pytest.raises(ConfigurationError):
        read(ask, extra=-1)
    assert len(ask.requests) == 1


def test_same_reply_cannot_apply_two_replacements_to_one_original():
    ask = Script(ROSTER, {"readings": [CAPACITY]},
                 {"readings": [{**CAPACITY, "partner": value, "replaces": "r1"} for value in ("20", "30")]})
    result = read(ask, extra=1)
    assert result["partial"] and result["errors"][0]["stage"] == "reread"
    assert result["readings"][0]["id"] == "r1" and result["revisions"] == []


def test_unrelated_review_and_unproven_partner_cannot_upgrade_original():
    ask = Script(ROSTER, {"readings": [CAPACITY]},
                 {"reviews": [{"id": "r1", "status": "supported", "quotes": [MEMBERS]}]},
                 {"readings": [{**CAPACITY, "partner": "500", "replaces": "r1"}]})
    result = read(ask, analysis=1, extra=1)
    item, = result["readings"]
    assert item["review"] == "uncertain" and not item["partner"]
    assert result["revisions"][0]["proposed"]["partner"] == "500"


def test_omission_scan_targets_a_missing_row_without_inventing_its_value():
    source = "| Cell | T (K) |\n| --- | --- |\n| A | 300 |\n| B | 320 |\n"
    tables = [{**CELLS, "required": ["temperature"]}]
    ask = Script({"subjects": [], "experiments": []},
                 {"readings": [{**TEMP, "kind": "direct", "subject": "A", "experiment": "",
                                "quotes": [], "refs": ["table-0001:row0", "table-0001:row1"]}]},
                 {"readings": [], "outcome": "uncertain"})
    result = read_document(source, tables, ask, max_model_calls=2, max_analysis_calls=0, pass_calls=4)
    assert result["calls"] == {"roster": 1, "read": 1, "reread": 1}
    assert ask.requests[-1]["issues"][0]["row_ref"] == "table-0001:row2"
    assert result["checks"][0]["outcome"] == "uncertain"
    assert [item["value"] for item in result["readings"]] == ["300"]


def test_individual_read_failure_keeps_earlier_records_and_does_not_claim_coverage():
    source = SOURCE + "\n\n" + ("Unrelated paragraph. " * 420)
    ask = Script(ROSTER, {"readings": [TEMP]}, InvalidResponseError("truncated"),
                 {"readings": []}, {"readings": []})
    result = read(ask, source=source, model=10)
    assert result["partial"] and result["unread_ranges"][0]["start"] > 0
    assert [i["value"] for i in result["readings"]] == ["300"]
    assert result["unreviewed_ids"] == ["r1"]
