from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from attestextract.result_index import write_result_index


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "a":
            self.targets.append(unquote(dict(attrs)["href"]))


def test_offline_index_links_exact_partial_export_and_escapes_labels(tmp_path):
    table = tmp_path / "Study #3" / "dataset" / "main.partial.csv"
    table.parent.mkdir(parents=True)
    table.touch()
    jobs = [{"input": "clipped.md", "article_title": "Complete study <mark> & measurements", "main_table": str(table),
             "main_table_status": "partial", "exit_code": 4},
            {"input": "Another.md", "main_table": None, "main_table_status": "unavailable", "exit_code": 2}]
    write_result_index(tmp_path, jobs, table_label="Field & value")
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    parser = Links()
    parser.feed(html)
    assert "mark" not in parser.tags and "Field &amp; value" in html
    assert "Complete study &lt;mark&gt; &amp; measurements" in html and "Another" in html
    assert [tmp_path / Path(target) for target in parser.targets] == [table]
    assert "部分主表" in html and "抽取不完整" in html and "无主表" in html


def test_preview_has_no_index_and_outside_path_is_not_linked(tmp_path):
    root = tmp_path / "batch"
    root.mkdir()
    write_result_index(root, [{"input": "paper.md", "plan": {}}])
    assert not (root / "index.html").exists()
    outside = tmp_path / "main.csv"
    outside.touch()
    write_result_index(root, [{"input": "paper.md", "main_table": str(outside), "main_table_status": "complete",
                               "task": "old.task.json", "table_label": "Series A/B.v1"}])
    html = (root / "index.html").read_text(encoding="utf-8")
    assert "href=" not in html and "Series A/B.v1" in html
