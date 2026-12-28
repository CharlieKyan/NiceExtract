"""Build a reproducible Markdown-to-draft source ZIP from this checkout.

Only bridge.py is a root. Follow relative imports inside functions too, so
adding a runtime dependency cannot silently leave it out of the distribution.
"""
import ast
import hashlib
from pathlib import Path
import sys
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src/niceextract"
HANDOFF = ROOT / "handoff"
PACKAGE = "src/niceextract_bridge"
FILES = ("demo.py", "contract.d.ts", "README.md", "pyproject.toml",
         "example/expected.json", "example/input.md", "example/replay.json", "example/task.json")

# Drop complete, independent entry points. The diagnostics hook still has
# callers in shared code. Reconciled grounding is needed by opt-in refinements.
OMIT = {
    "first_read": {"first_read", "_assignments", "_focus", "_prose_only", "_prompt_budget"},
    "row_task": {"describe_rows"},
    "parallel_runtime": {"parallel_inputs"},
}
UNSUPPORTED = {"diagnostics": "_analysis_status"}


def runtime_source(module):
    """Keep the original lines of every supported function, including comments."""
    source = (SOURCE / f"{module}.py").read_text(encoding="utf-8")
    omitted = OMIT.get(module, set())
    hook = UNSUPPORTED.get(module)
    targets = omitted | ({hook} if hook else set())
    if not targets:
        return source
    functions = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
    lines = source.splitlines(keepends=True)
    for name in targets:
        node = functions[name]  # Fail the build if the explicit boundary has moved.
        if node.decorator_list:
            raise ValueError(f"Check decorated boundary at {module}.{name}")
        for line in range(node.lineno - 1, node.end_lineno):
            lines[line] = ""
        if name == hook:
            lines[node.lineno - 1] = (
                f"def {name}(*args, **kwargs):\n"
                "    from .errors import ConfigurationError\n"
                '    raise ConfigurationError("This research option requires the full NiceExtract package.")\n'
            )
    return "".join(lines)


def sources(version):
    yield "__init__", f'"""Private runtime for the table API."""\n__version__ = "{version}"\n'
    pending = {"bridge"}
    emitted = set()
    while pending:
        module = pending.pop()
        emitted.add(module)
        source = runtime_source(module)
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.ImportFrom) or not node.level:
                continue
            if node.level != 1:
                raise ValueError(f"Unexpected parent import in {module}")
            if node.module:
                if node.module not in emitted:
                    pending.add(node.module)
            elif [item.name for item in node.names] != ["__version__"]:
                raise ValueError(f"Unexpected package import in {module}")
        yield module, source


def build(destination):
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if f'__version__ = "{version}"' not in (SOURCE / "__init__.py").read_text(encoding="utf-8"):
        raise ValueError("Runtime and distribution versions disagree")
    files = {name: (ROOT / name).read_bytes() for name in ("LICENSE", "NOTICE")}
    for name in FILES:
        path = HANDOFF / (name + ".in" if name == "pyproject.toml" else name)
        files[name] = path.read_bytes().replace(b"@VERSION@", version.encode())
    exports = "ExtractionError, ReplayBackend, extract_table, openai_backend"
    files[f"{PACKAGE}/api.py"] = f"from ._core.bridge import {exports}\n".encode()
    files[f"{PACKAGE}/__init__.py"] = (
        f"from .api import {exports}\n\n"
        '__all__ = ["extract_table", "openai_backend", "ReplayBackend", "ExtractionError"]\n'
    ).encode()
    for module, source in sources(version):
        files[f"{PACKAGE}/_core/{module}.py"] = source.encode()
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())
    ).encode()
    with ZipFile(destination, "x") as archive:
        for path, data in sorted(files.items()):
            entry = ZipInfo(f"NiceExtract-{version}/{path}")
            entry.create_system = 3  # Unix permissions on every build host.
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    print(f"{destination}  {hashlib.sha256(destination.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python scripts/build_bridge.py NEW_ARCHIVE.zip")
    build(Path(sys.argv[1]))
