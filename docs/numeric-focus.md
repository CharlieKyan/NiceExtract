# 按需补读数值

第一遍用 `direct` 照常读完整篇 Markdown，数值和文字都抽。需要第二遍检查数值时，可以让 `facts` 只重读有线索的段落和表格，保留第一遍的全部结果。默认不启用筛选。

例如，原文表格里甲、乙的得分都是 0，第一遍只找到了甲。乙所在单元格没有对应的值，程序会把它所在的阅读任务列入补读。若另一段只有编号和参考文献页码，第一遍也没找到相关内容，则可以跳过。

## 先看计划

假设上一次 `first-read` 运行的目录是 `runs/base/document-0001/original/direct`。目录里要有 `initial-plan.json` 和 `initial-audit.json`。预检不需要密钥，也不会请求模型。

```console
niceextract first-read --task task.json --input paper.md --strategy original --view facts --numeric-focus-from runs/base/document-0001/original/direct --output-dir runs/preview --check
```

查看 `runs/preview/document-0001/original/facts/check.json`。`unfocused_planned_calls` 是整篇补读的预计请求数，`planned_calls` 是筛选后的预计请求数。`numeric_focus` 下的 `selected`、`skipped`、`reasons` 列出选中和跳过的任务编号，以及各块入选的原因。同一块可以有多条理由，不能把各理由的次数相加当作调用量。超出上下文限制的任务依然不能发送。

实际执行时，去掉 `--check`，沿用首读的模型和连接参数，输出到另一个目录。一次只能指定一份原文、一种阅读策略以及 `--view facts`。保留首读使用的任务、表格读法和分段参数，计划不一致会在请求前报错。

已有首读返回值 `direct` 时，也可从 Python 查看计划。

```python
from niceextract import first_read

preview = first_read(text, task, view="facts", focus_from=direct, check=True)
print(preview["plan"]["numeric_focus"]["reason_counts"])
```

## 为什么选中

- 首读失败、格式出错、没能发送或超出上下文限制时，问题会保留在清单里。需要另行解决输入过长、权限等问题。
- 数值格没有被明确定位，或损坏的表格包含数字，会触发补读。正文中的未覆盖单位、明确上下界和正负误差也是线索。
- 有数字的正文出现任务字段原名，但第一遍没有定位到该字段的值，或有待核对、暂存的候选，也会入选。
- 空答、小数、数量级、普通范围和数字密集都可能出现在文献编号中。仅凭这些线索，需要同一块已有候选或其他更强的线索才会选中。这里的数字密集指 160 个字符内至少三个数字未被已定位的值覆盖。

## 怎么读结果

只根据原文、原始任务计划和第一遍的记录做决定。没有把首读答案放进下一轮提示词。跳过的任务标为 `skipped_by_focus`，不计作失败，也不计入已处理的正文范围。补读只生成独立候选，两遍的材料需分开保存、核对和去重。原文能定位到值，仍然可能填错对象、字段或单位。

筛选可能漏掉没有常见单位、字段名称不同或只报了孤立数字的段落。论文各段都含测量数据时，也可能全部入选。要判断省下的调用是否值得，固定模型、分段和表格处理，对照同一批文档的首读、整篇补读和按需补读，分别检查新找到的正确事实、漏掉的事实、误报和实际调用量。
