"""Prepare one exact Markdown representation with the local MinerU 3.4.4 runtime."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .documents import Document


_VERSION = "3.4.4"
_PREPARE = "Prepare local weights with mineru-models-download -m all in the selected MinerU environment."
_REQUIRED = ("source.md", "content_list.json", "middle.json")


def _json(path):
    return json.loads(path.read_bytes().decode("utf-8"))


def _sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@lru_cache(maxsize=4096)
def _weight_hash(path, size, modified_ns, changed_ns):
    # Model repositories can exceed several GB. Invalidate on file identity changes.
    return _sha256(path)


def _model_identity(config, backend):
    digest = hashlib.sha256()
    roots = config.get("models-dir", {})
    for key in (("pipeline", "vlm") if backend == "hybrid-engine" else ("pipeline",)):
        location = roots.get(key)
        if not location:
            return None
        root = Path(location).expanduser()
        files = sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith("."))
        if not files:
            return None
        for path in files:
            stat = path.stat()
            value = _weight_hash(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            digest.update(f"{key}/{path.relative_to(root).as_posix()}\0{value}\n".encode())
    return digest.hexdigest()


def _discover_models(config):
    """Recover the pinned 3.4.4 repositories from native caches without network access."""
    roots = config.setdefault("models-dir", {})
    source = os.getenv("MINERU_MODEL_SOURCE", config.get("model-source", "auto"))
    hf_home = Path(os.getenv("HF_HOME", Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")) / "huggingface"))
    hf = Path(os.getenv("HF_HUB_CACHE", os.getenv("HUGGINGFACE_HUB_CACHE", hf_home / "hub")))
    ms = Path(os.getenv("MODELSCOPE_CACHE", Path.home() / ".cache/modelscope/hub")) / "models/OpenDataLab"
    for key, repo in (("pipeline", "PDF-Extract-Kit-1.0"), ("vlm", "MinerU2.5-Pro-2605-1.2B")):
        if key in roots:
            if not isinstance(roots[key], str):
                from .errors import ConfigurationError
                raise ConfigurationError("MinerU model directories must be local paths.")
            continue
        candidates = []
        head = hf / f"models--opendatalab--{repo}"
        ref = head / "refs/main"
        if source != "modelscope" and ref.is_file():
            revision = ref.read_text(encoding="ascii").strip()
            if re.fullmatch(r"[0-9a-f]{40,64}", revision):
                candidates.append(("huggingface", head / "snapshots" / revision))
        if source != "huggingface":
            candidates.append(("modelscope", ms / repo.replace(".", "___")))
        for provider, root in candidates:
            if root.is_dir():
                roots[key] = str(root)
                if source not in {"modelscope", "huggingface", "local"}:
                    config["model-source"] = provider
                break


def _runtime_python(executable):
    from .errors import ConfigurationError

    if executable is None:
        # The API may be invoked by full interpreter path without activating its venv.
        import sysconfig

        executable = shutil.which("mineru", path=sysconfig.get_path("scripts")) or shutil.which("mineru")
    command = shutil.which(str(executable)) if executable else None
    if not command:
        raise ConfigurationError("Install the [pdf] extra or select the MinerU 3.4.4 executable.")
    directory = Path(command).resolve().parent
    names = (directory / "python.exe", directory.parent / "python.exe") if os.name == "nt" else (directory / "python",)
    for python in names:
        if python.is_file():
            return python
    raise ConfigurationError("Select the mineru executable in its Python environment's Scripts or bin directory.")


@lru_cache(maxsize=16)
def _runtime_backend(python, requested, device, visible_devices, modified):
    from .errors import ConfigurationError

    command = [str(python), "-I", __file__, "probe", requested]
    result = subprocess.run(command, capture_output=True, check=False)
    if result.returncode:
        raise ConfigurationError("The selected Python environment requires MinerU 3.4.4 with PDF dependencies.")
    backend = result.stdout.strip().decode("ascii")
    if backend not in {"pipeline", "hybrid-engine"}:
        raise ConfigurationError("Unable to identify the local MinerU backend.")
    return backend


def _settings(python, backend, language, method):
    from .errors import ConfigurationError

    if backend not in {"auto", "pipeline", "hybrid-engine"} or method not in {"auto", "txt", "ocr"}:
        raise ConfigurationError("MinerU backend must be auto/pipeline/hybrid-engine and method auto/txt/ocr.")
    if not isinstance(language, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", language):
        raise ConfigurationError("Select a valid MinerU OCR language code.")
    backend = _runtime_backend(python, backend, os.getenv("MINERU_DEVICE_MODE"),
                               os.getenv("CUDA_VISIBLE_DEVICES"), python.stat().st_mtime_ns)
    path = Path.home() / os.getenv("MINERU_TOOLS_CONFIG_JSON", "mineru.json")
    try:
        original = _json(path) if path.is_file() else {}
        if not isinstance(original, dict) or not isinstance(original.get("models-dir", {}), dict):
            raise ValueError
    except (ValueError, OSError):
        raise ConfigurationError("Invalid MinerU model configuration.") from None
    # An existing config may contain credentials or opt-in remote LLM enrichment.
    config = {key: original[key] for key in ("models-dir", "model-source", "latex-delimiter-config") if key in original}
    _discover_models(config)
    config["config_version"] = "1.3.2"
    options = {"mineru_version": _VERSION, "backend": backend, "method": method, "language": language,
               "formula": True, "table": True, "image_analysis": False,
               "effort": "high" if backend == "hybrid-engine" else None,
               "latex_delimiters": config.get("latex-delimiter-config"),
               "model_sha256": _model_identity(config, backend)}
    return config, options


def _conversion(path, temp, python, config, options, offline):
    from .errors import ConfigurationError

    work = temp / "worker"
    work.mkdir()
    cfg = work / "config.json"
    cfg.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    env = {key: val for key, val in os.environ.items() if not key.startswith("MINERU_")}
    env["MINERU_TOOLS_CONFIG_JSON"] = str(cfg)
    if options["backend"] == "pipeline":
        env["MINERU_DEVICE_MODE"] = "cpu"
    if offline:
        if options["model_sha256"] is None:
            raise ConfigurationError("Offline PDF check requires locally configured MinerU weights. " + _PREPARE)
        env.update(MINERU_MODEL_SOURCE="local", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    else:
        # MinerU checks its configured local root per requested weight.
        # Native caches can be partial, e.g. after using a different OCR language.
        source = os.getenv("MINERU_MODEL_SOURCE") or config.get("model-source")
        if source in {"huggingface", "modelscope", "local"}:
            env["MINERU_MODEL_SOURCE"] = source
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    # This versioned API avoids the CLI's temporary HTTP server, also during --check.
    cmd = [str(python), "-I", __file__, "parse", str(path), str(work),
           options["backend"], options["method"], options["language"], str(int(offline))]
    completed = subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if completed.returncode:
        detail = "Unable to convert PDF with the selected MinerU backend"
        failure = work / "failure.json"
        if failure.is_file():
            detail += " (" + _json(failure)["kind"] + ")"
        raise ConfigurationError(detail + ". " + _PREPARE)
    options["model_sha256"] = _model_identity(_json(cfg), options["backend"])
    summary = _json(work / "source.json")
    matches = list((work / "raw").rglob("source_middle.json"))
    if len(matches) != 1:
        raise ConfigurationError("MinerU did not produce exactly one native page structure.")
    raw = matches[0].parent
    bundle = temp / "bundle"
    bundle.mkdir()
    for filename, output in zip(("source.md", "source_content_list.json", "source_middle.json"), _REQUIRED):
        if not (raw / filename).is_file():
            raise ConfigurationError("MinerU output is missing its native Markdown or V1 structure files.")
        (raw / filename).rename(bundle / output)
    if (raw / "images").is_dir():
        (raw / "images").rename(bundle / "images")
    return bundle, summary


def _document(folder, name, digest, page_count, options):
    from .errors import ConfigurationError
    from .pdf_evidence import document_from_mineru

    text = (folder / "source.md").read_bytes().decode("utf-8")
    middle = _json(folder / "middle.json")
    content = _json(folder / "content_list.json")
    if not isinstance(middle, dict) or middle.get("_version_name") != _VERSION:
        raise ConfigurationError("Invalid MinerU middle JSON version.")
    if middle.get("_backend") != ("pipeline" if options["backend"] == "pipeline" else "hybrid"):
        raise ConfigurationError("MinerU output backend does not match the requested backend.")
    pages = middle.get("pdf_info")
    if (type(page_count) is not int or page_count <= 0 or not isinstance(pages, list)
            or len(pages) != page_count or any(not isinstance(page, dict) or type(page.get("page_idx")) is not int
                                               or page["page_idx"] != i for i, page in enumerate(pages))):
        raise ConfigurationError("MinerU page sequence does not match the PDF page count.")
    if not text.strip() or not isinstance(content, list) or not content:
        raise ConfigurationError("MinerU returned empty text or content.")
    if any(not isinstance(item, dict) or type(item.get("page_idx")) is not int
           or not 0 <= item["page_idx"] < page_count for item in content):
        raise ConfigurationError("Invalid page index in MinerU content list.")
    return document_from_mineru(text, source_name=name, pdf_sha256=digest, content=content, middle=middle)


def _hashes(bundle):
    files = [bundle / name for name in _REQUIRED]
    files.extend(path for path in sorted((bundle / "images").rglob("*")) if path.is_file())
    if any(not path.resolve().is_relative_to(bundle.resolve()) for path in files):
        raise ValueError("MinerU artifacts must reside inside their bundle.")
    return {path.relative_to(bundle).as_posix(): _sha256(path) for path in files}


def _receipt(old, digest, options):
    try:
        receipt = _json(old / "manifest.json")
        count = receipt["page_count"]
        if (type(count) is int and count > 0 and receipt["format"] == 1
                and receipt["pdf_sha256"] == digest and receipt["options"] == options
                and receipt["hashes"] == _hashes(old)):
            return receipt
    except (FileNotFoundError, KeyError, ValueError, TypeError):
        pass
    return None


def prepare_pdf(path: Path, destination: Path, *, executable=None, backend="auto", language="ch",
                method="auto", offline=False, reuse_from: Path | None = None) -> Document:
    """Atomically publish a complete local representation to a fresh directory."""
    from .errors import ConfigurationError

    path, destination = Path(path).resolve(strict=True), Path(destination).absolute()
    python = _runtime_python(executable)
    config, options = _settings(python, backend, language, method)
    digest = _sha256(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=destination.parent) as temporary:
        temp = Path(temporary)
        bundle = temp / "bundle"
        previous = None
        if reuse_from is not None and options["model_sha256"] is not None:
            previous = _receipt(Path(reuse_from), digest, options)
        if previous is not None:
            bundle.mkdir()
            for relative in previous["hashes"]:
                target = bundle / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(reuse_from) / relative, target)
            if _hashes(bundle) != previous["hashes"]:
                raise ConfigurationError("MinerU cached artifacts changed during copy.")
            summary = {"pdf_sha256": digest, "page_count": previous["page_count"]}
        else:
            bundle, summary = _conversion(path, temp, python, config, options, offline)
        if digest != summary["pdf_sha256"] or _sha256(path) != digest:
            raise ConfigurationError("Source PDF changed during preparation.")
        document = _document(bundle, path.name, digest, summary["page_count"], options)
        receipt = {"format": 1, **summary, "source_name": path.name, "options": options,
                   "reused": previous is not None, "hashes": _hashes(bundle)}
        (bundle / "manifest.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        if destination.exists():
            if previous is not None and destination.resolve() == Path(reuse_from).resolve():
                return document
            if not destination.is_dir() or any(destination.iterdir()):
                raise ConfigurationError("MinerU artifact destination must be new or empty.")
            destination.rmdir()
        bundle.rename(destination)
        return document


def _worker():
    """Executed by the selected MinerU interpreter. No AttestExtract install needed there."""
    from importlib.metadata import version

    if version("mineru") != _VERSION:
        raise RuntimeError("Unsupported MinerU version")
    if sys.argv[1] == "probe":
        requested = sys.argv[2]
        if requested == "auto":
            import torch

            cuda = torch.cuda.is_available() and torch.cuda.get_device_properties(0).total_memory >= 8 * 1024**3
            requested = ("hybrid-engine" if cuda and os.getenv("MINERU_DEVICE_MODE") != "cpu" else "pipeline")
        print(requested)
        return
    _, _, filename, work_dir, backend, method, lang, offline = sys.argv
    if offline == "1":
        sys.addaudithook(_offline_connections)
    work = Path(work_dir)
    try:
        from io import BytesIO

        from mineru.cli.common import do_parse
        from pypdf import PdfReader

        data = Path(filename).read_bytes()
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDF")
        pages = len(reader.pages)
        do_parse(str(work / "raw"), ["source"], [data], [lang], backend=backend, parse_method=method,
                 formula_enable=True, table_enable=True, image_analysis=False, effort="high",
                 f_draw_layout_bbox=False, f_draw_span_bbox=False, f_dump_orig_pdf=False, f_dump_model_output=False)
        (work / "source.json").write_text(json.dumps({"pdf_sha256": hashlib.sha256(data).hexdigest(),
                                                     "page_count": pages}), encoding="utf-8")
    except Exception as exc:
        (work / "failure.json").write_text(json.dumps({"kind": type(exc).__name__}), encoding="utf-8")
        raise


def _offline_connections(event, args):
    """Allow local worker IPC, including the Windows asyncio proactor socket pair."""
    if event not in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "socket.gethostbyaddr", "socket.sendto", "socket.sendmsg"}:
        return
    import ipaddress
    import socket

    if event in {"socket.connect", "socket.sendto", "socket.sendmsg"}:
        if args[0].family == getattr(socket, "AF_UNIX", None):
            return
        address = args[1]
        host = address[0] if isinstance(address, tuple) else None
    else:
        host = args[0]
    if host in {None, "localhost", b"localhost"}:
        return
    try:
        if ipaddress.ip_address(host.decode("ascii") if isinstance(host, bytes) else host).is_loopback:
            return
    except (ValueError, UnicodeError):
        pass
    raise OSError("Offline MinerU check blocks external network access.")


if __name__ == "__main__":
    _worker()
