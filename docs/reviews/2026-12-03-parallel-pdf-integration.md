# 2026-12-03 并行抽取、MinerU PDF 与坏表隔离

基准为 GitHub 主分支的 `75f878ca94f6c6126213cd69408fd133a03496f8`，审查目标为 `v0.1.0a4`。集成检出从干净的基准提交开始。先移植 `eadefbd` 的并行逻辑，再整合 `27eff4f` 所含的 PDF 路径和坏表隔离。主工作区原有的未提交内容不在集成差异内。公开验收只使用合成输入。

## 1. 文件和职责

| 文件 | 职责 |
| --- | --- |
| `parallel_runtime.py`、`chunk_dispatch.py`、`cli.py`、`pipeline.py`、`__init__.py` | 在现有 Python 和命令入口发现输入、安排文档和任务、限制在途请求并汇总完成状态。 |
| `execution.py`、`automatic_execution.py`、`automatic_provenance.py`、`errors.py`、`backends.py`、`diagnostics.py`、`field_planning.py` | 保留调用预留和确认送达状态，按请求隔离 HTTP 诊断并保障共享 transport 生命周期。失败凭据在诊断和批次清单脱敏。 |
| `input_paths.py`、`mineru_input.py`、`pdf_evidence.py`、`structure.py` | 发现目录和同名输入，调用本地 MinerU，核验源、模型和缓存摘要，并在证据对齐时记录物理页码。 |
| `document_routing.py`、`contextual_chunking.py`、`planning.py`、`models.py`、`archive.py`、`decision_bundle.py`、`reporting.py` | 单独划出损坏表。结果和报告保留原网格可用的表、坏表的复核候选、页码和范围。归档验证证据来源。 |
| `analysis.py`、`verification.py`、`verification_sources.py`、`verification_replay.py` | 已启用的分析使用同一请求并发额度。查证搜索、阅读和回放跳过坏表复核区间。 |
| `dataset.py`、`dataset_io.py`、`dataset_snapshot.py`、`dataset_citation.py`、`dataset_supplement_packs.py`、`dataset_extraction_owner.py`、`dataset_identity.py`、`dataset_resolution.py`、`dataset_resolution_table.py`、`dataset_source_roles.py`、`dataset_prose_rows.py`、`dataset_filing.py`、`dataset_measurement_use.py`、`dataset_field_fit.py`、`dataset_shared_settings.py` | 组表、冻结、离线重建、表头和归属判断沿用相同证据范围。复核内容与普通数据行分开。 |
| `tests/test_parallel_*.py`、`test_input_paths.py`、`test_mineru_input.py`、`test_pdf_page_evidence.py`、`test_table_fallback_*.py`、`test_document_routing.py`、`test_analysis_entry.py`、`test_analysis_routes.py`、`test_diagnostics.py`、`test_table_entry_cli.py`、`test_table_entry_smoke.py` | 合成回归覆盖并发、失败与恢复、PDF 证据、输出兼容和凭据脱敏。 |
| `scripts/parallel_acceptance.py`、`scripts/mineru_acceptance_*.py`、`scripts/table_entry_smoke.py`、`examples/parallel/`、`.github/workflows/ci.yml` | 用合成文件验收已安装的串并行抽取、PDF 转换和混合表格批次。 |
| `pyproject.toml`、`MANIFEST.in`、双语 README、`CHANGELOG.md`、`docs/EXECUTION.md`、`docs/TABLE_EXTRACTION.md`、`docs/pdf-input.md`、本摘要与索引 | 保留发行包和命令名，增加可选 PDF 依赖、版本、安装和使用指引。 |

前六行模块都位于 `src/niceextract/`。摘要与索引之外，业务代码 42 个文件，增 2101 行、删 196 行。测试和验收脚本 20 个文件，增 2166 行、删 13 行。文档 7 个文件，增 97 行、删 2 行。其余 7 个文件包含打包配置、CI 和合成输入。

## 2. 行为变化

| 入口或规则 | 原行为 | 当前行为 |
| --- | --- | --- |
| 抽取入口 | 调用处理一篇文档和一个任务。 | 单项沿用单个结果。批次按输入顺序交付各任务结果，默认共用四个在途请求位，累计调用额度按任务计算。 |
| PDF 输入 | 用户先转换成文本。 | `[pdf]` 安装本地解析组件。CPU 为默认，多个任务复用一篇 PDF 的原始 Markdown 和可查页码。 |
| 自动表格路由 | 无有效网格时，文档可能在规划阶段停住。 | 正文和有效表继续，坏表的候选放入 `table_fallbacks` 待审。清单以表号和可定位的页码提示复核。 |
| 输出与恢复 | 单次运行保存原引文和失败诊断。 | 普通显式 JSON 保持原文证据，新增失败和复核回执脱敏。对无法确认结果的并发请求保留已用预留。 |

## 3. 审查发现

实施者自查之外，独立只读审阅分别核对了调度、恢复、PDF 对齐、坏表证据边界和脱敏。合成复现覆盖过早关闭共享 HTTP transport、检查点或批次路径回显凭据、显式坏表结果回显凭据。修复后增加了回归。旧测试的故障输入改用仍不支持的扩展名，继续核对配置完成后的诊断脱敏。

## 4. 验证

| 实际检查 | 结果及范围 |
| --- | --- |
| 独立 Python 3.13 环境运行 `python -m pytest -q` | 3235 项通过、1 项因当前 Windows 环境无法创建符号链接而跳过。包含模拟 HTTP、本机 HTTP/TLS、离线回放和批次脱敏回归。 |
| `python -m build`、在独立环境安装 wheel、`pip check`、`niceextract --version`、`niceextract demo` 和 `niceextract d1` | wheel 和源码包构建成功。wheel 内 135 个包文件与源码一致。独立基础安装通过依赖检查，命令、离线演示和归档均成功。 |
| 已安装包执行 `table_entry_smoke.py` 和 `parallel_acceptance.py` | 混合批次只标出坏表所在任务，合成抽取共 7 次。串行和并行均为 16 次本机模拟 HTTP，候选及引文一致，峰值分别为 1 和 8。耗时 19.641 秒及 4.893 秒。 |
| Windows Python 3.12 从离线缓存安装 `[pdf]`，执行真实本地 CPU MinerU 3.4.4 `extract --check` 和 `mineru_acceptance_score.py` | 两份、三页合成 PDF 均通过离线预检，12 项解析与页码检查全部通过，包含中文双栏、跨页表、公式和扫描件。 |
| 暂存文件检查与 `git diff --check` | 公开差异只包含代码、配置、文档和合成材料。检查新增内容的凭据特征与私有文件类型。 |

本轮真实模型接口调用为零。GitHub 的 Windows 和 Linux 运行结果以集成 PR 和目标提交的 Actions 为准。

## 5. 人工复核入口

- [并行和准备队列](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0a4/src/niceextract/parallel_runtime.py#L196) 核对文档、任务和模型请求各自的上下文及排序。
- [批次 CLI](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0a4/src/niceextract/cli.py#L576) 核对凭据脱敏、聚合状态和普通安装入口。
- [MinerU 转换](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0a4/src/niceextract/mineru_input.py#L241) 核对已验证的缓存、读取边界和失败隔离。
- [损坏表范围](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0a4/src/niceextract/document_routing.py#L22) 核对可用网格和复核范围的划分。
- [组表入口](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0a4/src/niceextract/dataset.py#L216) 核对普通导出采用经过划分的原文区间。

## 6. 当前可接受范围

合成验收覆盖识别到的网格错误、重复值和扫描页定位。复杂表格仍应按原页复核，无法验证对齐的引句不填页码。生产端点的限流、真实抽取准确率及不同硬件的解析速度由各自运行条件决定。
