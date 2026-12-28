"""A synthetic site report exercises the public quality profile end to end."""

import pytest

from niceextract import ExtractionError, extract_quality
from niceextract.backends import ReplayBackend


TASK = {"columns": ["site", "season"], "prompt_description": "Report the site name and season."}


def _report():
    return ReplayBackend([
        {"records": [{"record_type": "site", "values": {"entity": "A", "value": "A"},
                      "quotes": {"entity": "Site A.", "value": "Site A."}}]},
        {"claims": [], "disputes": []},
        {"claims": []},
        {"claims": []},
        {"pairs": []},
        {"criteria": [{"field": key, "expected": "general", "requirement": requirement,
                       "distinction": "", "preserve": ""}
                      for key, requirement in [("k1", "Site name"), ("k2", "Reported season")]]},
        {"answers": [{"id": "q1", "actual": "Site A", "issue": "match",
                      "form": "text", "evidence": ["s1"], "use": "other"}]},
    ])


def test_quality_keeps_source_and_does_not_infer_unreported_season():
    result = extract_quality("Site A.", TASK, backend=_report(), max_calls=7)
    assert result["status"] == "needs_review"
    assert result["calls"] == 7
    row, = result["rows"]
    assert row["review"] == "pending"
    assert row["cells"] == {"site": "A", "season": None}
    assert row["value_span"] == {"start": 5, "end": 6, "quote": "A"}


def test_quality_budget_also_covers_field_review():
    with pytest.raises(ExtractionError, match="review/call_limit"):
        extract_quality("Site A.", TASK, backend=_report(), max_calls=6)
