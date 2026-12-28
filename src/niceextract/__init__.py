"""NiceExtract: schema-driven extraction with source-linked evidence."""

from .decisions import DecisionBackend, DecisionResult, DecisionTask, validate_decision
from .models import (
    BackendResponse, Candidate, EvidenceRef, ExtractionBackend, ExtractionRequest, GenerationOptions,
    ContextOptions, ExecutionOptions, ExtractionResult, FieldSpec, RecordSpec, TaskSpec, OutputProtocol, RangeBinding,
    TableExtractionResult,
)
from .pipeline import extract, load_task
from .parallel_runtime import ExtractionJobResult
from .documents import Document, DocumentMetadata
from .structure import DocumentStructure, build_structure
from .archive import CandidateReview, ExtractionArchive, FinalRecord, create_archive
from .storage import load_archive, load_document, save_archive, save_document
from .diagnostics import RunTrace
from .config import BackendConfig, resolve_backend_config
from .registry import BackendRegistry, default_registry
from .providers import available_models, resolve_model_config
from .automatic import ModelConnection
from .dataset import assemble_dataset, query_dataset
from .dataset_io import assemble_from_files, export_observations, save_dataset
from .dataset_organization import organize_dataset
from .row_task import describe_rows
from .first_read import first_read
from .first_read_audit import compare_views
from .numeric_focus import numeric_focus
from .qualitative import review_descriptions
from .task_chat import prepare_task_chat

from .compare_evidence import compare_evidence

__version__ = "0.1.0"

from .bridge import ExtractionError, extract_quality

__all__ = [
    "extract_quality", "ExtractionError",
    "__version__", "extract", "load_task", "compare_evidence", "ExtractionJobResult", "TaskSpec", "RecordSpec", "FieldSpec",
    "ExtractionBackend", "ExtractionRequest", "BackendResponse", "ExtractionResult",
    "Candidate", "EvidenceRef", "DecisionBackend", "DecisionTask", "DecisionResult",
    "validate_decision",
    "Document", "DocumentMetadata", "CandidateReview", "FinalRecord", "ExtractionArchive",
    "create_archive", "save_archive", "load_archive", "save_document", "load_document",
    "RunTrace",
    "GenerationOptions", "BackendConfig", "resolve_backend_config", "BackendRegistry", "default_registry",
    "available_models", "resolve_model_config",
    "ExecutionOptions",
    "ContextOptions", "DocumentStructure", "build_structure",
    "OutputProtocol", "RangeBinding",
    "ModelConnection",
    "TableExtractionResult",
    "assemble_dataset", "query_dataset", "assemble_from_files", "save_dataset", "export_observations", "organize_dataset",
    "describe_rows", "first_read", "compare_views", "prepare_task_chat", "numeric_focus", "review_descriptions",
]
