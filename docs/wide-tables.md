# 宽表按数据行分批回答

一张宽表可能整张都放得进模型，回答却写到一半就被截断。用 `first-read --table-data-rows 2` 可以让模型每次看完整张表，只回答分给它的两行。列名、单位、脚注和其他行仍可用于理解上下文。每批会再次发送整表，输入用量和调用次数都可能增加。

## 先在本地检查

~~~powershell
niceextract first-read --input sample.md --task task.json --strategy original --table-policy separate --table-data-rows 2 --check --output-dir outputs/plan
~~~

打开 `outputs/plan/document-0001/original/direct/check.json`，核对 `planned_calls` 和各项 `jobs[].table_scope`。例如一张表有两行表头、五行数据，行号从 0 开始，前三批的 `data_rows` 分别是 `[2, 3]`、`[4, 5]`、`[6]`。跨行合并的格子保持完整。单组有三行时，即使限制设为两行也会一起回答。

Python 使用 `first_read(text, task, table_policy="separate", table_data_rows=2, check=True)`。参数必须是正整数。`original` 默认独立读表，`chapter` 和 `chapter-batch` 需要指定 `separate`。随正文一起读表的 `inline` 不支持该选项。省略参数时沿用原来的读法，普通 `extract` 不受影响。比较多个角度或用 `--numeric-focus-from` 选出补读范围时，请保持表格读法和行数限制一致。

## 区分表头、数据和需要留证的情况

模型同时收到一份按列整理的检查清单，里面只有原单元格编号和原文。合并的列标题可以对应多个下级列。表中另起表头或当前数据格横跨多个属性列时，清单留空，仍提供完整原表。清单不能决定数值应该归属哪个对象或字段。

- `header_rows` 是原表结构标记的表头。整表仅有这类行时保留 `header_only` 记录，不调用模型，不计入已处理的文字。数据行上的行名仍能作为对象或字段证据。
- 一些 HTML 表格只使用 `td`。如果开头有跨行、跨列的多层标题，下面有数值数据，且标题带未出现明显的数字读数，系统会将标题带单列为 `possible_header_rows`。这只是提示。模型第一批仍可报告该处的真实观察，系统会单独保存。仅凭第一行是文字无法推断它是表头。检查数字时会临时略过展示标签和常见公式包装，发现读数就继续分配该组，原文和引用保持不变。
- 一条记录如果只用表头作为观测位置，或取值只来自表头，会留在 `initial-audit.json` 的 `jobs[].deferred` 里，原因是 `header_value`。记录中保留原始序号、引用和候选内容。用表头解释单位或条件、用数据格提供实际读数的正常记录仍可进入候选。跨到其他批次取值或格式错误的记录另存于 `result.json` 的 `table_results[].rejections`。原始回答在 `responses/` 中可查。
- 表格原文和字符坐标不变。`body` 标出原文分给哪批，包括表头和标签。`table_scope.data_rows` 才是本批负责回答的行。审计里的 `needs_check` 也可能是行名或与任务无关的格子，每个格子不一定都要人工判读。

查看 `deferred` 时，按 `evidence_scope` 区分三种情况。

| 标记 | 证据位置 |
| --- | --- |
| `explicit_header` | 只指向结构标明的表头。 |
| `possible_header` | 只指向系统推测的表头。该处可能有真实读数，原表结构保持不变。 |
| `mixed_refs` | 观测位置或取值既引用表头又指向别处，但无法在本批数据格的引文里定位一个与观测位置相符的取值。 |

例如，同一记录引用了表头“读数”和数据格“0”。如果模型报的是“读数”，这条记录单独保存。如果它报的是“0”，而且引用位置确实包含该读数，记录可以进入候选。

## 一条表注被六个对象共用，怎么只问一次

`review_table_doubts` 只处理两类已保留的疑点。一类是上面的 `header_value`，另一类是跨出当前批次取值的 `anchor_outside_window`，例如把一条共享表注当成每行的读数。表格、任务字段、候选取值和所引原文位置都相同时，合成一个问题。六个对象分别保留在 `members` 中，每项都有对象、条件、批次、回答序号和原记录路径。

将同一次首读返回的完整字典作为 `report`，并沿用相同的 Markdown 原文和任务。下面的预检会重新核对任务、原文、审计、表格和引文，不会调用模型。

~~~python
from niceextract.table_followup import review_table_doubts

preview = review_table_doubts(text, task, report, check=True)
print(preview["plan"]["records"], preview["plan"]["planned_calls"])
~~~

确认数据范围和费用后，传入只尝试一次的模型后端执行 `review_table_doubts(text, task, report, backend=backend)`。每组只问一次，模型看到原表、原文位置和逐字引文，以及任务中这个字段的名称和定义。候选取值、对象、条件、初次回答和日志留在本地。表格原文中本来就有的内容仍会发送。

查看 `groups[].role`。模型可以回答表头或单位（`header`）、共享背景（`context`）、直接观测（`observation`）或证据不足（`uncertain`）。引文无法定位、请求超限或回答无效时，组内原记录保留，另记 `error`。即使判断为直接观测，也要核对对象归属。这一步不会改写首读、把共享条件填进每一行或判定原候选正确。

## 如果仍有截断

按[首次阅读对照](first-read.md)的说明运行模型。结果目录中，先在 `initial-audit.json` 查找 `code` 为 `truncated_response` 的任务，再用相同的 `chunk_id` 查 `initial-plan.json` 中的行号。失败批次保留错误和原文范围，同表其他批次的候选继续保留。首读每批只请求一次，不自动拼接残缺回答。

若只想重试上次失败、未发送或输入超限的表格批次，保持相同原文、任务、策略、视角、表格选项和批次行数。可以在模型支持的范围内提高回答上限，用新的空目录先检查。示例中上次首读输出到 `outputs/run`。

~~~powershell
niceextract first-read --input sample.md --task task.json --strategy original --table-policy separate --table-data-rows 2 --retry-tables-from outputs/run/document-0001/original/direct --output-tokens 32768 --check --output-dir outputs/retry-check
~~~

实际运行去掉 `--check`，指定模型及新目录。Python 可传 `retry_tables_from=report`。只传一个文件，不能同时启用数值补读。成功批次和正文记为跳过，结果仅含本次补读，需与原运行对照。若部分记录解析失败，先在复核计划的 `prior_failures` 及原始回执中查原因。这些批次不会自动整批重发。单批未分片的表外取值也可用上面的独立入口复核。

若需要把每批行数从 2 降到 1，要另做一次完整首读。单行极宽或跨行组过大时仍可能超出回答上限。若错误为 `context_overflow`，每批仍需要整张表，减少行数通常无法解决输入过长。
