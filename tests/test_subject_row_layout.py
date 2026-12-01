"""Source-linked reader table cases independent of any paper or domain vocabulary."""

from collections import defaultdict

from attestextract.dataset_subject_rows import organize_subject_rows, schema_rows


def reading(oid, field, value, **kwargs):
    pos = int(oid[1:]) * 10
    span = {"start": pos, "end": pos + len(str(value)), "quote": str(value)}
    return dict({"observation_id": oid, "field": field, "value": value, "entity": "B",
                 "direct": {"id": "object-b", "label": "B"}, "target": {"id": "object-b", "label": "B"},
                 "conditions": None, "measurement_use": "unspecified", "purpose": "unspecified",
                 "statement_basis": "reported", "citation_status": "located", "citation_evidence": [span]},
                **kwargs)


def snapshot(groups):
    fields = ["name", *dict.fromkeys(o["field"] for group in groups for o in group if o["field"] != "name")]
    rows, proofs, obs, identities = [], [], [], {}
    for i, group in enumerate(groups):
        row = dict.fromkeys(fields)
        row["name"] = "old filing name"
        cells = defaultdict(list)
        for o in group:
            oid, f = o["observation_id"], o["field"]
            row[f] = o["value"] if row[f] is None or f == "name" else f'{row[f]};{o["value"]}'
            cells[f].append(oid)
            if f != "name":
                cells["name"].append(oid)
            o.update(row_ids=[f"r{i}"], delivery="confirmed")
            obs.append(o)
            identities[oid] = {"key": "subject-B", "label": "B", "evidence": [{"quote": "B", "start": 0, "end": 1}],
                               "statement_basis": "reported", "reason": "named by the source"}
        rows.append(row)
        proofs.append(dict(row_id=f"r{i}", cells=dict(cells), observations=[o["observation_id"] for o in group],
                           context=[], delivery="confirmed", status="已入表", subject_id="old", subject_label="old filing name"))
    return (dict(schema=fields, identity_fields=["name"], source_sha256="paper", subject_label_field="name",
                 rows=rows, status_column="status", lineage={"rows": proofs, "evidence": []}, observations=obs),
            identities)


def test_fixed_attribute_once_as_fact_at_two_conditions_and_duplicate_source():
    rows = [[reading("o1", "material", "steel", property_scope="object")],
            [reading("o2", "rise", 8, conditions="1 h")],
            [reading("o3", "rise", 12, conditions="2 h")],
            [reading("o4", "material", "steel", property_scope="object")]]
    data, ids = snapshot(rows)
    organize_subject_rows(data, ids)
    assert data["rows"] == [{"name":"B", "material":"steel", "rise":8}, {"name":"B", "material":"steel", "rise":12}]
    assert data["observations"][3]["corroborates"] == "o1"
    proofs = data["lineage"]["rows"]
    assert [r["cells"]["rise"] for r in proofs] == [["o2"], ["o3"]]
    assert proofs[0]["cells"]["material"] == proofs[1]["cells"]["material"] == ["o1","o4"]
    assert [v["evidence"][0]["start"] for v in proofs[0]["cell_annotations"]["material"]] == [10,40]
    assert all(v["value"] == "B" for r in proofs for v in r["cell_annotations"]["name"])
    assert data["observations"][0]["row_ids"] == [p["row_id"] for p in proofs]


def test_no_pair_by_list_order_or_unscoped_numeric_equality():
    data, ids = snapshot([[reading("o1","rise",8)], [reading("o2","rise",8)],
                          [reading("o3","speed",3)], [reading("o4","speed",5)]])
    organize_subject_rows(data, ids)
    assert len(data["rows"]) == 4
    assert all(sum(r[c] is not None for c in ("rise","speed")) == 1 for r in data["rows"])
    assert not any(o.get("corroborates") for o in data["observations"])


def test_same_fact_and_two_text_readings_at_different_purposes_stay_separate():
    data, ids = snapshot([[reading("o1","setting","cold", measurement_use="measured")],
                          [reading("o2","setting","cold", measurement_use="model_input")],
                          [reading("o3","appearance","dark", property_scope="occasion")]])
    organize_subject_rows(data, ids, fixed_fields=["appearance"])
    assert sum(r["appearance"] == "dark" for r in data["rows"]) == 1
    assert sum(r["setting"] == "cold" for r in data["rows"]) == 2


def test_decompose_old_aggregate_and_pair_only_with_matching_table_statistic():
    # One old display row packs two quantities' min and mean behind a string.
    data, ids = snapshot([[reading("o1","mass",8,record_group="table-row-2",statistic_kind="min",statistic_parts={"min":8}),
                           reading("o2","mass",12,record_group="table-row-2",statistic_kind="avg",statistic_parts={"avg":12}),
                           reading("o3","size",3,record_group="table-row-2",statistic_kind="min",statistic_parts={"min":3}),
                           reading("o4","size",5,record_group="table-row-2",statistic_kind="avg",statistic_parts={"avg":5})]])
    organize_subject_rows(data, ids)
    assert [(r["mass"],r["size"]) for r in data["rows"]] == [(8,3),(12,5)]
    assert data["lineage"]["rows"][1]["statistics"]["size_avg"] == {"value":5,"observations":["o4"]}


def test_correct_only_subject_label_cell_and_keep_other_source_citations():
    data, ids = snapshot([[reading("o1","material","steel")],[reading("o2","site","A")],
                          [reading("o3","name","group U")], [reading("o4","mass",8)]])
    ids["o4"] = {"action":"withhold","reason":"Different source subject"}
    organize_subject_rows(data, ids)
    assert data["rows"][0] == {"name":"B","material":"steel","site":"A","mass":None}
    assert data["rows"][1]["name"] == "group U"
    assert data["lineage"]["rows"][1]["cell_annotations"]["name"][0]["evidence"][0]["quote"] == "group U"
    assert data["observations"][3]["row_ids"] == []
    assert data["observations"][3]["delivery"] == "detail"
    assert data["subject_organization"]["withheld_observations"] == ["o4"]


def test_unresolved_same_spelling_cannot_combine_across_original_rows():
    data, _ = snapshot([[reading("o1","material","steel")],[reading("o2","site","A")]])
    organize_subject_rows(data,{})
    assert len(data["rows"]) == 2
    assert [p["original_row_ids"] for p in data["lineage"]["rows"]] == [["r0"],["r1"]]


def test_unknown_secondary_identity_remains_attached_to_the_measurement():
    data, ids = snapshot([[reading("o1","station","K"),reading("o2","mass",10)]])
    data["identity_fields"] = ["name","station"]
    del ids["o1"]
    organize_subject_rows(data, ids)
    assert data["rows"] == [{"name":"B","station":"K","mass":10}]
    assert data["lineage"]["rows"][0]["cells"]["station"] == ["o1"]
    assert data["observations"][0]["row_ids"] == data["observations"][1]["row_ids"]


def test_explicit_canonical_name_can_replace_full_form_in_schema_and_keep_original_reading():
    data, ids = snapshot([[reading("o1", "name", "Bearing B")], [reading("o2", "material", "steel")]])
    for identity in ids.values():
        identity["reviewed"] = True
    organize_subject_rows(data, ids)
    assert data["rows"] == [{"name": "B", "material": "steel"}]
    assert data["observations"][0]["value"] == "Bearing B"
    annotations = data["lineage"]["rows"][0]["cell_annotations"]["name"]
    assert all(a["value"] == "B" and a["evidence"][0]["quote"] == "B" for a in annotations)


def test_parallel_ranges_must_share_the_source_sentence_and_entity_anchor():
    def get_rows(source):
        def span(text):
            a = source.index(text)
            return {"start": a, "end": a + len(text), "quote": text}
        entity = {"fields": ["entity"], "span": span("Rotor B")}
        rows = [[reading("o1", "width", "2-4", purpose="reported_range", numeric_shape="range",
                         measurement_use="measured", citation_evidence=[span("2-4")], source_evidence=[entity])],
                [reading("o2", "height", "4-9", numeric_shape="range", measurement_use="measured",
                         citation_evidence=[span("4-9")], source_evidence=[entity])]]
        data, ids = snapshot(rows)
        return organize_subject_rows(data, ids, source=source)["rows"]
    assert len(get_rows("Rotor B has width 2-4 and height 4-9.")) == 1
    assert len(get_rows("Rotor B has width 2-4. The other test has height 4-9.")) == 2


def test_schema_export_shows_bound_and_common_scale_without_modifying_source_reading():
    rows = [[reading("o1", "depth", "1000", numeric_shape="bound", numeric_unit="m",
                     numeric_value={"lower_bound": "1000", "bound_operator": ">=", "qualifier": "一般"})],
            [reading("o2", "area", "(20-30)×10^-3", numeric_shape="range", numeric_unit="mm²",
                     numeric_value={"min": "20", "max": "30", "scale": "×10^-3"})]]
    data, ids = snapshot(rows)
    organize_subject_rows(data, ids)
    display, = schema_rows(data)
    assert display["depth"] == "一般 ≥1000 m"
    assert display["area"] == "(20-30)×10^-3 mm²"
    assert data["rows"][0]["depth"] == "1000"
    assert data["rows"][0]["area"] == "(20-30)×10^-3"
