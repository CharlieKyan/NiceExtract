"""Separate extraction candidates, explicit review decisions, and final records."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from .candidate_validation import _validate_candidate
from .documents import Document
from .evidence import is_missing, rule_matches
from .identity import can_ground_fields
from .models import Candidate, ContractModel, ExtractionResult, FieldValue


class CandidateReview(ContractModel):
    candidate_id: str
    status: Literal["accepted", "rejected", "needs_review", "unreviewed"]
    reviewer: str | None = None
    rationale: str = ""
    origin: Literal["human", "synthetic_fixture", "system"] = "human"
    annotation_ref: str | None = None

    @model_validator(mode="after")
    def verify_attribution(self) -> CandidateReview:
        if self.origin == "system" and self.status in {"accepted", "rejected"}:
            raise ValueError("Structural checks cannot accept or reject a candidate as a reviewed fact")
        if self.status != "unreviewed" and self.origin != "system":
            if not self.reviewer or not self.reviewer.strip() or not self.rationale.strip():
                raise ValueError("A review decision requires a reviewer and rationale")
        return self


class FinalRecord(ContractModel):
    record_id: str
    document_id: str
    source_candidate_id: str
    status: Literal["accepted"] = "accepted"
    record_type: str
    fields: dict[str, FieldValue]


def _record_id(document_id: str, candidate_id: str) -> str:
    digest = hashlib.sha256(json.dumps([document_id, candidate_id]).encode("utf-8")).hexdigest()
    return "record-" + digest[:24]


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _can_accept(extraction: ExtractionResult, candidate: Candidate) -> bool:
    spec = extraction.task.record_types[candidate.record_type]
    # Legacy occurrence IDs cannot be recomputed when any field was unlocated.
    # Keep their former acceptance restriction instead of weakening old archives.
    if extraction.schema_version == "0.1" and any(is_missing(field.value) for field in candidate.fields.values()):
        return False
    required = {name for name, field in spec.fields.items() if field.required}
    required |= set(spec.identity_fields) | set(spec.condition_fields)
    required.update(name for name, field in spec.fields.items() if rule_matches(field.required_when, candidate.fields))
    return (
        can_ground_fields(candidate.fields)
        and not candidate.needs_review
        and all(name in candidate.fields and not is_missing(candidate.fields[name].value) for name in required)
        and all(name in candidate.measurements and not candidate.measurements[name].issues for name in spec.measurement_groups)
        and not any(item.candidate_id == candidate.candidate_id and item.severity == "review" for item in extraction.review)
    )


class ExtractionArchive(ContractModel):
    """A self-contained D1 snapshot; final records require explicit reviews.

    A human origin records the caller's attribution, not an independently
    authenticated identity. Synthetic fixtures are never labelled expert gold.
    """

    archive_schema_version: Literal["0.1"] = "0.1"
    document: Document
    extraction: ExtractionResult
    reviews: list[CandidateReview]
    records: list[FinalRecord] = Field(default_factory=list)

    @model_validator(mode="after")
    def verify_links(self) -> ExtractionArchive:
        if self.extraction.table_results or self.extraction.table_fallbacks:
            raise ValueError("Table results are observe-only and cannot enter the prose acceptance archive. Save the complete ExtractionResult JSON instead.")
        if self.extraction.schema_version == "0.5":
            from .automatic_provenance import validate_automatic_provenance
            validate_automatic_provenance(self.extraction)
        source = self.extraction.source
        if source.sha256 != self.document.text_sha256 or source.character_count != self.document.character_count:
            raise ValueError("Extraction and document must reference identical source text")
        if source.document_id is not None and source.document_id != self.document.document_id:
            raise ValueError("Extraction document ID does not match")
        if source.name != self.document.source_name:
            raise ValueError("Extraction and document source names must agree")
        pdf_source = self.document.structure.pdf_source if self.document.structure else None
        if pdf_source != self.extraction.pdf_source:
            raise ValueError("The archive must preserve the document's PDF page index.")
        candidates = {item.candidate_id: item for item in self.extraction.candidates}
        if len(candidates) != len(self.extraction.candidates):
            raise ValueError("Candidate IDs must be unique")
        if self.extraction.run.candidate_count != len(candidates):
            raise ValueError("Run candidate count must agree with the candidate snapshot")
        for candidate in candidates.values():
            _validate_candidate(self.document, self.extraction, candidate)
        for item in self.extraction.review:
            if item.candidate_id not in candidates or (item.field is not None and item.field not in self.extraction.task.record_types[candidates[item.candidate_id].record_type].fields):
                raise ValueError("Extraction review items must reference existing candidates and task fields")
        for link in self.extraction.links:
            if len(link.candidate_ids) < 2 or len(link.candidate_ids) != len(set(link.candidate_ids)) or set(link.candidate_ids) - candidates.keys():
                raise ValueError("Candidate links must reference distinct existing candidates")
            names = link.compared_fields + link.differing_fields + link.unresolved_fields
            if any(set(names) - self.extraction.task.record_types[candidates[key].record_type].fields.keys()
                   for key in link.candidate_ids):
                raise ValueError("Candidate links must reference fields declared for their candidates")
        reviews = {item.candidate_id: item for item in self.reviews}
        if len(reviews) != len(self.reviews) or reviews.keys() != candidates.keys():
            raise ValueError("Each candidate needs exactly one review state")
        accepted = {key for key, review in reviews.items() if review.status == "accepted"}
        for key in accepted:
            if not _can_accept(self.extraction, candidates[key]):
                raise ValueError("Accepted candidates must pass required-field and exact-evidence checks")
        records = {item.source_candidate_id: item for item in self.records}
        if len(records) != len(self.records) or records.keys() != accepted:
            raise ValueError("Final records must correspond exactly to explicitly accepted candidates")
        for candidate_id, record in records.items():
            candidate = candidates[candidate_id]
            if record.document_id != self.document.document_id or record.record_id != _record_id(self.document.document_id, candidate_id):
                raise ValueError("Final record identity or document reference is invalid")
            if record.record_type != candidate.record_type or _canonical(record.model_dump()["fields"]) != _canonical(candidate.model_dump()["fields"]):
                raise ValueError("Final records must preserve their reviewed candidate fields and evidence")
        return self


def create_archive(
    document: Document, extraction: ExtractionResult,
    reviews: list[CandidateReview] | None = None,
) -> ExtractionArchive:
    """Create an archive; structural success alone never creates final records."""
    document = Document.model_validate(document.model_dump())
    extraction = ExtractionResult.model_validate(extraction.model_dump())
    explicit = [CandidateReview.model_validate(item.model_dump()) for item in (reviews or [])]
    by_id = {item.candidate_id: item for item in explicit}
    candidate_ids = {item.candidate_id for item in extraction.candidates}
    if len(by_id) != len(explicit) or by_id.keys() - candidate_ids:
        raise ValueError("Review IDs must be unique and refer to existing candidates")
    ordered_reviews = []
    records = []
    for candidate in extraction.candidates:
        review = by_id.get(candidate.candidate_id)
        if review is None:
            review = CandidateReview(
                candidate_id=candidate.candidate_id,
                status="needs_review" if candidate.needs_review else "unreviewed",
                origin="system", rationale="Unresolved structural or evidence checks." if candidate.needs_review else "No review decision has been supplied.",
            )
        ordered_reviews.append(review)
        if review.status == "accepted":
            records.append(FinalRecord(
                record_id=_record_id(document.document_id, candidate.candidate_id),
                document_id=document.document_id, source_candidate_id=candidate.candidate_id,
                record_type=candidate.record_type,
                fields={name: field.model_copy(deep=True) for name, field in candidate.fields.items()},
            ))
    return ExtractionArchive(document=document, extraction=extraction, reviews=ordered_reviews, records=records)
