# 原文位置、工况与主体复核

目标标签为 `v0.1.0.dev67`。实施前检出干净，基准提交为 `f40eb9d60a1111330a5a93927f752443594c8521`。本次涵盖同一提交中的代码、测试、版本与文档。私有语料、模型答案与核查记录保存在仓库之外。

## 文件与行为

| 文件 | 原有问题及本次变化 |
|---|---|
| `normalization.py`、`dataset_snapshot.py`、`dataset_subject_identity.py` | 抽取端找到原句后，组表可能因转义写法不同丢掉位置。现在复用唯一、同一坐标的原文拼写，并验证原值所在位置。 |
| `dataset_citation.py`、`dataset_alternate_reading.py` | 同一读数的单位两边采用一致的空格规则。针对不同工况，明确写全主体、指标、数值和单位的简单陈述可以产生有独立编号的新观测。 |
| `dataset_owner_reading.py`、`dataset_formal.py` | 用表格行列或读数所在分句核实简单归属，有争议时保留候选。直接测量对象与用户所要的行主体分别核对。按用户字段定义排除的表行类型不能直接充当主体。 |
| `jev_evidence_questions.py`、`jev_evidence_review.py`、`jev_review.py` | 正式归属题给出原文、备选对象与所问读数的位置。复核结果可以更改直接对象或行主体。无法判定时保留明细。每个采用的答案可通过单元格的作业编号回查。 |
| `tests/test_citation_percent_basis.py`、`tests/test_formal_value_occurrence.py`、`tests/test_value_occasion_location.py`、`tests/test_owner_reading_policy.py`、`tests/test_jev_evidence_review.py` | 合成测试覆盖单位分母、宽引文内两次实验错配、原始位置、两种意见冲突、证据不足以及版本化复核。 |
| `pyproject.toml`、`src/attestextract/__init__.py`、`CHANGELOG.md`、`docs/dataset-assembly.md`、本摘要与索引 | 更新包版本、命令说明及审查记录。 |

## 重点审阅位置

- 表头单位、分母和工况应属于同一次报告。[数值及单位的出处](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev67/src/attestextract/dataset_citation.py#L159)
- 新发现的记录须有独立原文和明确工况，并通过去重和字段检查。[不同工况的独立记录](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev67/src/attestextract/dataset_alternate_reading.py#L65)
- 初次归属、同名对象、复核弃选和用户要求的主体都影响最终单元格。[归属判定与正式组表](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev67/src/attestextract/dataset_formal.py#L103)
- 每个采用的答案可与题目、出处和最终单元格逐项核对。自动采用代表这项任务的决定方式，准确性须单独评价。[本地复核结果](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev67/src/attestextract/jev_evidence_review.py#L19)

## 验证与限制

实现者及独立只读审阅分别检查了常规抽取入口、原文位置、表格角色、同名范围、宽引文、多测量值和旧归属能否被有据的判断更正。交叉检查发现的错误已加入合成回归。测试使用公开合成材料。

真实语料验收固定首次抽取，逐任务重组主表并运行本地权重。复用回执时核对相同模型、原文、题目、选项和前置答案。此次没有新增在线模型请求。预选原文中的找回率与全文新增内容的逐项核查分别计数；同一论文曾用于开发，评阅没有领域专家盲审。

24 个任务共含 94 个预选参考事实。dev66 收对 4 项、多报 2 项。dev67 关闭本地复核收对 3 项、多报 0 项，开启后收对 18 项、多报 0 项。原有 4 个正确结果在开启复核后全部保留。全文新增的 96 个主体与观测配对中，44 个有原文支持，22 个查出错误，29 个依据不足，1 个为重复佐证。8 次改选中有 1 次纠正第一遍、3 次改错，另外 3 次属于同一对象、1 次未纠正原错误。3 个改错中有 2 个最终进入主表。自动裁决在这批文献上的表现不足以支持无人复核交付。

Windows 上使用 Python 3.13 执行 `python -m pytest -q`，3337 项通过，1 项跳过。通过 `python -m build --no-isolation` 从源码包构建 wheel，两个包内的 117 个 Python 文件均与受审源码逐字节一致。单独安装 wheel 后，52 项专项测试通过，命令行、抽取、重组、查询与 `pip check` 通过。真实本地模型的 353 个答题结果与安装测试中的合成回放分别统计。

相对 dev66，业务代码新增 506 行、移除 57 行，测试新增 338 行、移除 4 行，文档新增 42 行、移除 2 行，构建元数据变更 1 行。软件修复通过本地验收。全文新增结果仍需对照引文复核，特别是同一段落同时报告多个对象的情况。
