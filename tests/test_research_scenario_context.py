from attestextract.dataset_research_context import add_scenario_context


def context(source, readings, *, notes=False):
    observations, proofs = [], []
    for oid, (value, occurrence) in enumerate(readings):
        begin = source.index(occurrence)
        observations.append({"observation_id": oid, "source_kind": "prose", "field": "state", "value": value,
                             "source_evidence": [{"quote": occurrence, "fields": ["value"],
                                                  "span": {"start": begin, "end": begin + len(occurrence)}}]})
        proofs.append({"observations": [oid]})
    data = {"observations": observations, "lineage": {"rows": proofs}, "identity_fields": []}
    add_scenario_context(data, source)
    output = []
    for row in proofs:
        spans = [s for note in row.get("research_notes", []) for s in note["evidence"]]
        for s in spans:
            assert source[s["start"]:s["end"]] == s["quote"]
        output.append(row.get("research_notes", []) if notes else [s["quote"].strip() for s in spans])
    return output


def test_selected_case_persists_only_in_its_section_and_times_stay_with_each_result():
    choice = "At 8 revolutions per second we selected case C for the fatigue analysis."
    source = f"## Fatigue\n{choice}\n\nAt day 4, Unit B stiffened; at day 9, it softened.\n\n## Controls\nUnit A cracked."
    findings = [("stiffened", "Unit B stiffened"), ("softened", "it softened"), ("cracked", "Unit A cracked")]
    assert context(source, findings) == [[choice, "At day 4"], [choice, "at day 9"], []]


def test_paragraph_setting_stops_at_end_and_never_borrows_the_other_conditional_arm():
    source = ("由施加载荷为 18 N 下的形貌可知，第2天时，甲片出现弯曲；第5天时，乙片逐渐恢复。"
              "当施加载荷为 9 N 时，乙片断裂。\n\n另一段的甲片发生脱落。")
    findings = [(v, v) for v in ("出现弯曲","逐渐恢复","断裂","发生脱落")]
    assert context(source, findings) == [["施加载荷为 18 N", "第2天时"], ["施加载荷为 18 N", "第5天时"], [], []]


def test_multiple_settings_in_comparison_do_not_create_a_shared_context():
    source = "在加载力分别为12和17 N下，甲片弯曲，乙片断裂。"
    assert context(source, [("弯曲", "甲片弯曲"), ("断裂", "乙片断裂")]) == [[], []]
    source = "没有选择方案A进行试验。钢板在实际运转过程中发生倾斜。"
    assert context(source, [("倾斜", "发生倾斜")]) == [[]]


def test_unheaded_selection_cannot_attach_its_setting_to_the_next_paragraph():
    source = "We selected case B for this test. The sleeve rotated.\n\nThe other specimen fractured."
    result = context(source, [("rotated", "The sleeve rotated"), ("fractured", "specimen fractured")])
    assert result == [["We selected case B for this test."], []]


def test_degree_notation_remains_original_in_proof_and_readable_in_the_note():
    spelling = r"$3 6 ^ { \circ } \mathrm { F }$"
    source = f"在设定值为 {spelling} 下，钢片产生弯曲。另一方面，钢片逐渐恢复。"
    notes = context(source, [("逐渐恢复", "钢片逐渐恢复")], notes=True)[0]
    assert "36 °F" in notes[0]["text"]
    assert spelling in notes[0]["evidence"][0]["quote"]
