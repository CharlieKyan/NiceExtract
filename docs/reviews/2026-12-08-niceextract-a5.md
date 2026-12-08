# NiceExtract 0.1.0a5 科研主表、补读与批次索引

以公开 `main` 的 `8953f7714412228fd8a3f433a5f5a2520cd65cf0` 为基准，从干净的独立工作树移植。代码目标为 `7624c011bcc0e395c84c949e63f62804160f49e6`，发行标签为 `v0.1.0a5`。本审查摘要及索引另行提交。实现者核对了两个命名空间的源码差异，独立审阅者另行检查公开版原有配置、安装接口、敏感值处理、工作流权限和包内容。

## 1. 文件与职责

| 范围 | 文件数 | 增删行 | 文件与用途 |
| --- | ---: | ---: | --- |
| 发布及验收 | 5 | +134 / −3 | 声明公共包版本、安装入口、发行清单和 GitHub 发布步骤，更新基准脚本。<br>位于 `.github/workflows/` 的 `ci.yml`<br>`MANIFEST.in`、`pyproject.toml`<br>位于 `scripts/` 的 `formal_question_smoke.py`、`mineru_acceptance_benchmark.py` |
| 用户说明 | 5 | +125 / −5 | 更新安装、输出定位、补读预算和旧 CSV 列迁移说明。<br>`CHANGELOG.md`、`README.md`、`README.zh-CN.md`<br>位于 `docs/` 的 `dataset-assembly.md`、`pdf-input.md` |
| 抽取与运行 | 28 | +1387 / −154 | 将项目、限定轮数的补读、命名及结果定位接入 CLI 和 SDK，保留公开版的兼容配置、重试和脱敏。<br>位于 `src/niceextract/` 的 `__init__.py`、`analysis.py`、`automatic_execution.py`、`cli.py`、`diagnostics.py`、`execution.py`、`expert_review.py`、`extract_project.py`、`extraction_passes.py`、`filing_replay.py`、`format_recovery.py`、`input_paths.py`、`models.py`、`normalization.py`、`output_names.py`、`parallel_runtime.py`、`pipeline.py`、`progress.py`、`prompting.py`、`prose_syntax_retry.py`、`reporting.py`、`result_index.py`、`row_relations.py`、`row_task.py`、`run_output.py`、`table_retry.py`、`table_routes.py`、`task_input.py` |
| 数据与证据 | 26 | +4097 / −63 | 组装科研和严格主表，跟踪主体、读数、条件、复核及逐格证据。<br>位于 `src/niceextract/` 的 `dataset.py`、`dataset_alternate_reading.py`、`dataset_citation.py`、`dataset_discovery.py`、`dataset_formal.py`、`dataset_formal_routes.py`、`dataset_hierarchy.py`、`dataset_io.py`、`dataset_organization.py`、`dataset_owner_reading.py`、`dataset_reading_review.py`、`dataset_research.py`、`dataset_research_context.py`、`dataset_research_fit.py`、`dataset_research_table.py`、`dataset_research_use.py`、`dataset_resolution_table.py`、`dataset_snapshot.py`、`dataset_statement_review.py`、`dataset_statistics.py`、`dataset_subject_identity.py`、`dataset_subject_rows.py`、`dataset_supplement.py`、`jev_evidence_questions.py`、`jev_evidence_review.py`、`jev_review.py` |
| 测试 | 32 | +2693 / −16 | 使用合成输入检查新的表格和运行方式，回归公开版 API、错误处理、脱敏及逐格说明。<br>位于 `tests/` 的 `test_citation_percent_basis.py`、`test_cli_experience.py`、`test_cli_passes.py`、`test_column_task.py`、`test_dataset_annotation.py`、`test_dataset_io.py`、`test_explanation_filing.py`、`test_extract_project.py`、`test_extraction_passes.py`、`test_filing_replay.py`、`test_formal_rows.py`、`test_formal_value_occurrence.py`、`test_input_paths.py`、`test_jev_evidence_review.py`、`test_named_output_credentials.py`、`test_named_outputs.py`、`test_owner_reading_policy.py`、`test_prose_format_recovery.py`、`test_prose_gap_checkpoint.py`、`test_prose_syntax_retry.py`、`test_research_projection.py`、`test_research_scenario_context.py`、`test_research_statements.py`、`test_result_index.py`、`test_simple_task_prompts.py`、`test_subject_identities.py`、`test_subject_public_workflow.py`、`test_subject_row_layout.py`、`test_table_entry_cli.py`、`test_table_result_contract.py`、`test_typed_value_delivery.py`、`test_value_occasion_location.py` |

## 2. 公开用户能看到的变化

安装包、Python 模块和 CLI 继续使用 `niceextract`，公开环境变量与兼容回退继承自 a4。带列定义的任务可以按原文对象及条件生成科研主表，按行保存引文。旧版脚本若从 CSV 读取逐字段复核说明，请读取 `main.annotated.csv`。多篇任务可以在同一项目文件中分别设置抽取、分析和补读预算。批次目录名包含时间和表名，篇首标题可作为文章目录名；索引标出完整或部分交付。

## 3. 核对发现与解决的问题

移植时发现多轮 CLI 在部分显式连接配置下丢失模型选项。现将显示设置和调用设置分别传递。新的论文标题也可能包含用户为本次运行注册的敏感字符串。自动生成路径前先脱敏；索引先找出实际存在的相对目标，再判断相对路径能否展示。用户指定的父目录含敏感内容时，安全的相对链接仍可用。

## 4. 实际验证

- 最终 Windows 源码快照执行全量离线 `python -m pytest -q -rs`。3,445 项通过，1 项因该 Windows 账户无法创建符号链接跳过，耗时 304.05 秒。
- 分别将 wheel 和源码包离线安装到全新的虚拟环境，核对版本、包来源、pip check、CLI 和模块入口。使用回环 HTTP 从两个安装各跑两轮，输出包含合成记录 18 K、21 K，离线索引准确指向最终 CSV。CI 中的安装后验收脚本在 Windows 上完整执行通过。
- 独立检查覆盖 a4 的环境与认证选项、日志、并发和恢复，以及新索引中敏感标题、显式根目录和路径。分发文件与公开源码清单交叉核对。测试仅使用合成数据、离线回放与本地模拟服务，真实模型端点调用为 0。
- 本摘要在 GitHub 发布前编写。工作流在四项 Windows/Linux、Python 3.11/3.13 检查通过后，使用同一份经安装测试的 wheel 与源码包创建预发布及 SHA-256 清单。PyPI 由项目维护者单独上传。

## 5. 人工复核入口

- [dataset.py 第 230 行](https://github.com/CharlieKyan/NiceExtract/blob/7624c011bcc0e395c84c949e63f62804160f49e6/src/niceextract/dataset.py#L230)。按任务配置组表，分别查看明细、简表和逐格说明。
- [extraction_passes.py 第 57 行](https://github.com/CharlieKyan/NiceExtract/blob/7624c011bcc0e395c84c949e63f62804160f49e6/src/niceextract/extraction_passes.py#L57)。检查首轮快照、补读额度、恢复和最终表的状态。
- [extract_project.py 第 120 行](https://github.com/CharlieKyan/NiceExtract/blob/7624c011bcc0e395c84c949e63f62804160f49e6/src/niceextract/extract_project.py#L120)。校验全部文档，保留显式 ID 和每篇预算。
- [result_index.py 第 10 行](https://github.com/CharlieKyan/NiceExtract/blob/7624c011bcc0e395c84c949e63f62804160f49e6/src/niceextract/result_index.py#L10)。依据真实相对路径链接 CSV，保护敏感的标题和路径。

## 6. 结论

当前可接受。多轮任务的额外阅读依赖用户的模型、调用额度及原文结构。默认补读检查正文，表格仍按首轮结果查阅。安装与离线测试核实程序和文件交付行为；研究准确率和漏提率需按各任务、原文及专家标注独立衡量。本次公开仓库与分发件包含软件和合成材料。
