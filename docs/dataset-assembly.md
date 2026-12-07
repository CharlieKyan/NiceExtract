# 从冻结观测生成科研数据表

一项观测包含原值、直接对象、条件和证据位置。例如原文报告“样品 A 的质量为 3.70 g”，正文或表头还可能指明它取自设备 R。要检索 R 的相关观测，可以沿有证据的来源关系找到 A。设备质量一列只能接收直接描述设备的质量值。跨论文统一身份和含多个角色的对照任务超出本版范围。

## 用一条命令补读

如果平常已经能运行 `attestextract extract --input paper.md --task task.json`，在末尾加 `--passes 2` 即可。第一轮照常抽取，第二轮让同一模型对照用户列和已有结果回看原文。默认补读可分句的正文，寻找漏掉的数值、条件或定性结果，表格沿用首轮的单元格抽取。补读沿用初次抽取所选主模型，单次请求最多发送一次。需要旧版的定性比较和变化补读时，可选择 `--pass-mode statements`。本地 Intern-Decision-4B 复核仍由 `review-dataset` 命令启动。

默认的 `--passes 1` 只做首轮。设置更多轮表示上限。已读完可处理的材料且没有新增时会提前结束。每次补读默认最多调用 `ceil(正文字符数 / 3000)` 次，最少给一次额度。用 `--pass-calls 2` 可限制每个追加轮次最多调用两次。设为 0 会跳过该篇的付费补读，仍可生成科研主表。每次全新运行都会重新抽取；使用 `--resume` 续跑时，补读会复用已保存的调用记录。

多篇共用任务时，在项目目录保存一个 JSON 文件。例如下面两篇分别允许最多一次和零次补读。相对路径从项目文件的位置算起，已有终端模型设置继续生效。

```json
{
  "task": "task.json",
  "options": {"model_id": "deepseek:deepseek-flash"},
  "documents": [
    {"id": "paper-a", "input": "papers/a.md", "pass_calls": 1},
    {"id": "paper-b", "input": "papers/b.md", "pass_calls": 0}
  ]
}
```

```console
attestextract extract --project project.json --passes 2
```

在末尾加 `--check` 可以先看每篇的抽取、归属核验和额外补读上限，无需发送模型请求。项目也接受 `env_file`、`output_root`、`table_subject_file`、`dataset_config` 和 `final_dataset_config`。若第一轮使用正式表、最后交付科研主表，可分别指定两份组表配置。每篇的 `max_model_calls`、`max_analysis_calls` 和 `pass_calls` 可单独设置。

项目运行后打开终端列出的批次目录。每篇的 `run/passes/final/dataset/main.csv` 是最终科研主表，同目录的 `annotation.json` 可查看带出处的读数。`run/result.json` 是首轮结果，`run/passes/passes.json` 记录实际轮次、调用数、是否还有未读材料及结束原因。达到预算上限时，主表会保留已经找到且有出处的记录。批次目录的 `project-run.json` 记录每篇的退出状态。

## 历史运行

以下旧布局适用于历史任务。新版列清单任务使用科研主表。

保留输入时的 UTF-8 原文和换行。将下列路径替换成自己的文件。命令只读取本地文件，新建一个输出目录。

```sh
attestextract assemble-dataset --input source.md --run-dir run --output-dir rebuilt --dataset-config dataset-options.json
```

默认读取 `run/result.json` 和 `run/analysis/analysis.json`。自定义路径可用 `--result` 和 `--analysis` 指定。文件缺失、文档校验失败或配置无效会返回错误。重建时选另一个输出目录，以便保留可比较的旧版本。

dev48 更新了简单任务的抽取提示与表格补读策略。早期版本尚未完成的简单任务可用原安装版本续跑，也可用 dev48 在新目录重新抽取。已完成的观测优先运行可直接用上述离线命令重新组表。

`--dataset-config` 可省略。框架从冻结任务读取完整字段列表和定义，从已有分析读取主表行的主体描述。以下为一个合成任务的选项文件。

```json
{
  "row_subject": "individual specimens",
  "identity_fields": ["specimen"],
  "subject_label_field": "specimen",
  "field_policies": {"mass": {"allowed_units": ["g"]}}
}
```

`identity_fields` 中的字段必须已存在于任务。只有显式指定的 `subject_label_field` 可以接收有出处的目标名。序列号、站点编码等身份字段需要各自有证据的原值。省略 `identity_fields` 时，`subject_label_field` 可单独作为身份字段。配置多个身份维度时须包含显示名字段（如有）。各列的证据和冲突分别判断。完整明细始终可用于审阅。新指定的行主体会重新约束已有关联。

可用字段约束包括 `allowed_units`、`allowed_purposes`、`allowed_statistics`、`required_conditions`。每项都是允许的字符串列表，按原值精确匹配。可从已有观测明细查看可用值。不同条件下的测量在组表时分别保留。

## 按列清单生成正式主表

列清单任务默认使用 `row_policy="research"`。打开 `dataset/main.csv`，原来的字段仍按顺序排列。最后两列「读数说明」和「出处位置」分别给出单位、条件、必要的归属说明和原文字符位置。若与用户列同名，导出列会追加下划线。`dataset/annotation.json` 按行给出各字段的值、引文和位置。字符位置从零开始，区间包含起点，到终点之前结束。

例如，一台设备使用探头 A 测得 60 °C，主表可在设备行的温度列保留 60，同时列出探头 A、°C 和测试条件。若因上下文才把探头归给设备，可阅读「推断」旁的原文。字段限定比原词更细时，读数可以带口径说明；来源明确属于其他用途时，关联值可出现在该行备注。正文或表格缺少可定位的读数时，仍可到明细查找候选。

重建历史结果时会读取当时保存的行配置。需要严格筛选或维持旧版 CSV 列数时显式选择 `row_policy="formal"`。对同一批已存回答使用另一套规则，可运行 `assemble-dataset`，通过 `--dataset-config` 指定 `{"row_policy":"research","subject_label_field":"设备名称"}` 并选择新的输出目录。

如果列清单只有属性，也没有规定行对象，科研表会附一列「原文对象」，按读数所在的实验和条件分行。可用 `query_dataset(data, attribution_basis="inferred")` 查看推断归属，用 `display_citation_status="located"` 筛选已定位的展示证据。原观测的陈述性质和引文状态仍可独立查询。

需要补查正文中的比较或变化描述时，运行 `supplement-dataset --statements-out readings.json`。该命令仍需提供原文、原运行目录、模型和专用账本，通过 `--max-calls` 限制此文档账本的累计次数。程序按通用的比较和变化用词选句，模型对照用户列清单，返回原句中可定位的对象和描述。使用 `assemble-dataset --reading-review readings.json` 可在新目录对比补读前后的主表。

下面是一份完整的合成任务。把它存为 `task.json` 即可用于一篇或一批文档。

```json
{
  "columns": {
    "设备名称": "报告中的设备名",
    "温度": "设备所配探头的实测温度",
    "材质": "作者报告的设备材质"
  },
  "row_definition": "按设备记录，不同探头或测试分行。"
}
```

只提供列名时也可写成 `{"columns":["设备名称","温度","材质"]}`。框架先判断哪一列可表示主体。若设备和探头都有名称列，且行定义没有指明按谁记录，预检会列出候选。通过 `dataset_options={"subject_label_field":"设备名称"}` 或字段类型中的 `role="subject"` 指定即可。用 `context_fields` 声明只用于区分测试的列。任务要求抽取的测试条件本身可以是属性。主体列及辅助列独自出现时无法成行。

```python
from attestextract import describe_rows, extract

task = {"columns": ["设备名称", "温度", "压力"]}
print(describe_rows(task)["subject_label_field"])  # 设备名称
# backend 是已配置的抽取后端。output_dir 使用一个新目录。
result = extract(input_path="papers/", task=task, backend=backend, output_dir="runs")
```

普通 `extract` 自动组表。批次中的每篇文档复用该任务的行定义。单篇输出的 `diagnostics/row-contract.json` 保存实际选择。冻结后运行 `attestextract assemble-dataset --input source.md --run-dir run --output-dir rebuilt`，会按这份记录重建。对旧归档显式启用时，在 `--dataset-config` 选定的 JSON 文件里填入 `{"row_policy":"formal","subject_label_field":"设备名称","row_subject":"按设备记录"}`，其中列名必须与原任务一致。历史 `prompt_description` 加 `field_list` 任务沿用原布局，已有归档保留原件。

| 要查什么 | 去哪里看 |
| --- | --- |
| 想直接读每个主体有什么数据 | 打开 `run/dataset/annotation.json`。每条记录对应主表一行，先看 `entity` 知道是谁，再看 `fields` 里的非空属性。两个同名样品在不同条件下测得的结果仍分行。部分抽取写入 `annotation.partial.json`。运行根目录的 `run/annotation.json` 展示首轮抽取候选。 |
| 可以直接分析的行 | `main.csv` 按原列序输出。一个主体有一项文字、数值、范围或限值就可成行。抽取部分完成时文件名带 `.partial`。 |
| 为什么两个相同的设备名分行 | `lineage.json` 的 `rows` 按 CSV 的行序保存测量对象、条件和单元格观测编号。同一行需要共同测量的依据。原文报告两次测试时可保留两行。 |
| 一个格子为什么属于这台设备 | `rows[].cell_routes` 列出原文位置、引用的观测编号和采用的 JEV 作业编号。`main.annotated.csv` 在对应字段旁显示归属方式。 |
| 未进主表的温度、名称或总体均值 | 在 `observations.csv` 按 `formal_status` 和 `formal_reason` 筛选。`pending` 保留待查依据，`group_only` 保留总体范围，`identity` 为身份记录，`duplicate` 可回查首次记录。`lineage.json` 的 `objects` 保存篇内登记的对象。即使只做首轮抽取，`dataset.json` 的 `formal_projection.subject_mentions` 也列出主体列中能够定位的原名及其出处。 |
| 某项属性在三行重复出现了几次 | 查三个格子的观测编号。若都引用同一个编号，原始事实只计一次。 |

### 用本地决策模型复核正式主表

```sh
attestextract review-dataset --input source.md --dataset run/dataset --checkpoint /path/to/Intern-Decision-4B --output-dir reviewed
```

程序逐条判断疑点。探头的读数属于谁、探头装在哪台设备、这个值能否回答“设备平均温度”，是三个独立判断。实际测量对象未定时，先查直接对象，选中后才问相应设备。另两类问题判断不同观测能否同行、某项属性能否跨行显示。程序给模型看原值、目标字段和必要原文，表格观测还带表头与值格位置。模型可选择其他对象或证据不足。证据缺失、竞争项过多或材料超出输入限制时，记录原因供复核。

dev67 对有原文位置的读数先检查直接陈述或原表格。输入中的排版转义可按同一原文位置匹配，单位 `wt %` 与 `wt%` 使用同一比较方式。若另一处明确报告了不同工况，框架可在能完整核对主体、属性、值、单位与新工况的简单陈述中保留独立观测。详情保留原候选。

运行上述复核命令时，直接对象和行主体的有据选项由本地模型裁定。它可以纠正首次归属；选择证据不足时，观测进入待核。字段、单位、任务范围和原文位置仍需通过各自的检查。每格在 `cell_routes` 留下采用的作业编号，按编号查 `reviewed/dataset.json` 的 `jev_review.items` 可读到当时的题目、选项、出处、答案和概率。主体判断可能出错，尤其要检查同句比较多个样品和相近读数的情况。其他题型可通过可重复的 `--jev-trial-axis` 参数查看实验选择，记录在 `jev_review.trial_decisions`。dev66 的五种题型均只作建议。

从源码包运行 `python scripts/formal_question_smoke.py --output synthetic.json` 可查看版本化题目和合成预期。在模型环境中加 `--checkpoint /path/to/Intern-Decision-4B`，会用实际权重各跑一次原顺序和反顺序，并在输出中保留逐项答案。退出码表示脚本执行状态，逐题的正误在 `matches` 字段中。

### 设计依据

原文位置与样品级字段出处分别借鉴了 LangExtract 和 PolyFT。表内方向、跨表编号与针对疑点的复查参考了 MatSKRAFT 和 MaTableGPT。验收按“主体、字段、值和必要范围”配对，每项参考事实最多匹配一次。[LangExtract](https://github.com/google/langextract) · [PolyFT](https://github.com/PolyFT/Polymer-Literature-Data-Extraction) · [MatSKRAFT](https://github.com/M3RG-IITD/MatSKRAFT) · [MaTableGPT](https://github.com/KIST-CSRC/MaTableGPT) · [Scientific Table Generation](https://github.com/bolucunecva/table_generation) · [TableTrace](https://github.com/tanaymihani/tabletrace)

## 历史简单任务的新抽取

对使用 `prompt_description` 和 `field_list` 的任务，有两种入口。

- 传入 `table_subject` 时，原有文档归属分析按单独的 `max_analysis_calls` 预算执行。随后默认生成数据表。Python 可额外传入 `dataset_options`，CLI 对应 `--dataset-config`。
- 只希望基于已有候选离线组表时，在 `extract(..., dataset_options={"row_subject": "individual specimens", "subject_label_field": "specimen"})` 中提供配置。此方式仅使用原抽取的模型预算。Python 从 `result.dataset` 读取数据，使用 `output_dir` 的运行同时写入 `dataset/`。

对没有保存归属分析的原始运行，可显式传入 CLI 的 `--raw-only`，或调用 `assemble_dataset(source, result_dict, analysis=None, **options)`。常规回放默认要求归属分析文件，以便识别错误路径或意外缺失的产物。

## 历史布局里的确认值与待定值

主表末列「记录状态」支持筛选。「已确认」表示局部归属、目标身份和字段适配均有依据。有来源的待定观测也可进表。例如原文明确某一读数属于甲、乙设备中的一台，就只显示一个候选行；同名设备的厂区仍有歧义时，在状态列列明范围待定。原文只给出毛料的长度，任务明确排除毛料长度时，仅保留观测明细。若原文给出长度、但未说明是否属于任务所指的可用长度，可按字段口径待定展示。状态区分原文直接报告的属性和用户请求的属性。未找到任何有依据的候选目标时，在明细中保留原值和引文。

原文名称与规范名可以指向同一篇内主体。明确的定义或分组以及同范围的局部属性陈述支持名称对应；样品属于设备、部件属于整体等关系各有方向。名称对应和属性记录可以分别查证。

普通抽取在首轮完成后检查可识别的表头及原始值格。有明确目标表头、其下有数值、相应格没有返回该字段时，可在同一抽取预算内定向补读一次。保留共享表头与已有值格的出处。图像、无法定位的网格或缺乏可识别任务字段的表头仍可能漏抽。离线 `assemble-dataset` 只使用已存输入与结果。

## 读取结果

| 文件 | 读取方式 |
| --- | --- |
| `main.csv` | 用户定义的列按原顺序输出，再附「记录状态」。如有重名，实际列名见 `dataset.json` 的 `status_column`。使用身份字段可直接读取主体，或按行序对照 `lineage.json`。 |
| `observations.csv` | 每条观测保留原始 `entity`、直接与目标主体名、原值、单位、条件、用途和候选指针。复合证据及各判断以 JSON 保存在单元格内。 |
| `lineage.json` | 查看每个主表行和每个值关联的观测 ID，再沿明细内的候选指针和 Unicode 字符偏移回读原文。 |
| `dataset.json` | 完整的可重用 JSON，含两张表、证据、独立的归属和字段适配状态、覆盖缺口与预算。可用它区分空值、字符串和数字。 |

省略主体显示名配置时，CSV 在「记录状态」中附上主体名。CSV 第一条数据行的主体在 `lineage.json` 的 `rows[0].subject_label`，第二条对应 `rows[1]`，依此类推。如需用单独的列筛选主体，请在 schema 中声明主体显示名列，并用 `subject_label_field` 指向它。

严格查询、关联检索和探索查询共用观测 ID。严格查询只返回已确认的入表观测。关联查询要求指定主体存在有依据的连接，可以返回部件、样品或组合对象的观测。探索查询还返回具有候选名称的待定记录。

```python
from pathlib import Path
from attestextract import assemble_from_files, query_dataset

dataset = assemble_from_files(Path("source.md"), Path("run"), subject_label_field="specimen")
measures = query_dataset(dataset, "A", field="mass")
related = query_dataset(dataset, "R", association_only=True)
leads = query_dataset(dataset, "R", exploratory=True)
```

## 可选的语义补查

### 本地 Jev 复核

dev49 提供独立的封闭选择复核入口。先用普通用户命令抽取并保留 dev48 的数据集。在支持权重自带 `inference.py` 的 Python、PyTorch 与 Transformers 环境中安装 dev49，并显式指定可信的本地 Intern-Decision-4B 目录。每个问题使用研究任务、原观测、原文和候选项；模型可选择一个主体、保留待核或排除。主表中的确认行作为基线保留。完整性按源观测 ID 核对，涵盖原有待定行和仅存明细的观测。漏抽线索和没有形成观测的隔离响应仍在原始文件中。

选中主体时，再让同一模型单独阅读字段定义、候选原值、单位和原文，判断原值能否回答该字段；第二次问题不显示第一次选择。只有两项均支持才送入组表，实际入表还要核对同源重复、身份与条件。两次选择及分数可分别查看。原本仅缺字段限定的待定行继续显示原值和待定原因，拒绝将其确认为目标字段会另加说明。

```sh
attestextract review-dataset --input source.md --dataset run/dataset --checkpoint /path/to/Intern-Decision-4B --output-dir final
```

打开 `final/annotation.json` 逐行阅读复核后的主表。需要筛选或计算时，可用 `final/main.csv`。同一行在 `lineage.json` 中给出各属性的观测编号，可凭编号在 `final/observations.csv` 或 `final/dataset.json` 里对照原文、模型选择和交付状态。完整答复、候选集和分数保存在 `dataset.json` 的 `jev_review.items` 中。分数表示模型在本次候选集中的偏好；科研准确率需要与原文、标注独立核对。运行默认使用 CUDA，可传 `--device cpu`。开发所用模型的权重、推理脚本和依赖信息可查阅[模型发布页](https://huggingface.co/internlm/Intern-Decision-4B)。

中断后重复命令，默认从输出目录旁的同名 `.sqlite` 文件复用已完成的选择。发生逐项验证错误时，程序将可用结果保存到独立的 `.partial-*` 目录，返回状态码 2。要对照两个完整结果，另选输出目录并通过 `--ledger` 指向同一账本。需要回退时直接打开先前的 `run/dataset/main.csv`；代码基线保留在固定标签 `v0.1.0.dev48`。

### 语言模型语义补查

先用零预算查看尚待处理的工作。此命令可在无凭据环境中运行，结果以 JSON 写到标准输出。每篇文档选一个单独的 SQLite 文件。

```sh
attestextract supplement-dataset --input source.md --run-dir run --dataset-config dataset-options.json --ledger review/work.sqlite --max-calls 0
```

启用模型判别时，设置 `--model-id` 和正整数 `--max-calls`，并配置该预设的凭据。重复使用同一账本，已派发的尝试继续占用累计额度，输入片段会发往所选服务。`attestextract models` 可列出预设。Python 也可用 `attestextract.dataset_supplement.run_supplement(dataset, source_text, ledger_path=..., max_calls=..., backend=...)` 显式传入单次尝试的后端。

返回值分别给出模型判别、失败、待核项、尝试数和后端报告的 token 用量。有失败且尚待处理的补查任务时，CLI 输出报告并返回状态码 2。模型判别带有证据和来源标记，独立保存在补查报告中。原文中缺少匹配候选的数字只构成查漏线索。例如页码、编号也可能进入队列。漏抽率和科学准确率需要与人工标注对照计算。

对于跨句或多处引证的肯定判断，模型须在 `applicability` 中说明适用对象与条件，并引用含有该项观测的局部原文，程序验证其坐标。只有单条局部引文时，可以直接以这处引文标出范围，`scope_basis` 会注明采用了这一方式。新发现的观测也要满足任务对单位、条件、统计量和用途的显式约束。
