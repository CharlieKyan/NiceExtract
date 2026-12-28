# 只用已取得的证据做关联对照

本页说明不带新增开关的流程。dev14 的观测核验和可选全文复查见[一条观测怎样进入研究结果](observation-review.md)。

这组工具用于研究“同一批首读证据还能说明什么”。普通任务可以继续沿用原来的入口。dev13 从 dev11 开发，独立于 dev12 的多角度汇总试验。比较结果始终标记为 `research_only`，不会更新已交付的表格，也不会取回另一段原文或发起补读。

## 怎样使用

先按[首次阅读](first-read.md)说明准备字段和任务说明。选择一份 Markdown，按原分段直接阅读，单独读表。下面第一条需要替换为已经配置的模型名称，运行会把资料交给该服务并可能产生费用。已有对应首读目录可从第二条开始。

```powershell
niceextract first-read --input paper.md --task task.json --strategy original --view direct --table-policy separate --table-data-rows 4 --model-id PROVIDER:MODEL --output-dir read
niceextract compare-evidence --input paper.md --task task.json --prior read/document-0001/original/direct --check --output-dir preview
niceextract compare-evidence --input paper.md --task task.json --prior read/document-0001/original/direct --output-dir comparison
```

第二条只在本机核对和估算第一轮请求，退出码为 0。核验轮依赖模型提出的问题，预检无法预报其大小。第三条也在本机运行，返回研究结果，退出码为 3，表示有待核对的内容。使用不同的空输出目录。需要 C 组时，给第三条增加 `--model-id PROVIDER:MODEL`，按提供方配置密钥环境变量。会发送任务说明、可用的候选字段及已锁定的引文和坐标。请把所有运行目录视为敏感资料。

Python 入口可以直接使用同一次首读的返回值。

```python
from niceextract import compare_evidence, first_read

prior = first_read(text, task, backend=reader, strategy="original", view="direct")
report = compare_evidence(text, task, prior)  # 本地比较
report_with_model = compare_evidence(text, task, prior, backend=reviewer)
```

`reader` 和 `reviewer` 是按项目协议配置的模型适配器。关联核验适配器要求单次尝试。每个文档任务最多一轮提出问题和一轮检查反例。没有可用记录时不发请求。超出预算、返回截断、返回格式错误、遗漏独立判断等均报错，不能把报错算作没有疑点。

## 怎样读结果

| 位置 | 含义 |
| --- | --- |
| `frozen.json` | 锁定的引文、原文起止位置、候选、覆盖情况及内容指纹。位置采用原始 Unicode 文本的左闭右开区间 |
| `result.json → facts` | 保留首读的全部候选及问题。通过 `origin` 回到首读记录。格式错误等另见 `coverage` 与首读的原始回包 |
| `arms.A0` | 同一批候选中单条即可定位的结果。不会加入分区标题、表题或跨段关联。要比较旧首读，需单独输入旧报告 |
| `arms.A1` | 加入本区标题和表题，阻止跨区引用。只有误引数字格且本区有唯一匹配的单位标题时，才尝试更换单位出处 |
| `arms.B` | 利用相同分区中的实际合并范围补对象。数值只被引用为条件时，要求它在对象覆盖范围内，另有至少两格在同一列、同一组标题下给出一致字段和单位依据，才单列这个数值 |
| `arms.C` | 可选。先提出关系，再独立寻找反例。发生明确字段冲突时，保留原条目，暂停该投影，重新检查依赖它的推导。第二次意见仍来自同一个模型 |
| `decisions`、`jobs` | 前者列出每个提议及原因。后者区分请求数、核验问题数和涉及的提议数。相同局部表头、同一字段的质疑可以合问，仍要求逐格给出引用 |
| `withheld`、`field_conflicts` | 前者是没有出现在最后一组结果中的原始记录编号。后者是 B 到 C 中止的投影，包含证据失效的派生项。两者可能重合，均不能解释为人工工单数 |

例如表格上半区的长度单位是 cm，下半区为 mm。下半区的 24 必须沿着本区标题解释。表格换向、重启标题、合并单元格或存在多层标题时，先保留坐标和各级出处。没有明确标题的首行可能是数据。版面已丢失、续表没有本地依据、脚注例外未明确时，程序不能保证还原原意。图片和曲线不在范围内。

跨段关联要求对象与场景同时得到成员引文支持，且适用范围可核实。一个标识即使只在排版上有差异，也只能触发提问。模型还要说明为什么两处谈的是同一次事件，并提供数值、成员和适用范围的原始引用。同一组编号、共同提及或只在同一段出现都不能单独证明关联。旧联合入口沿用有限的中英文句式保护，未覆盖所有语言、行业和歧义。

## 如何保证可以复查

只使用可信的首读目录，保存原始文件、任务与程序版本。这里的指纹用于重放检查，无法防范同时伪造所有材料。旧版报告没有明确保留的标题和上下文不会事后补入。缺少完整性依据的旧候选保留在清单中，相关未核实文字不能作为模型证据。原文、任务或报告不一致会终止比较。

比较同一实验的 A1、B、C 时核对 `frozen_sha256`。跨首读实验还应分别记录模型、分批方式、输入、回答上限和故障。看到一个数字、证明一格归属正确、交付整张表是三种不同的指标。自动采用前应另外对照原业务结果，核查新增、丢失、误配、未知项与人工时间。
