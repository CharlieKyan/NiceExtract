import json
from pathlib import Path
from urllib.parse import unquote

import pytest

from niceextract import cli, extract
from niceextract.backends import ReplayBackend
from niceextract.extract_project import run_project
from test_cli_output_dir import setup_cli
from test_extract_project import single, write_project
from test_result_index import Links


def links_from(index, credential):
    html = index.read_text("utf-8")
    assert credential not in unquote(html)
    parser = Links()
    parser.feed(html)
    return [(index.parent / name).resolve() for name in parser.targets]


@pytest.mark.parametrize("batch", [False, True])
def test_cli_generated_names_exclude_explicit_credential(tmp_path, monkeypatch, batch):
    token = "local-credential-canary"
    monkeypatch.setenv("NAMED_TEST_SECRET", token)
    args, registry, _ = setup_cli(tmp_path)
    papers = tmp_path / "inputs"
    papers.mkdir()
    paper = papers / f"Paper {token}.md"
    (tmp_path / "paper.md").rename(paper)
    args[args.index("--input") + 1] = str(papers if batch else paper)
    assert cli.main([*args, "--api-key-env", "NAMED_TEST_SECRET", "--table-name", f"Values {token}",
                     "--passes", "2", "--pass-calls", "0"], registry=registry) == 0
    root = tmp_path / "outputs"
    assert all(token not in p.name for p in root.rglob("*"))
    final, = root.rglob("passes/final/dataset/main.csv")
    if batch:
        index, = root.rglob("index.html")
        assert links_from(index, token) == [final.resolve()]


def test_sdk_secret_in_output_ancestor_keeps_working_relative_link(tmp_path):
    token = "synthetic-sdk-key"
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / f"Test {token}.md").write_text("Temperature was measured.", encoding="utf-8")
    backend = ReplayBackend([{"records": []}])
    backend._api_key = token
    root = tmp_path / token / "results"
    job, = extract(input_path=papers, task={"columns": ["temperature"]}, backend=backend,
                   backend_identity="offline-credential-test", output_dir=root, progress="quiet")
    assert job.status == "complete"
    assert all(token not in p.name for p in root.rglob("*"))
    final, = root.rglob("dataset/main.csv")
    assert links_from(root / "index.html", token) == [final.resolve()]


def test_project_explicit_id_preserved_without_leaking_into_index(tmp_path, monkeypatch):
    token = "project-secret-canary"
    monkeypatch.setenv("NICEEXTRACT_API_KEY", token)
    path = write_project(tmp_path)
    config = json.loads(path.read_bytes())
    config["table_name"] = f"Readings {token}"
    config["output_root"] = f"{token}/out"
    del config["documents"][0]["id"]
    (tmp_path / config["documents"][0]["input"]).write_text(f"# Study {token}", encoding="utf-8")
    config["documents"][1]["id"] = f"chosen-{token}"
    path.write_text(json.dumps(config), encoding="utf-8")
    destinations = []
    def local_run(argv):
        if "--check" in argv:
            return single(argv)
        output = Path(argv[argv.index("--output-dir") + 1]) / "passes/final/dataset/main.csv"
        output.parent.mkdir(parents=True)
        output.write_text("reading\n7\n", encoding="utf-8")
        destinations.append(output)
        return 0
    assert run_project(path, passes=2, check=False, run_command=local_run) == 0
    index, = (tmp_path / token / "out").glob("*/index.html")
    assert token not in index.parent.name
    auto, explicit = destinations
    assert token not in auto.relative_to(index.parent).as_posix()
    assert f"chosen-{token}" in explicit.relative_to(index.parent).parts and explicit.exists()
    assert links_from(index, token) == [auto.resolve()]
