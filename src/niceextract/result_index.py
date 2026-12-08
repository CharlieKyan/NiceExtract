"""Write a portable, offline table of contents for the results in one batch."""

from html import escape
from pathlib import Path
from urllib.parse import quote

from .output_names import task_file_label


def write_result_index(root, jobs, *, table_label=None, trace=None):
    if not any("main_table" in job for job in jobs):
        return  # Initial manifest or a check-only run.
    root = Path(root).resolve()
    mask = trace._mask_text if trace else str
    rows = []
    for job in jobs:
        title = escape(mask(job.get("article_title") or Path(job["input"]).stem))
        label = table_label or job.get("table_label")
        if label is None and job.get("task"):
            label = task_file_label(job["task"])
        status = job.get("main_table_status")
        cell = "未运行" if status is None else "无主表"
        if job.get("main_table"):
            file = Path(job["main_table"]).resolve()
            if file.is_relative_to(root) and file.is_file():
                relative = file.relative_to(root).as_posix()
                if mask(relative) == relative:
                    href = quote(relative, safe="/")
                    cell = f'<a href="{href}">{"部分主表" if status == "partial" else "打开主表"}</a>'
                else:
                    cell = "部分主表（路径已隐藏）" if status == "partial" else "主表（路径已隐藏）"
        state = job.get("status")
        if state is None and "exit_code" in job:
            state = {0: "完成", 1: "配置或执行失败", 2: "有失败", 3: "待核验",
                     4: "抽取不完整", 130: "已中断"}.get(job["exit_code"], str(job["exit_code"]))
        rows.append(f"<tr><td>{title}</td><td>{escape(mask(label or ''))}</td><td>{cell}</td>"
                    f"<td>{escape(mask(state or ''))}</td></tr>")
    name = escape(mask(root.name))
    content = (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{name}</title>'
               '<style>body{font:16px/1.5 system-ui,sans-serif;max-width:75rem;margin:2em auto;'
               'padding:0 1em}th,td{text-align:left;padding:.5em;border-bottom:1px solid #ccc}'
               'table{border-collapse:collapse;width:100%}</style></head>'
               f'<body><h1>{name}</h1><table><thead><tr>'
               '<th>文章</th><th>表名</th><th>结果</th><th>运行状态</th></tr></thead><tbody>'
               + "\n".join(rows) + '</tbody></table></body></html>\n')
    pending = root / "index.html.tmp"
    pending.write_text(content, encoding="utf-8")
    pending.replace(root / "index.html")
