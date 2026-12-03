import pytest

from attestextract.dataset_citation import check_reading


@pytest.mark.parametrize("printed, requested, located", [
    ("wt %", "wt%", True),
    ("wt%", "wt %", True),
    ("mol\u202f%", "mol%", True),
    ("vol. %", "vol.%", True),
    ("mol %", "wt%", False),
    ("wt %", "%", False),
    ("wt %/h", "wt%", False),
    ("wt %/h", "wt%/h", True),
    ("wt % per hour", "wt%", False),
    ("wt % h⁻¹", "wt%", False),
    ("mol %, while the binder accounted for 16 wt %", "wt%", False),
    ("\nwt %", "wt%", False),
])
def test_percentage_basis_stays_with_the_cited_value(printed, requested, located):
    text = f"Coupon M contained 7.2 {printed}."
    obs = {"entity": "Coupon M", "source_kind": "prose", "value": "7.2", "unit": requested,
           "source_evidence": [{"fields": ["value"], "quote": text, "span": {"start": 0, "end": len(text)}}]}
    result = check_reading(text, obs, allow_search=False)
    assert (result["citation_status"] == "located") == located
    if located:
        assert result["citation_evidence"] == [{"start": 0, "end": len(text), "quote": text}]


def test_value_ending_in_mol_cannot_truncate_a_molar_percent():
    text = "Gauge L recorded 3 mol %."
    obs = {"entity": "Gauge L", "source_kind": "prose", "value": "3 mol", "unit": "mol",
           "source_evidence": [{"fields": ["value"], "quote": text, "span": {"start": 0, "end": len(text)}}]}
    assert check_reading(text, obs)["citation_status"] == "unverified"


@pytest.mark.parametrize("header, requested, located", [
    ("Binder (wt %)", "wt%", True),
    ("Binder (wt%)", "wt %", True),
    ("Binder wt %", "%", False),
    ("Binder (mol %)", "wt%", False),
    ("Rate (wt %/h)", "wt%", False),
    ("wt %/h", "h", False),
    ("Rate wt %/h", "h", False),
    ("Amount mg/L", "L", False),
    ("Rate / h", "h", True),
    ("wt %/h", "wt%/h", True),
    ("Recovery %", "%", True),
])
def test_only_the_linked_header_can_supply_a_percentage_basis(header, requested, located):
    source = f"{header} | Elsewhere (wt %)\n7.2 | 19.4 wt %"
    start = source.index("7.2")
    cell = {"start": start, "end": start + 3, "quote": "7.2"}
    heading = {"start": 0, "end": len(header), "quote": header}
    obs = {"entity": "Coupon M", "source_kind": "table", "value": "7.2", "unit": requested,
           "source_evidence": [{"fields": ["unit"], "span": heading}],
           "table_context": {"value": cell, "headers": [heading]}}
    result = check_reading(source, obs, allow_search=False)
    assert (result["citation_status"] == "located") == located
    if located:
        assert result["citation_evidence"] == [cell, heading]
