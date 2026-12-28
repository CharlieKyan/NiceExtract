from niceextract.dataset_research import _prose_owner


def observation(source, **changes):
    span = {"start": 0, "end": len(source)}
    return {"field": "surface", "value": "条带状纹理", "value_role": "description",
            "conditions": "照明下", "source_kind": "prose", "source_property": "纹理",
            "entity": "实验室北区的面板", "direct": {"alias_names": ["面板"]},
            "citation_status": "located", "citation_evidence": [{**span, "quote": source}],
            "source_evidence": [{"fields": ["value", "entity"], "span": span, "quote": source}],
            **changes}


def test_printed_subject_keeps_only_what_the_description_actually_names():
    source = "面板在照明下呈条带状纹理。"
    label, evidence, _ = _prose_owner(source, observation(source))
    assert label == "面板"
    assert all(source[e["start"]:e["end"]] == e["quote"] for e in evidence)
    source = "Panel under load exhibits stripes."
    english = observation(source, entity="North Panel", value="stripes", conditions="load",
                          source_property="surface", direct={"alias_names": ["Panel"]})
    assert _prose_owner(source, english)[0] == "Panel"


def test_a_negation_another_subject_or_a_model_only_alias_cannot_transfer_a_description():
    for source in ("面板在照明下并非条带状纹理。", "面板附近的材料呈条带状纹理。",
                   "面板和对照在照明下呈条带状纹理。", "面板不在照明下呈条带状纹理。",
                   "面板在照明下，夹具呈条带状纹理。", "面板在照明下呈条带状纹理吗？",
                   "面板在照明下呈条带状纹理，但这个结论已被推翻。", "面板呈条带状纹理。另一个对象在照明下。"):
        assert _prose_owner(source, observation(source)) is None
    source = "面板在照明下呈条带状纹理。"
    assert _prose_owner(source, observation(source, direct={"alias_names": ["另一面板"]})) is None


def test_public_query_returns_the_same_printed_subject_and_scope_as_the_row():
    from niceextract import query_dataset
    from test_research_projection import project, record, view

    source = "面板在照明下呈条带状纹理（图3D）。"
    name = "实验室北区的面板"
    reading = record("surface", name, "条带状纹理", None, source, "照明下")
    reading.update(value_role="description", source_property="纹理")
    data = view([reading], source, fields={"name": "样品", "surface": "纹理"}, row_subject=None)
    obs, = data["observations"]
    obs["direct"].update(label=name, alias_names=["面板"], scope="北区")
    table = project(data, source)
    assert table["rows"] == [{"name": "面板", "surface": "条带状纹理"}]
    item, = query_dataset(table, "面板", field="surface")
    assert item["direct"]["label"] == item["entity"] == "面板"
    assert item["direct"]["scope"] is None
    assert item["conditions"] == "照明下"
    assert not query_dataset(table, name, field="surface")
    assert table["observations"][0]["direct"]["label"] == name
