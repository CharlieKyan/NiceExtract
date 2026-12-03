"""Generate two synthetic papers for the real MinerU installation check.

Run with ReportLab and Pillow installed. Pass a CJK TrueType font with --font.
The expected observations are independent of the parser and are written outside
the input folder, so an acceptance run can consume the whole papers directory.
"""

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas


def table(pdf, top, rows):
    left, width, height = 44, 122, 30
    bottom = top - (len(rows) + 2) * height
    for idx in range(len(rows) + 3):
        y = top - idx * height
        pdf.line(left, y, left + 4 * width, y)
    for idx in range(5):
        start = top - height if idx == 3 else top
        pdf.line(left + idx * width, start, left + idx * width, bottom)
    pdf.setFont("Helvetica-Bold", 12)
    for col, label in ((0, "Sample"), (1, "Setting (K)"), (2, "Uptake (mg/g)")):
        span = 2 if col == 2 else 1
        pdf.drawCentredString(left + (col + span / 2) * width, top - 19, label)
    for col, label in ((2, "Day 1"), (3, "Day 2")):
        pdf.drawCentredString(left + (col + 0.5) * width, top - 49, label)
    pdf.setFont("Helvetica", 12)
    for r, row in enumerate(rows):
        for c, label in enumerate(row):
            pdf.drawCentredString(left + (c + 0.5) * width, top - 79 - r * height, label)


def write_table_paper(path):
    pdf = Canvas(str(path), pagesize=(594, 760), invariant=1)
    pdf.setTitle("Synthetic acceptance study A")
    pdf.setFont("SyntheticCJK", 19)
    pdf.drawString(44, 702, "合成论文：样品温度与吸附量")
    pdf.setFont("SyntheticCJK", 11)
    left = ["实验方法", "首先配置样品并记录温度。", "随后按日测量吸附量。"]
    right = ["结果说明", "另取空白对照作平行测量。", "以下数值仅用于软件测试。"]
    for n, (first, second) in enumerate(zip(left, right)):
        pdf.drawString(44, 653 - 23 * n, first)
        pdf.drawString(316, 653 - 23 * n, second)
    pdf.setFont("Helvetica", 13)
    pdf.drawString(44, 494, "The calibration series uses the following equation:")
    pdf.setFont("Times-Italic", 19)
    pdf.drawString(165, 448, "q")
    pdf.setFont("Times-Italic", 11)
    pdf.drawString(176, 442, "i")
    pdf.setFont("Times-Italic", 19)
    pdf.drawString(184, 448, "= -3.2")
    pdf.setFont("Helvetica", 17)
    pdf.drawString(243, 448, "×")
    pdf.setFont("Times-Roman", 19)
    pdf.drawString(261, 448, "10")
    pdf.setFont("Times-Roman", 12)
    pdf.drawString(282, 457, "-4")
    pdf.setFont("Helvetica", 12)
    pdf.drawString(44, 278, "Table 1. Synthetic uptake measurements.")
    table(pdf, 250, [("Amber", "298", "12.5", "9.75"), ("Birch", "308", "7.25", "10.5")])
    pdf.showPage()
    pdf.setFont("Helvetica", 12)
    pdf.drawString(44, 694, "Table 1 (continued).")
    table(pdf, 669, [("Cedar", "318", "4.25", "12.5")])
    pdf.save()


def write_scan(path, cjk_font):
    image = Image.new("L", (600, 355), 239)
    draw = ImageDraw.Draw(image)
    heading = ImageFont.truetype(str(cjk_font), 23)
    body = ImageFont.truetype(str(cjk_font), 17)
    draw.text((28, 32), "扫描测量记录", font=heading, fill=52)
    draw.text((28, 103), "样品 Quartz 的温度为 312 K。", font=body, fill=88)
    draw.text((28, 147), "样品 Quartz 的质量为 14.75 mg。", font=body, fill=90)
    draw.text((28, 214), "合成扫描件，仅用于验证解析程序。", font=body, fill=94)
    image = image.filter(ImageFilter.GaussianBlur(0.65))
    pdf = Canvas(str(path), pagesize=(600, 355), invariant=1)
    pdf.drawImage(ImageReader(image), 0, 0, width=600, height=355)
    pdf.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", required=True, type=Path)
    args = parser.parse_args()
    papers = args.output / "papers"
    papers.mkdir(parents=True, exist_ok=False)
    pdfmetrics.registerFont(TTFont("SyntheticCJK", str(args.font)))
    write_table_paper(papers / "A-合成多级表头和跨页测量记录.pdf")
    write_scan(papers / "B-低清晰度扫描记录.pdf", args.font)
    expected = {
        "A": {
            "pages": 2, "row_columns": ["sample", "setting_K", "day1_mg_per_g", "day2_mg_per_g", "pdf_page"],
            "rows": [["Amber", 298, 12.5, 9.75, 1], ["Birch", 308, 7.25, 10.5, 1], ["Cedar", 318, 4.25, 12.5, 2]],
            "equation": "q_i = -3.2 × 10^-4", "reading_order": ["实验方法", "随后按日测量吸附量", "结果说明"],
        },
        "B": {"pages": 1, "sample": "Quartz", "temperature_K": 312, "mass_mg": 14.75, "pdf_page": 1},
    }
    (args.output / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
