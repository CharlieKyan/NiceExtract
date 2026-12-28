"""A growing extraction keeps one verification ledger across multiple restarts."""

import pytest

from niceextract import RunTrace, extract
from niceextract.backends import ReplayBackend
from niceextract.errors import ConfigurationError
from niceextract.verification import build_verification
from test_verification_loop import LookupBackend


def test_each_new_group_can_use_only_the_remaining_calls(tmp_path):
    sentences = [f"Sample {name} has a mass of {value} g." for name, value in zip("ABC", (17, 18, 19))]
    text = "\n\n".join(sentences)
    records = []
    previous = None
    for n, sentence in enumerate(sentences, 1):
        values = {"entity": "Sample " + "ABC"[n - 1], "value": str(16 + n), "unit": "g", "conditions": None}
        records.append({"record_type": "mass", "values": values,
                        "quotes": {k: sentence if v else "" for k, v in values.items()}})
        current = extract(text, prompt_description="Extract reported specimen mass.",
                          field_list={"mass": "The mass of the individual sample."},
                          backend=ReplayBackend([{"records": records}], output_protocol="flat-v1"))
        if n < len(sentences):
            current.format_status = "partial_execution"
            current.chunk_failures = [{"chunk_id": "unread", "kind": "prose", "code": "call_budget_exhausted",
                                       "body_segments": [{"start": text.index(sentences[n]), "end": len(text)}]}]
        trace = RunTrace(tmp_path / str(n))
        trace.write_json("extraction-result.json", current.model_dump(mode="json"))
        backend = LookupBackend(unknown=True)
        options = dict(table_subject="individual samples", max_calls=3, backend_identity="same-model")
        package = build_verification(text, current, backend=backend, trace=trace, resume_from=previous, **options)
        assert [r.chunk_id for r in backend.requests] == [f"verify-{n:04d}"]
        assert package["budget"]["reserved"] == n
        assert len({o for j in package["jobs"] for o in j["observation_ids"]}) == n
        previous = trace.directory / "analysis/checkpoint.json"

    archived = tmp_path / "3/analysis/coverage/source-1.json"
    archived.write_text("{}", encoding="utf-8")
    offline = LookupBackend()
    with pytest.raises(ConfigurationError, match="damaged|incompatible"):
        build_verification(text, current, backend=offline, resume_from=previous, check_only=True, **options)
    assert offline.requests == []
