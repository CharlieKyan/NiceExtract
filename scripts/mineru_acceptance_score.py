"""Compare generated fixture bundles to their hand-specified expected.json.

Use: python scripts/mineru_acceptance_score.py FIXTURES BENCHMARK_OUTPUT
The comparison of formula tokens and OCR numbers allows whitespace differences;
the source Markdown is never rewritten for evidence purposes. Returns nonzero
if any parser quality check misses, including Chinese column reading order.
"""

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path

from attestextract.pdf_evidence import document_from_mineru


class TableRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.cell = None
        self.merged_labels = []
        self.span = 1

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        elif tag in {"td", "th"}:
            self.cell = []
            self.span = int(dict(attrs).get("colspan", 1))

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None:
            label = "".join(self.cell).strip()
            self.rows[-1].append(label)
            if self.span > 1:
                self.merged_labels.append((label, self.span))
            self.cell = None


def score(fixtures, output):
    expected = json.loads((fixtures / "expected.json").read_bytes())
    bundles = {}
    for path in sorted(output.glob("**/source.md")):
        folder = path.parent
        receipt = json.loads((folder / "manifest.json").read_bytes())
        doc = document_from_mineru(path.read_bytes().decode("utf-8"), source_name=receipt["source_name"],
                                   pdf_sha256=receipt["pdf_sha256"], content=json.loads((folder / "content_list.json").read_bytes()),
                                   middle=json.loads((folder / "middle.json").read_bytes()))
        bundles[doc.source_name[0]] = doc
    paper, scan = bundles["A"], bundles["B"]
    grade = {"physical_page_counts": all(doc.structure.pdf_source.page_count == expected[key]["pages"]
                                         for key, doc in bundles.items())}
    table = TableRows()
    table.feed(paper.text)
    header = any(row[-2:] == ["Day 1", "Day 2"] for row in table.rows)
    grade["header_group_and_units"] = header and ("Uptake (mg/g)", 2) in table.merged_labels and any(
        row[:2] == ["Sample", "Setting (K)"] for row in table.rows)
    for sample, setting, day1, day2, page in expected["A"]["rows"]:
        grade[f"row_{sample}"] = [sample, str(setting), str(day1), str(day2)] in table.rows
        start = paper.text.find(sample)
        located = paper.structure.pdf_source.page_for(start, start + len(sample))
        grade[f"no_incorrect_page_{sample}"] = located in (page, None)
    text = "".join(paper.text.split()).replace(r"\scriptscriptstyle", "").replace("~", "")
    grade["signed_exponents_and_subscripts"] = r"q_{i}=-3.2\times10^{-4}" in text
    positions = [paper.text.find(part) for part in expected["A"]["reading_order"]]
    grade["chinese_column_order"] = min(positions) >= 0 and positions == sorted(positions)
    for key, literal in (("temperature", "样品Quartz的温度为312K"), ("mass", "样品Quartz的质量为14.75mg")):
        matched = next((line for line in scan.text.splitlines() if literal in "".join(line.split())), "")
        start = scan.text.index(matched) if matched else -1
        grade[f"scan_{key}_and_page"] = bool(matched) and scan.structure.pdf_source.page_for(
            start, start + len(matched)) == expected["B"]["pdf_page"]
    return grade


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    results = score(args.fixtures, args.output)
    print(json.dumps(results, indent=2))
    raise SystemExit(0 if all(results.values()) else 1)
