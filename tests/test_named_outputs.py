import json
from pathlib import Path
import re

from attestextract import cli
from attestextract.extract_project import run_project
from attestextract.output_names import article_names, article_title, batch_name, main_table, table_names
from test_cli_output_dir import setup_cli
from test_extract_project import single, write_project


def test_folder_uses_table_label_article_filename_and_existing_final_csv(tmp_path):
    args, registry, _ = setup_cli(tmp_path)
    papers = tmp_path / "inputs"
    papers.mkdir()
    paper = papers / "clipped.md"
    (tmp_path / "paper.md").rename(paper)
    paper.write_text("# Research paper\n\n" + paper.read_text(), encoding="utf-8")
    args[args.index("--input") + 1] = str(papers)
    for expected in ("readings", "读数表"):
        if expected == "readings":
            task = tmp_path / "readings.task.json"
            (tmp_path / "task.json").rename(task)
            args[args.index("--task") + 1] = str(task)
        else:
            args.extend(["--table-name", expected])
        assert cli.main([*args, "--passes", "2", "--pass-calls", "0"], registry=registry) == 0
        manifest, = (tmp_path / "outputs").glob(f"*__{expected}__*/batch-inputs.json")
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}__.+__[a-f0-9]{8}", manifest.parent.name)
        job, = json.loads(manifest.read_bytes())["jobs"]
        path = manifest.parent / "Research paper" / expected / "passes/final/dataset/main.csv"
        assert job["article_title"] == "Research paper"
        assert "Research paper" in (manifest.parent / "index.html").read_text(encoding="utf-8")
        assert job["main_table_status"] == "complete"
        assert Path(job["main_table"]) == path and path.is_file()


def test_identical_and_unsafe_titles_are_distinct_portable_components():
    names = article_names([Path(p) for p in ("a/A.md", "b/a.pdf", "NUL.txt", "a (2).md",
                                           "nested/批" + "次" * 140 + ".md")])
    assert names[:4] == ["A", "a (2)", "_NUL", "a (2) (2)"]
    assert len(names[4]) <= 60 and names[4].startswith("批次")
    assert table_names(["../data", "source"]) == ["_data", "source (2)"]
    assert article_names([Path("index.html.md")]) == ["index.html (2)"]
    for table, article in [("🧪" * 36, "🔬" * 20), ("t" * 32, "🔬" * 48)]:
        name = batch_name([table], article=article)
        assert len(name.encode("utf-8")) <= 255 and len(name.encode("utf-16-le")) // 2 <= 255


def test_markdown_uses_opening_title_and_disambiguates_equal_titles(tmp_path):
    first = tmp_path / "clipped.md"
    second = tmp_path / "copy.md"
    first.write_text("![](journal.png)\nCheck for updates\nCite this: 2\n\n# Full title & study ###\n",
                     encoding="utf-8-sig")
    second.write_text("---\n# YAML comment\n---\n<!-- comment -->\n# Full title & study", encoding="utf-8")
    assert article_names([first, second]) == ["Full title & study", "Full title & study (2)"]
    for source in ("# 1. Introduction\n# Next section", "# Abstract\n# Methods", "```md\n# Code\n```",
                   "## Subsection\n# Another section", "\n" * 18 + "# Late chapter title",
                   "x" * 8190 + "\n# Incomplete title", "Plain text without a title"):
        first.write_text(source, encoding="utf-8")
        assert article_title(first) == "clipped"
    for name in ("Text.txt", "Document.pdf"):
        path = tmp_path / name
        path.write_bytes(b"# This is not a Markdown source")
        assert article_title(path) == path.stem


def test_project_defaults_to_article_stem_and_keeps_explicit_id(tmp_path):
    path = write_project(tmp_path)
    project = json.loads(path.read_bytes())
    project["table_name"] = "读数表"
    del project["documents"][0]["id"]
    project["documents"][1]["id"] = "source 2"
    (tmp_path / "source 1.md").write_text("# Display this complete title", encoding="utf-8")
    path.write_text(json.dumps(project))
    def run(argv):
        assert argv[argv.index("--table-name") + 1] == "读数表"
        return single(argv)
    assert run_project(path, passes=2, check=False, run_command=run) == 0
    manifest, = (tmp_path / "out").glob("*__读数表__*/project-run.json")
    jobs = json.loads(manifest.read_bytes())["documents"]
    assert [r["id"] for r in jobs] == ["source 2 (2)", "source 2"]
    assert jobs[1]["article_title"] == "Display this complete title"
    assert all(r["main_table"] is None for r in jobs)


def test_missing_final_is_not_reported_as_complete_first_pass(tmp_path):
    original = tmp_path / "dataset"
    original.mkdir()
    (original / "main.csv").touch()
    assert main_table(tmp_path, passes=True)["main_table"] is None
    folder = tmp_path / "passes/final/dataset"
    folder.mkdir(parents=True)
    path = folder / "main.partial.csv"
    path.touch()
    assert main_table(tmp_path, passes=True) == {"main_table": str(path), "main_table_status": "partial"}


def test_long_article_writes_two_pass_snapshots(tmp_path):
    args, registry, _ = setup_cli(tmp_path)
    papers = tmp_path / "inputs"
    papers.mkdir()
    title = "Long research article with measurements " + "over repeated conditions " * 2
    (tmp_path / "paper.md").rename(papers / (title.strip() + ".md"))
    args[args.index("--input") + 1] = str(papers)
    assert cli.main([*args, "--passes", "2", "--pass-calls", "0", "--table-name", "performance"],
                    registry=registry) == 0
    manifest, = (tmp_path / "outputs").glob("*/batch-inputs.json")
    job, = json.loads(manifest.read_bytes())["jobs"]
    assert Path(job["input"]).stem == title.strip()
    assert job["main_table_status"] == "complete" and Path(job["main_table"]).is_file()
