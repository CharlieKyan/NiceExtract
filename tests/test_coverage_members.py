"""Participant checks distinguish evidence of naming, attendance and applicability."""
from copy import deepcopy

import pytest

from niceextract.coverage_members import revise
from niceextract.errors import InvalidResponseError
from niceextract.observation_sources import source_index


def sample(text, value="12", unit="V"):
    passages = source_index(text)
    start = text.index(value)
    row = dict(id="f1", subject="devices", field="setting", value=value, unit=unit, conditions="stress test",
               scope="", table="", refs=["s1"], bindings={"value": ["s1"], "unit": ["s1"]},
               start=start, end=start + len(value), basis="direct", origin="source1", issues=[], occasion="", target="")
    frozen = {"task": {"fields": {"setting": "individual test setting"}, "description": "per device"},
              "evidence": passages, "facts": [row]}
    return frozen, [row], [], text, passages


def review(*args, enumerated):
    def route(stage, data, schema, prompt):
        if stage == "members-fields":
            return schema(roles={"k1": "setup"})
        return args[-1](stage, data, schema, prompt)

    rows, checks = revise(*args[:-1], route, enumerated=enumerated)
    assert checks[0]["status"] == "mapped"
    return rows, checks[1:]


def group(*labels):
    event = dict(parents=["f1"], occasion="stress test", candidates=[
        {"parts": [{"text": label, "ref": "s2"}]} for label in labels])
    return dict(events=[event], not_shared=[])


def vote(member, *, applies=None, proof=None, exception=None, excluded=None):
    return dict(id=member, applies=applies or [], excluded=excluded or [], exception=exception or [],
                participation=["s3"] if proof is None else proof, unknown=[])


def confirmation(key, *, proof=None, decision="yes"):
    return dict(id=key, decision=decision, evidence=["s1", "s2", "s3"] if proof is None else proof,
                participation=["s3"], reason="Checked separately against the report")


DEVICES = ("The stress test used 12 V.\nDevices made: A, B, C, D.\n"
           "A, B and D completed the stress test. D alone required 15 V.")


def test_only_missing_members_are_asked_again_and_exceptions_never_propagate():
    calls = []
    source = sample(DEVICES)
    original = deepcopy(source)

    def ask(stage, data, schema, prompt):
        calls.append(stage)
        if stage == "members-inventory-1":
            return schema(**group("A", "B", "C", "D"))
        if stage == "members-apply-1-1":
            assert list(data["questions"]) == ["m1", "m2", "m3", "m4"]
            return schema(answers=[vote("m1", applies=["p1"]), vote("m3", excluded=["p1"], proof=[]),
                                   vote("m4", exception=["p1"])])
        if stage == "members-apply-1-2":
            assert list(data["questions"]) == ["m2"]
            return schema(answers=[vote("m2", applies=["p1"])])
        if stage == "members-check-1-1":
            assert [q["observation"][1] for q in data["questions"].values()] == ["A", "B"]
            return schema(answers=[confirmation(next(iter(data["questions"])))])
        assert stage == "members-check-1-2"
        assert [q["observation"][1] for q in data["questions"].values()] == ["B"]
        return schema(answers=[confirmation(next(iter(data["questions"])))])

    rows, checks = review(*source, ask, enumerated=True)
    assert len(calls) == 5
    assert source == original
    assert [r["subject"] for r in rows] == ["devices", "A", "B"]
    assert [d["status"] for d in checks] == ["grouped", "supported", "excluded", "exception", "supported"]
    assert rows[1]["refs"] == ["s1", "s2", "s3"]
    assert rows[1]["bindings"]["participation"] == ["s3"]
    assert rows[1]["bindings"]["entity"] == ["s2"]


@pytest.mark.parametrize(("enumerated", "count"), [(True, 2), (False, 1)])
def test_silence_is_never_counterevidence(enumerated, count):
    requests = []

    def ask(stage, data, schema, prompt):
        if stage == "members-inventory-1":
            return schema(**group("A"))
        requests.append(stage)
        return schema(answers=[])

    rows, checks = review(*sample(DEVICES), ask, enumerated=enumerated)
    assert len(requests) == count and len(rows) == 1
    assert checks[-1]["status"] == ("unanswered" if enumerated else "no_proposal")


def test_missing_inventory_item_and_aggregate_are_not_silently_shared():
    def ask(stage, data, schema, prompt):
        assert stage in {"members-inventory-1", "members-inventory-2"}
        return schema(events=[], not_shared=["f1"] if stage.endswith("-2") else [])

    rows, checks = review(*sample("Mean setting 12 V."), ask, enumerated=True)
    assert len(rows) == 1 and checks[0]["status"] == "not_shared"


@pytest.mark.parametrize(("reply", "expected"), [
    ([vote("m1", applies=["p1"], proof=[])], "missing_participation"),
    ([vote("m1", applies=["p1"], proof=["s999"])], "invalid_citation"),
    ([vote("m1", applies=["p1"], exception=["p1"])], "ambiguous_answer"),
    ([vote("m1", applies=["p1"]), vote("m1", applies=["p1"])], "ambiguous_answer"),
])
def test_invalid_participant_answer_does_not_enter_review(reply, expected):
    def ask(stage, data, schema, prompt):
        if stage == "members-inventory-1":
            return schema(**group("A"))
        assert stage == "members-apply-1-1"
        return schema(answers=reply)

    rows, checks = review(*sample(DEVICES), ask, enumerated=True)
    assert len(rows) == 1 and checks[-1]["status"] == expected


@pytest.mark.parametrize(("decision", "proof", "status"), [
    ("yes", ["s2", "s3"], "missing_evidence"),
    ("yes", ["s1", "s3"], "missing_evidence"),
    ("no", None, "rejected"),
    ("uncertain", None, "unresolved"),
    ("duplicate", None, "covered"),
])
def test_independent_verdict_requires_both_roles(decision, proof, status):
    def ask(stage, data, schema, prompt):
        if stage == "members-inventory-1":
            return schema(**group("B"))
        if stage.startswith("members-apply"):
            return schema(answers=[vote("m1", applies=["p1"])])
        return schema(answers=[confirmation(next(iter(data["questions"])), proof=proof, decision=decision)])

    rows, checks = review(*sample(DEVICES), ask, enumerated=True)
    assert len(rows) == 1 and checks[-1]["status"] == status


def test_separate_sampling_times_are_not_a_cartesian_product():
    source = sample("Survey observations at 08, 15 h.\nPlots E and W.\nE surveyed at 08 h, W at 15 h.",
                    "08, 15", "h")
    source[1][0].update(subject="plots", conditions="survey")

    def ask(stage, data, schema, prompt):
        if stage == "members-inventory-1":
            event = group("E", "W")
            event["events"][0].update(occasion="survey", points={"f1": ["08", "15"]})
            return schema(**event)
        if stage == "members-apply-1-1":
            return schema(answers=[vote("m1", applies=["p1"]), vote("m2", applies=["p2"], excluded=["p1"])])
        if stage == "members-apply-1-2":
            assert list(data["questions"]) == ["m1"]
            assert data["questions"]["m1"]["assigned"] == ["p2"]
            return schema(answers=[vote("m1", excluded=["p2"])])
        return schema(answers=[confirmation(k) for k in data["questions"]])

    rows, checks = review(*source, ask, enumerated=True)
    assert [(r["subject"], r["value"]) for r in rows[1:]] == [("E", "08"), ("W", "15")]


@pytest.mark.parametrize(("text", "value"), [
    ("Stress test used −12 V.", "12"),
    ("Stress test used 2–12 V.", "12"),
    ("Stress test used 112 V.", "12"),
])
def test_clipped_parent_cannot_be_released(text, value):
    def ask(stage, data, schema, prompt):
        assert stage == "members-inventory-1"
        return schema(**group("A"))

    rows, checks = review(*sample(text + "\nA\nA participated", value), ask, enumerated=True)
    assert len(rows) == 1 and checks[-1]["status"] == "unlocated_value"


def test_evidence_must_be_immutable():
    source = sample(DEVICES)
    source[-1]["s1"]["quote"] = "25 V"
    with pytest.raises(InvalidResponseError):
        review(*source, None, enumerated=True)


def test_recheck_missing_roster_once_then_keep_the_parent():
    def ask(stage, data, schema, prompt):
        if stage == "members-inventory-1":
            assert "missing_roster" not in data
        else:
            assert stage == "members-inventory-2"
            assert data["missing_roster"] == {"f1": "stress test"}
        return schema(**group())

    rows, checks = review(*sample(DEVICES), ask, enumerated=True)
    assert len(rows) == 1 and checks[-1]["status"] == "no_candidates"


@pytest.mark.parametrize("value", ["12 to 16", "12–16", "12 ~ 16", "12, 14, 16"])
def test_range_or_partial_list_cannot_supply_two_observations(value):
    def ask(stage, data, schema, prompt):
        assert stage == "members-inventory-1"
        event = group("A")
        event["events"][0]["points"] = {"f1": ["12", "16"]}
        return schema(**event)

    text = f"Stress test used {value} V.\nDevices A, B."
    rows, checks = review(*sample(text, value), ask, enumerated=True)
    assert len(rows) == 1 and checks[-1]["status"] == "unlocated_value"


@pytest.mark.parametrize("occasion,conditions", [("early", "stress tests"), ("", "early tests")])
def test_equal_value_already_assigned_elsewhere_still_needs_a_scope_check(occasion, conditions):
    source = sample("Early and late tests used 12 V.\nDevices A, B.\nBoth attended both tests.")
    old = source[1][0]
    old.update(conditions="stress tests")
    source[1].append({**old, "id": "other", "subject": "A", "scope": "individual",
                      "occasion": occasion, "conditions": conditions})

    def ask(stage, data, schema, prompt):
        if stage == "members-inventory-1":
            event = group("A")
            event["events"][0]["occasion"] = "late"
            return schema(**event)
        if stage.startswith("members-apply"):
            return schema(answers=[vote("m1", applies=["p1"])])
        key = next(iter(data["questions"]))
        assert "other" in data["questions"][key]["same_field"]
        return schema(answers=[dict(confirmation(key), distinction="late tests", distinct_ref="s1")])

    rows, _ = review(*source, ask, enumerated=True)
    assert [r["occasion"] for r in rows if r["subject"] == "A"] == [occasion, "late"]


def test_formula_embeds_unit_only_in_the_final_discrete_point():
    value = r"3, 5, and $9\mathrm{V}$"
    source = sample(f"Stress tests at {value}.\nA and B.\nA used every setting.", value)

    def ask(stage, data, schema, prompt):
        if stage.startswith("members-inventory"):
            event = group("A")
            event["events"][0]["points"] = {"f1": ["3", "5", r"$9\mathrm{V}$"]}
            return schema(**event)
        if stage.startswith("members-apply"):
            return schema(answers=[vote("m1", applies=["p1", "p2", "p3"])])
        return schema(answers=[confirmation(k) for k in data["questions"]])

    rows, _ = review(*source, ask, enumerated=True)
    assert [(r["value"], r["unit"]) for r in rows[1:]] == [("3", "V"), ("5", "V"), (r"$9\mathrm{V}$", "")]


def test_free_arm_can_find_an_unlisted_member_from_identical_source_evidence():
    def ask(stage, data, schema, prompt):
        if stage.startswith("members-inventory"):
            return schema(**group("A"))
        if stage.startswith("members-free"):
            assert "questions" not in data
            assert data["candidates"][0][0]["text"] == "A"
            return schema(answers=[dict(parts=[dict(ref="s2", text="B")], participation=["s3"], applies=["p1"])])
        return schema(answers=[confirmation(k) for k in data["questions"]])

    rows, _ = review(*sample(DEVICES), ask, enumerated=False)
    assert [r["subject"] for r in rows] == ["devices", "B"]


def test_program_restores_omitted_candidate_without_deeming_them_a_participant():
    source = sample(DEVICES)
    source[1].append(dict(source[1][0], id="prior", scope="individual", refs=["s1", "s2"],
                          bindings={"entity": ["s2"], "value": ["s1"]}, subject="C"))

    def ask(stage, data, schema, prompt):
        if stage.startswith("members-inventory"):
            return schema(**group("A"))
        if stage.startswith("members-apply"):
            assert [q["subject"] for q in data["questions"].values()] == ["A", "C"]
            return schema(answers=[vote("m1", applies=["p1"]), vote("m2", excluded=["p1"])])
        return schema(answers=[confirmation(k) for k in data["questions"]])

    rows, checks = review(*source, ask, enumerated=True)
    assert len(rows) == 3
    assert [(c["member"], c["status"]) for c in checks if "member" in c] == [("A", "supported"), ("C", "excluded")]


def test_caption_list_markers_preserve_the_printed_name_and_need_review():
    source = sample("Stress test at 12 V.\n- A-1 -A-2 -A-3\nOnly first two participated.")

    def ask(stage, data, schema, prompt):
        if stage.startswith("members-inventory"):
            return schema(**group("A-1", "A-2", "A-3"))
        if stage.startswith("members-apply"):
            assert len(data["questions"]) == 3
            return schema(answers=[vote("m1", applies=["p1"]), vote("m2", applies=["p1"]),
                                   vote("m3", excluded=["p1"])])
        return schema(answers=[confirmation(k) for k in data["questions"]])

    rows, checks = review(*source, ask, enumerated=True)
    assert [r["subject"] for r in rows[1:]] == ["A-1", "A-2"]
    assert all("review" in d for d in checks if d["status"] == "supported")


def test_results_and_comparisons_do_not_prompt_a_member_assignment():
    source = sample("Average reading was 12 V.")
    source[0]["task"] = dict(description="Record pooled outcomes only.", fields={"setting": "mean reading"})

    def ask(stage, data, schema, prompt):
        assert stage == "members-fields" and set(data) == {"task", "fields"}
        return schema(roles={"k1": "outcome"})

    rows, checks = revise(*source, ask, enumerated=True)
    assert rows == source[1]
    assert checks[0]["status"] == "no_shared_fields"
    assert checks[0]["skipped"] == ["f1"]


def test_field_gate_does_not_turn_outcomes_into_settings_in_mixed_tasks():
    source = sample(DEVICES)
    source[0]["task"]["fields"]["outcome"] = "Device lifetime"
    source[1].append({**source[1][0], "id": "result", "field": "outcome"})

    def ask(stage, data, schema, prompt):
        if stage == "members-fields":
            return schema(roles={"k1": "setup"})
        assert [r[0] for r in data["observations"]] == ["f1"]
        return schema(events=[], not_shared=["f1"])

    rows, checks = revise(*source, ask, enumerated=True)
    assert checks[0]["skipped"] == ["result"]
    assert rows == source[1]


@pytest.mark.parametrize("phrase", ["", "12", "a new trial not in source"])
def test_second_experiment_requires_distinguishing_source_evidence(phrase):
    source = sample(DEVICES)
    source[1].append({**source[1][0], "id": "other", "subject": "A", "scope": "individual", "occasion": "earlier"})

    def ask(stage, data, schema, prompt):
        if stage.startswith("members-inventory"):
            return schema(**group("A"))
        if stage.startswith("members-apply"):
            return schema(answers=[vote("m1", applies=["p1"])])
        key = next(iter(data["questions"]))
        return schema(answers=[dict(confirmation(key), distinction=phrase, distinct_ref="s1")])

    rows, checks = review(*source, ask, enumerated=True)
    assert rows == source[1] and checks[-1]["status"] == "unproven_scope"
