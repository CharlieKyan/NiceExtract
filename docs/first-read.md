# 首次阅读对照

要检查哪些信息从第一遍就没有读到，可以用 `first-read`。它只处理 Markdown 文字，包括正文、可读表格、图注和脚注。图片、曲线与 PDF 不在这个入口的范围。

dev13 会记录候选内容指纹、表格分区及适用标题。原分段直接阅读完成后，参见[只用已取得的证据做关联对照](evidence-linking.md)。新的对照不会自动写入业务主表。独立的联合抽取入口也加强了跨分区引用、成员名单及同句不同用途的检查。

## 第一次使用

宽表能放进输入却写不完回答时，参见[宽表按数据行分批回答](wide-tables.md)。`--table-data-rows` 保留整表供参考。`--retry-tables-from` 可单独重读上次失败的表格批次。它们均需独立读表。

下面的命令仅做本地任务确认和阅读计划检查。把示例文件名换成自己的 Markdown。每个任务使用自己的目录，每次运行另选一个空的结果目录。

~~~powershell
niceextract task-chat --fields 设备名称 温度 功率 --output-dir tasks/lamps
niceextract first-read --input sample.md --task tasks/lamps/v0001/task.json --strategy all --check --output-dir outputs/plan
~~~

在对话里核对要求，输入“确认”后再使用返回的任务路径。已有完整的 `columns` 或 `field_list` 加说明的任务，可以直接传给第二条命令。字段含义、分行或收录范围变化时重新确认。详见[任务对话](task-chat.md)。

预检不会加载模型密钥、读取图片或联系接口。`check.json` 显示计划生成次数，各子目录的同名文件还包含原文范围、输入指纹和未能容纳的任务。可传多个 Markdown 文件，或传目录读取其当前层的 Markdown。不会递归扫描其他子目录。

## 怎样运行一次公平的对照

固定同一份任务、同批文字、模型和输出上限。若原项目使用了字段类型预判，先把确认后的任务通过现有 `prepare-task` 准备好，三组都使用同一个输出文件。首读对照不会自行预判类型。自定义 `record_types` 任务继续使用 `extract`。以下是 `--table-policy native` 的默认行为。

| 参数 | 每次读取和返回的范围 |
| --- | --- |
| `--strategy original` | 现有正文分段和表格单独读取。只取初次请求，不自动恢复或补读。 |
| `--strategy chapter` | 每章连同表格一次发送、一次交回。过长或回答截断保留失败。 |
| `--strategy chapter-batch` | 每批看完整章。按预计回答量分配段落、表格行或字段。必要时附本批原文摘录，原章仍原样保存。 |
| `--strategy all` | 逐组独立运行上面三种方式。 |

要控制表格读法，把同一轮 `--strategy all` 分别配上 `--table-policy separate` 和 `--table-policy inline`，输出到两个新目录。Python 参数名为 `table_policy`。每轮三组，合计六组。示例只预检。

~~~powershell
niceextract first-read --input sample.md --task task.json --strategy all --table-policy separate --check --output-dir outputs/separate
niceextract first-read --input sample.md --task task.json --strategy all --table-policy inline --check --output-dir outputs/inline
~~~

- `separate` 让三种读法使用同一套独立读表逻辑。整章仍能看到表格作背景，表内的值只归单独的读表任务。无法确定归属时保留待查记录。表格无需消耗正文分批的预估回答额度。损坏表格沿用原有隔离机制。
- `inline` 把表格随原文交给模型。可能同时改变实际边界、提示和调用量。比较结果代表这套读法的整体表现，不能把差异全部归到段落长度。
- 命令行每组独立请求模型。若实验要求完全相同的读表回答，需要逐一核对请求内容后离线重放表格答复，单独记录重放量。标准命令不会自动复用。

查看[按需补读数值](numeric-focus.md)和[文字描述独立核验](description-review.md)了解后续实验。两者都不会覆盖第一次结果。

标题编号可帮助恢复被压平的层级。推断出的边界单独标记，原文始终保留。无清晰标题时保留全文范围。估算输入时为回答留出空间。输出压力按单次上限的 70% 提前规划，无法保证实际回答不会截断。跨行合并格尽量保持完整。拆成字段组时，Python 的 `field_groups=[["读数", "读数单位"]]` 可以指定不应分开的列。估计无法容纳时优先记录风险。

默认 `--view direct` 直接抽取。`facts` 逐句检查数值、范围和限定，`objects` 从对象和条件入手，`descriptions` 专找趋势、例外和比较原话。`--view all` 独立运行四种读法，每种都看原文和原始任务，不引用其他读法的答案。建议先比较三种分段，再固定分段比较四种读法，分开计算增益。

**下一条命令会把原文和任务交给指定服务，可能计费。** 确认模型支持所选输入和输出上限。建议先在同样的参数下运行 `--check`。将模型名和环境文件换成自己的设置。也可以用 `--base-url` 和 `--api-key-env` 指定接口和密钥变量名。

~~~powershell
niceextract first-read --input sample.md --task tasks/lamps/v0001/task.json --strategy all --view direct --context-tokens 128000 --output-tokens 16384 --model-id "provider:model" --env-file .env --max-calls 100 --output-dir outputs/comparison
~~~

`--max-calls` 可选，限制整批首次生成次数。若计划超过上限，整批不会发送。连接探测单独发生。每个分配只发起一次生成，不自动更换模型或补救。输入超长、异常返回、网络错误和空答案要分别处理。若身份认证或账户余额失败，停止后续发送。相同目录不可覆盖，重跑会产生新请求。完整断点恢复和交付仍走原流程。

## 从结果追查漏项

| 文件 | 建议先看什么 |
| --- | --- |
| `summary.json` | 各篇、各组的请求数、失败数、耗时与词元用量。接口未提供费用时金额留空。 |
| `document-0001/策略/读法/initial-plan.json` | 哪个范围交给哪批、字段顺序、输入及任务指纹、哪些章节过长。原文坐标从 0 开始，左闭右开。 |
| `requests/`、`responses/`、`initial/` | 模型实际看到什么、答了什么、哪次被拒收或暂缓。连接失败可能没有回答文件。 |
| `initial-audit.json` | 逐条定位、表格空白与未解释格、哪些批次尚未完成、错批读数的责任批是否已提到它。 |
| `result.json` | 通过结构检查的候选、原文证据和待核原因。格式合格仍可能归错对象。 |
| `document-0001/策略/views.json` | 按字段与原文位置对照不同读法的提及情况。每条保留各自候选编号。相同读数可能属于不同测试。 |

`value_mentioned` 只表示该格内有可定位的值。表头、空白、原文明写不适用、未提及和损坏的表格分别记录。未提及的格可能只是行名或无关数据。`cross_batch` 用原文坐标指出其他批次找到的线索，需要核查后才能归属。`missing_in_owner` 表示责任批没有独立返回同字段同位置的值。不会将其自动算成正确答案。

退出码 0 表示预检成功，或本次读取未触发待核和失败。3 表示需要核对或有未完成范围，1 表示命令或配置失败。若 `status=needs_check`，先查看审计记录。不要将空答、成功发送、程序标记通过或候选并集当作召回率。首次结果与后续核查、补读和主表分开评分。实际运行目录含原文和回答，请保留在本地。

## Python 示例

~~~python
from pathlib import Path
from niceextract import first_read, load_task

text = Path("sample.md").read_bytes().decode("utf-8-sig")
task = load_task("tasks/lamps/v0001/task.json")
check = first_read(text, task, strategy="chapter-batch", check=True)
print(check["plan"]["planned_calls"])
~~~

实际执行时可传 `backend=` 提供单次请求的适配器，或传 `model=` 和凭据来源。用 `output_dir=` 保存结果。不同视角分别调用后，可以把同文、同任务、同分段的各份 `report["audit"]` 交给 `niceextract.compare_views`。手动比较时也应固定模型、参数和字段顺序。
