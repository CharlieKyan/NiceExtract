"""Discover source files and retain the exact text used by path-based extraction."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .documents import Document
from .errors import ConfigurationError
from .output_names import batch_name


@dataclass
class SourceFiles:
    paths: list[Path]
    skipped: list[dict[str, str]]
    folder: bool


def _generated(directory: Path) -> bool:
    if (directory / "batch-inputs.json").is_file() or (directory / "diagnostics/manifest.json").is_file():
        return True
    if not (directory / "manifest.json").is_file():
        return False
    return (directory / "execution").is_dir() or all(
        (directory / name).is_file() for name in ("source.md", "middle.json", "content_list.json"))


def discover_inputs(inputs, recursive=False, *, exclude=None):
    if type(recursive) is not bool:
        raise ConfigurationError("recursive must be true or false.")
    paths, skipped, seen = [], [], set()
    folder = False
    suffixes = {".pdf", ".md", ".txt"}
    for value in inputs:
        path = Path(value).resolve()
        if path.is_dir():
            folder = True
            found = []
            def scan_error(exc):
                raise ConfigurationError(f"Cannot scan input directory: {exc.filename}") from exc
            for directory, children, names in os.walk(path, onerror=scan_error):
                parent = Path(directory)
                if _generated(parent) or (exclude is not None and parent == Path(exclude).resolve()):
                    children.clear()
                    continue
                if not recursive:
                    children.clear()
                files = [parent / name for name in names if Path(name).suffix.lower() in suffixes]
                pdfs = {file.stem for file in files if file.suffix.lower() == ".pdf"}
                for file in files:
                    if file.suffix.lower() == ".md" and file.stem in pdfs:
                        skipped.append({"path": str(file), "reason": "same_stem_pdf"})
                    else:
                        found.append(file)
            found.sort(key=lambda file: file.relative_to(path).as_posix())
        else:
            found = [path]
        for file in found:
            if file not in seen:
                seen.add(file)
                paths.append(file)
    if not paths:
        raise ConfigurationError("No PDF, .md or .txt inputs found.")
    return SourceFiles(paths, sorted(skipped, key=lambda item: item["path"]), folder)


def default_path_output(path, table_labels, *, article=None):
    parent = Path(path).resolve().parent / "outputs"
    return parent / batch_name(table_labels, article=article, parent=parent)


def needs_attention(jobs):
    """List only jobs with warnings or failures, without their plans or raw records."""
    return [{k: job[k] for k in ("input", "task", "document_index", "task_index", "status", "exit_code",
                                 "output_dir", "error", "table_fallbacks") if k in job}
            for job in jobs if job.get("exit_code") or job.get("table_fallbacks")
            or job.get("status") not in (None, "complete")]


def write_batch(root, sources, jobs, *, table_label=None, trace=None):
    from .result_index import write_result_index

    payload = {"inputs": [str(p) for p in sources.paths], "skipped": sources.skipped, "jobs": jobs,
               "needs_attention": needs_attention(jobs)}
    if trace is not None:
        payload = trace._mask(payload)
    target = root / "batch-inputs.json"
    scratch = target.with_suffix(".tmp")
    scratch.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    scratch.replace(target)
    write_result_index(root, jobs, table_label=table_label, trace=trace)


def load_source(path, destination, *, prior=None, offline=False, executable=None,
                backend="pipeline", language="ch", method="auto"):
    if path.suffix.lower() != ".pdf":
        if path.suffix.lower() not in {".md", ".txt"}:
            raise ConfigurationError(f"Expected a UTF-8 .md/.txt file or PDF: {path}")
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigurationError(f"Input is not UTF-8: {path.name}") from exc
        return Document.from_text(text, source_name=path.name, representation=(
            "text/markdown" if path.suffix.lower() == ".md" else "text/plain"))
    from .mineru_input import prepare_pdf

    reuse = None
    if prior is not None:
        from .execution import _checkpoint_path
        diagnostics = _checkpoint_path(prior).parent.parent
        run = diagnostics.parent
        candidates = [run / "source", diagnostics / "source"]
        if ((run.parent.parent / "batch-inputs.json").is_file()
                or run.name.startswith("task-") and run.parent.name.startswith("document-")):
            candidates.append(run.parent / "source")
        reuse = next((p for p in candidates if p.is_dir()), None)
    return prepare_pdf(path, destination, executable=executable, backend=backend,
                       language=language, method=method, offline=offline, reuse_from=reuse)
