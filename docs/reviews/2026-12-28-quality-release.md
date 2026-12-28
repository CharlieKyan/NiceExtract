# 0.1.0 单篇质量优先抽取与 GitHub 正式发行审阅

**结论**　已完成本地功能、证据、分发包和隐私核对，可进入 GitHub 验收。结果仍需研究人员审阅。

- 2026-12-28。以公开主线 `09ef2a0951691da20b7733fa8af6fca3ef36f05e` 为基准，在干净的独立工作区整合 dev23 最终实现和发布入口。原开发工作区、实验记录和内部审阅均保留在本地。
- [受审代码 `8c756725b303b8898e551de7dbaf932ece42749a`](https://github.com/CharlieKyan/NiceExtract/commit/8c756725b303b8898e551de7dbaf932ece42749a) 含全部实现、测试、配置与使用文档。后续文档提交只补本摘要和索引。基准无用户未提交修改，未纳入其他工作区的变更。
- 实现者自查，另有独立只读审阅覆盖发布范围、敏感资料、新入口、兼容性与凭据处理。独立安装验收覆盖 wheel 和源码包。
- 版本 0.1.0。记录时尚未推送，标签、[CI](https://github.com/CharlieKyan/NiceExtract/actions/workflows/ci.yml) 与 [GitHub Release](https://github.com/CharlieKyan/NiceExtract/releases/tag/v0.1.0) 待核实。发布任务仅针对指定仓库和固定标签，须测试矩阵通过，无 PyPI 上传步骤。

## 1. 变更概览

受审提交合计 244 个文件。业务代码 `src` 增 19,891 行、删 1,393 行，测试增 12,189 行、删 51 行，使用文档与版本记录增 992 行、删 18 行。其余为示例、构建、脚本与 CI。以下同类文件共用一条说明，文件名相对各行所示的目录。

| 文件 | 职责与原因 |
| --- | --- |
| `src/niceextract/` `__init__.py`、`bridge.py`、`cli.py`、`diagnostics.py`、`errors.py`、`models.py`、`pipeline.py`、`progress.py`、`quality_cli.py`、`task_chat.py`、`task_chat_questions.py`、`task_input.py` | 命令、库入口与任务配置，复用现有连接设置并显式选择质量流程 |
| `src/niceextract/` `chapter_planning.py`、`chunk_dispatch.py`、`chunk_response.py`、`condition_evidence.py`、`contextual_chunking.py`、`description_followup.py`、`description_review.py`、`first_read.py`、`first_read_audit.py`、`first_read_cli.py`、`frozen_reading.py`、`numeric_focus.py`、`prose_location.py`、`qualitative.py`、`truncated_prose.py`、`value_location.py` | 分段、阅读、补读和原文定位，保留原始坐标及阅读状态 |
| `src/niceextract/` `compare_evidence.py`、`coverage_alignment.py`、`coverage_claims.py`、`coverage_conditions.py`、`coverage_events.py`、`coverage_links.py`、`coverage_members.py`、`coverage_rescue.py`、`coverage_review.py`、`coverage_roles.py`、`coverage_spans.py`、`evidence_links.py`、`evidence_options.py`、`jev_evidence_questions.py`、`observation_changes.py`、`observation_draft.py`、`observation_grounding.py`、`observation_integrity.py`、`observation_ledger.py`、`observation_reconciliation.py`、`observation_recovery.py`、`observation_review.py`、`observation_selection.py`、`observation_sources.py`、`row_relations.py` | 整理观测和证据，按字段、对象、场次检查可用信息 |
| `src/niceextract/` `table_attribution.py`、`table_coverage.py`、`table_followup.py`、`table_notation.py`、`table_panels.py`、`table_retry.py`、`table_routes.py`、`table_window_migration.py`、`table_windows.py` | 处理表格边界、分窗和局部重试 |
| `src/niceextract/` `archive.py`、`dataset.py`、`dataset_alternate_reading.py`、`dataset_annotations.py`、`dataset_citation.py`、`dataset_experiment_settings.py`、`dataset_field_fit.py`、`dataset_filing.py`、`dataset_formal.py`、`dataset_formal_routes.py`、`dataset_io.py`、`dataset_measurement_use.py`、`dataset_ordered_readings.py`、`dataset_reading_review.py`、`dataset_research.py`、`dataset_research_fit.py`、`dataset_research_table.py`、`dataset_resolution.py`、`dataset_resolution_table.py`、`dataset_snapshot.py`、`dataset_source_roles.py`、`dataset_statement_review.py`、`dataset_statistics.py`、`dataset_subject_identity.py`、`dataset_subject_rows.py`、`dataset_supplement.py`、`dataset_supplement_packs.py`、`dataset_table_notes.py`、`extract_project.py`、`extraction_passes.py`、`extraction_result.py`、`legacy_delivery.py`、`legacy_delivery_evidence.py` | 保留批量及旧版交付入口，整理数据行、条件、引文和检查状态 |
| `src/niceextract/` `joint_config.py`、`joint_delivery.py`、`joint_evidence.py`、`joint_export.py`、`joint_grid.py`、`joint_project.py`、`joint_reader.py`、`joint_reader_protocol.py`、`joint_reader_source.py`、`joint_scope.py` | 联合抽取的配置、阅读、证据隔离和导出 |
| `src/niceextract/` `analysis.py`、`analysis_export.py`、`automatic.py`、`automatic_execution.py`、`backends.py`、`candidate_validation.py`、`execution.py`、`json_validation.py`、`recovery_context.py`、`recovery_locations.py`、`responses_backend.py`、`review_requests.py`、`structure.py`、`transport.py`、`transport_recovery.py`、`verification.py`、`verification_coverage.py`、`verification_queue.py`、`verification_receipts.py`、`verification_sources.py`、`verification_transport.py` | 维护请求、恢复和复核状态，区分传输、解析与证据问题 |
| `tests/` `test_compare_evidence.py`、`test_coverage_alignment.py`、`test_coverage_conditions.py`、`test_coverage_events.py`、`test_coverage_field_identity.py`、`test_coverage_links.py`、`test_coverage_members.py`、`test_coverage_rescue.py`、`test_coverage_review.py`、`test_coverage_roles.py`、`test_coverage_spans.py`、`test_fast_coverage.py`、`test_first_pass_runtime.py`、`test_first_read.py`、`test_focus_events.py`、`test_frozen_identity.py`、`test_observation_boundaries.py`、`test_observation_field_scope.py`、`test_observation_grounding.py`、`test_observation_integrity.py`、`test_observation_reconciliation.py`、`test_observation_review.py`、`test_observation_selection.py`、`test_quality_api.py`、`test_quality_cli.py`、`test_refinements.py`、`test_task_chat.py`、`test_task_chat_questions.py` | 接口、任务确认、证据与字段覆盖回归 |
| `tests/` `test_dataset_source_roles.py`、`test_dataset_statistics.py`、`test_joint_delivery.py`、`test_joint_grid.py`、`test_joint_meaning.py`、`test_joint_project.py`、`test_joint_quality.py`、`test_joint_reader.py`、`test_link_boundaries.py`、`test_ordered_readings.py`、`test_panel_scope.py`、`test_prose_location.py`、`test_table_attribution.py`、`test_table_binding_contract.py`、`test_table_bridge.py`、`test_table_data_rows.py`、`test_table_followup.py`、`test_table_label_scope.py`、`test_table_note_scope.py`、`test_table_retry.py`、`test_value_location.py` | 表格布局、对象范围、联合交付与原文位置回归 |
| `tests/` `test_ambiguity_entry.py`、`test_recovery_context.py`、`test_recovery_delivery_integration.py`、`test_recovery_locations.py`、`test_recovery_reuse.py`、`test_shared_recovery_budget.py`、`test_supplement_transport.py`、`test_transport_recovery.py`、`test_unsent_recovery.py`、`test_verification_coverage_resume.py`、`test_verification_format_recovery.py`、`test_verification_loop.py`、`test_verification_queue.py`、`test_verification_received_reply.py`、`test_verification_recovery_entry.py`、`test_verification_scope.py`、`test_verification_transport.py` | 复核、重试、证据恢复和预算回归 |
| `tests/` `test_chapter_planning.py`、`test_condition_evidence.py`、`test_conditional_property.py`、`test_description_followup.py`、`test_description_review.py`、`test_evidence_options.py`、`test_experiment_setting_rows.py`、`test_extraction_passes.py`、`test_legacy_delivery.py`、`test_numeric_focus.py`、`test_partial_source_evidence.py`、`test_printed_description.py`、`test_reading_controls.py`、`test_research_projection.py`、`test_research_statements.py`、`test_source_statement_protocol.py`、`test_truncated_prose.py` | 其他阅读、条件和交付契约回归 |
| `docs/` `EXECUTION.md`、`TABLE_EXTRACTION.md`、`core-runtime.md`、`dataset-assembly.md`、`description-review.md`、`evidence-linking.md`、`first-read.md`、`joint-extraction.md`、`numeric-focus.md`、`observation-review.md`、`task-chat.md`、`text-evidence.md`、`wide-tables.md` | 入口和专项使用文档，区分研究选项和正式质量流程 |
| `handoff/` `README.md`、`contract.d.ts`、`demo.py`、`example/expected.json`、`example/input.md`、`example/replay.json`、`example/task.json`、`pyproject.toml.in` | 应用集成示例、独立构建配置与契约 |
| `examples/joint/` `cycles.json`、`draft.json`、`materials.json`、`paper.md`、`project.json` | 联合抽取的合成示例 |
| `scripts/` `analysis_smoke.py`、`build_bridge.py`、`verification_recovery_smoke.py` | 独立桥接构建与安装后模拟验收 |
| `.github/workflows/ci.yml`、`CHANGELOG.md`、`MANIFEST.in`、`README.md`、`README.zh-CN.md`、`pyproject.toml` | 仓库根目录和 CI，更新安装、使用说明、版本与分发范围 |

## 2. 核心逻辑变化

- 公开主线原有 `extract` 支持批量 CSV。现在可用 `niceextract quality` 或 `extract_quality` 从已确认任务和一篇 Markdown 得到待复核 JSON。原命令与批量入口仍可用，已有任务不会自动切换至多轮质量流程。
- `extract_quality` 把条件、关联字段、成员、候选恢复、场次与字段用途六项检查传给 `extract_table`。后者未传检查项时沿用 `coverage`。两者均经 `build_draft` 独立复查，开启检查时使用 `reconciled` 恢复证据。复用已有逻辑，模型调用共同受 `max_calls` 限制。
- `_row` 对照原文检查引文和数值位置，其他列保留为空。输出为待复核观测。命令行 `--check` 只估算首读调用，正常完成返回 0，部分完成保存草稿并返回 3。配置或调用失败会报错。

## 3. 潜在问题与依据

- 审阅用合成配置复现了明文自定义端点和早期校验报错暴露凭据。新命令现检查显式及实际地址，并在读取任务前注册环境凭据。两项独立复验通过。已有文件禁止覆盖，发现凭据混入证据时阻止写入。
- 恢复验收脚本现对 Python 和 CLI 分别执行 14 次模拟请求。旧工作流仍按单入口计数。已分别核验两组及合计 28 次，继续要求真实模型调用和实际联网均为零。
- 复核调用量随论文变化。自定义服务须支持所选结构化输出、上下文长度和输出长度。独立首读的生成设置可能与研究预设不同。回放只能验证实现一致性，无法预测实时服务的答复和成本。

## 4. 测试证据

- Windows、Python 3.13，在仓库根目录用 `PYTHONPATH=src` 执行 `python -B -X utf8 -m pytest -q -rs`。首轮 4,912 项通过，3 项受本机链接权限限制跳过，9 项检测到运行中修改源码。比对冻结清单，变更精确落在 `cli.py` 与 `quality_cli.py`。冻结后执行 `python -B -X utf8 -m pytest -q -rs tests/test_provider_review_integration.py tests/test_quality_cli.py`，27 项全部通过。保留原始一致性检查。新增 Python 入口两项测试通过。
- 本机离线构建 wheel 和 sdist，分开新建环境安装并执行 `pip check`、`niceextract --version`、`niceextract demo`、`niceextract quality --check` 及合成回放。两个环境的质量 API 和 CLI 各经 10 次模拟 HTTP 回答，逐行核对引文与待审状态。安装后的 D2、恢复、分析检查分别经 3、28、128 次模拟请求。核对分发件与安装内容，196 个 Python 文件和 28 个资源与发布树一致。
- 私有离线回放仅比较质量模式的请求和结果。除引擎版本标记外均与存档一致。未调用真实模型，未重新评估线上性能。GitHub 跨平台全量验证以工作流结果为准。
- 检查变更路径、敏感信息、源包内容与 `git diff --check`。测试用本机 TLS 夹具为既有合成材料。

## 5. 人工复核入口

- [命令入口与输出保护](https://github.com/CharlieKyan/NiceExtract/blob/8c756725b303b8898e551de7dbaf932ece42749a/src/niceextract/quality_cli.py#L51) 检查文件保留、异常清理和部分结果。
- [质量入口](https://github.com/CharlieKyan/NiceExtract/blob/8c756725b303b8898e551de7dbaf932ece42749a/src/niceextract/bridge.py#L167) 核对六项检查和调用预算。
- [独立复查与恢复](https://github.com/CharlieKyan/NiceExtract/blob/8c756725b303b8898e551de7dbaf932ece42749a/src/niceextract/observation_draft.py#L99) 核对复查顺序与证据模式。
- [原文坐标](https://github.com/CharlieKyan/NiceExtract/blob/8c756725b303b8898e551de7dbaf932ece42749a/src/niceextract/bridge.py#L83) 检查引文、对象和行状态。
- [发布作业](https://github.com/CharlieKyan/NiceExtract/blob/8c756725b303b8898e551de7dbaf932ece42749a/.github/workflows/ci.yml#L394) 核对标签限定、测试依赖、附件和校验清单。

## 6. 审阅结论

- 必须修复的两处新入口问题和一处工作流计数差异已处理，未发现其他本地阻断项。
- 可选优化为补充不同服务的实时适配验证，需另外限定数据和预算。
- 当前可接受的范围为带原文证据、保留复核状态的单篇质量抽取。实际发布须核对矩阵结果、远端标签和可下载附件。
