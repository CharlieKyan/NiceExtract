"""Exercise the real question builder on synthetic changes of owner, field and scope."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from attestextract.jev_backend import LocalJev
from attestextract.jev_evidence_review import review_evidence_rows


def span(source, sentence):
    start = source.index(sentence)
    return {"start": start, "end": start + len(sentence), "quote": sentence}


def reading(source, sentence, field, value, owner, *, scope=None):
    proof = span(source, sentence)
    return {"observation_id": field, "field": field, "value": value, "source_kind": "prose",
            "entity": owner, "source_evidence": [{"fields": ["value", "entity"], "span": proof, "quote": sentence}],
            "evidence": [proof], "record_group": "series", "property_scope": scope,
            "direct": {"id": owner, "label": owner, "status": "supported", "basis": "explicit_definition",
                       "evidence": [proof]}, "target": {}, "fit": {}, "row_ids": []}


def snapshot(source, definitions, readings):
    return {"dataset_version": "2", "source_sha256": sha256(source.encode()).hexdigest(),
            "row_subject": "Named stations and their probes", "schema": list(definitions),
            "field_definitions": definitions, "observations": readings,
            "lineage": {"objects": [], "relations": [], "evidence": []}}


def cases():
    fields = {"station": "Station name", "temperature": "Measured temperature of a station's probe"}
    for title, first, second, who, expected in (
        ("unique owner", "Station A contains P1.", "Station B contains P2.", "P1", "Station A"),
        ("swapped installation", "Station A contains P2.", "Station B contains P1.", "P1", "Station B"),
        ("unidentified probe", "Station A contains P1.", "Station B contains P2.", "an unidentified probe", "blocked"),
    ):
        sentence = "At the outlet, " + who + " measured 62 °C."
        source = " ".join((first, second, sentence))
        obs = reading(source, sentence, "temperature", "62", who)
        obs["filing_subjects"] = [{"id": name, "label": name, "evidence": [span(source, link)]}
                                  for name, link in (("Station A", first), ("Station B", second))]
        yield title, source, snapshot(source, fields, [obs]), "temperature", "row_subject", expected
    sentence = "Probe P1 measured 62 °C while the station average was 49 °C."
    for title, definition, expected in (
        ("probe reading", "Temperature measured by the named probe", "accept"),
        ("different statistic in the same sentence", "Average temperature across the whole station", "exclude"),
    ):
        obs = reading(sentence, sentence, "temperature", "62", "P1")
        yield (title, sentence, snapshot(sentence, {**fields, "temperature": definition}, [obs]),
               "temperature", "field_fit", expected)
    second = "Probe P1 measured 23 °C at the outlet."
    for title, sentence, expected in (
        ("individual lengths", "Probes P1 and P2 each measured 12 cm in length.", "shared"),
        ("mean across probes", "Probes P1 and P2 averaged 12 cm in length.", "not_shared"),
    ):
        source = sentence + " " + second
        obs = reading(source, sentence, "length", "12", "Probes P1 and P2", scope="object")
        member = reading(source, second, "temperature", "23", "P1")
        yield (title, source, snapshot(source, {**fields, "length": "Individual probe length"}, [obs, member]),
               "length", "shared_scope", expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, help="Optional local Intern-Decision-4B checkpoint")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    engine = LocalJev(args.checkpoint) if args.checkpoint else None
    summaries = []
    for title, source, data, oid, axis, expected in cases():
        for reverse in (False, True):
            result = review_evidence_rows(data, source, subject_label_field="station",
                                          observation_ids=[oid], axes=[axis], engine=engine,
                                          reverse_options=reverse)
            question, = result["items"]
            answer = question["answer"]
            chosen = answer["choice"] if answer else question["status"]
            selected = question["options"].get(chosen, {})
            chosen = selected.get("label", chosen)
            summaries.append({"case": title, "reversed": reverse, "expected": expected, "observed": chosen,
                              "matches": chosen == expected if engine else None, "question": question,
                              "model_identity": result["model_identity"]})
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(summaries, stream, ensure_ascii=False, indent=2)
    print("Wrote", len(summaries), "synthetic cases with option order counted separately.")
    if engine:
        print("Expected outcomes:", sum(r["matches"] for r in summaries), "/", len(summaries))


if __name__ == "__main__":
    main()
