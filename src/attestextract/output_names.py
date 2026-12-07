"""Portable names and main-table links for generated extraction directories."""

from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
import re
import unicodedata
from uuid import uuid4


def task_file_label(path):
    stem = Path(path).stem
    return stem[:-5] if stem.casefold().endswith(".task") and len(stem) > 5 else stem


def article_title(path):
    """Use an opening Markdown title when identifiable, otherwise preserve the filename."""
    path = Path(path)
    if path.suffix.lower() == ".md":
        try:
            with path.open("rb") as source:
                prefix = source.read(8193)
            # Ignore an incomplete last line, including any split multibyte character.
            if len(prefix) == 8193:
                prefix = prefix[:8192].rpartition(b"\n")[0]
            lines = prefix.decode("utf-8-sig").splitlines()[:16]
        except (OSError, UnicodeError):
            return path.stem
        if lines and lines[0].strip() == "---":
            end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() in {"---", "..."}), len(lines))
            lines = lines[end + 1:]
        lines = re.sub(r"<!--.*?(?:-->|\Z)", "", "\n".join(lines), flags=re.S).splitlines()
        for line in lines:
            if line.lstrip().startswith(("```", "~~~", "##")):
                break
            match = re.fullmatch(r" {0,3}#[ \t]+(\S.*)", line)
            if not match:
                continue
            title = re.sub(r"\s+#+\s*$", "", match[1]).strip()
            if not title.strip("# "):
                break
            section = re.sub(r"^(?:\d+(?:\.\d+)*[.)]?\s+)", "", title.casefold()).rstrip(" .:：")
            if not re.fullmatch(r"abstract|summary|introduction|background|methods?|methodology|"
                                r"materials?(?: and methods?)?|results?(?: and discussion)?|discussion|"
                                r"conclusions?|references|contents|table of contents|"
                                r"摘要|概要|引言|前言|背景|材料与方法|方法|结果(?:与讨论)?|讨论|结论|参考文献|目录", section):
                return title
            break
    return path.stem


def _width(name):
    return len(name.encode("utf-16-le", "surrogatepass")) // 2


def _component(label, limit):
    name = unicodedata.normalize("NFC", label)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", name).strip().strip(". ")
    if not name:
        name = "untitled"
    if re.match(r"^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])(?:\s*\.|$)", name, re.I):
        name = "_" + name
    if _width(name) > limit:
        suffix = sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:8]
        if limit <= 10:
            return suffix
        head = name[:limit-10]
        while _width(head) > limit-10:
            head = head[:-1]
        name = head.rstrip(". ") + "--" + suffix
    return name


def distinct_names(labels, *, reserved=(), limit=60):
    used = {s.casefold() for s in reserved}
    result = []
    for label in labels:
        stem = _component(label, limit)
        candidate = stem
        number = 1
        while candidate.casefold() in used:
            number += 1
            candidate = f"{stem} ({number})"
        result.append(candidate)
        used.add(candidate.casefold())
    return result


def batch_name(table_labels, *, article=None, parent=None):
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    label = _component(" + ".join(table_labels), 36)
    suffix = "__" + uuid4().hex[:8]
    fixed = f"{stamp}__{label}{suffix}"
    # A UTF-16 code unit needs at most three UTF-8 bytes.
    article_limit = min(48, (255 - len(fixed.encode("utf-8")) - 2) // 3)
    if os.name == "nt" and article and parent is not None:
        article_limit = max(8, min(article_limit, 259 - _width(str(Path(parent).resolve())) - _width(fixed) - 87))
    article_part = "__" + _component(article, article_limit) if article else ""
    return f"{stamp}__{label}{article_part}{suffix}"


def article_names(paths, *, titles=None, parent=None, child_names=(), reserved=()):
    limit = 60
    if os.name == "nt" and parent is not None:
        # Leave space for nested diagnostics on Windows without long-path support.
        longest_child = max((_width(n) for n in child_names), default=0)
        limit = max(8, min(limit, 259 - _width(str(Path(parent).resolve())) - longest_child - 84))
    return distinct_names((titles[p] if titles is not None else article_title(p) for p in paths), limit=limit,
                          reserved=("batch-inputs.json", "batch-inputs.tmp", "index.html", "index.html.tmp", *reserved))


def table_names(labels):
    return distinct_names(labels, reserved=("source",), limit=36)


def main_table(output_dir, *, passes=False):
    """Give the actual export for this stage, including a partial export when applicable."""
    if output_dir:
        directory = Path(output_dir) / ("passes/final/dataset" if passes else "dataset")
        for filename, status in (("main.csv", "complete"), ("main.partial.csv", "partial")):
            file = directory / filename
            if file.is_file():
                return {"main_table": str(file), "main_table_status": status}
    return {"main_table": None, "main_table_status": "unavailable"}
