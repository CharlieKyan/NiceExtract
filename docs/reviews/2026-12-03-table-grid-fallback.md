# 2026-12-03 批量抽取中的损坏表格

比较基准为本次开始时的 `e82f84f3c27da603c626ccc68cb934f2a4a64cd3`。审查目标为 `v0.1.0.dev65`。实施检出起始干净，本摘要覆盖同一提交中的代码、测试、文档和版本号。个人工程、输入论文、模型返回和运行文件保存在仓库之外。

## 1. 变更文件

下表中包内文件相对于 `src/attestextract/`。同一行的文件承担同一项交付职责。

| 文件 | 职责和原因 |
| --- | --- |
| `document_routing.py`, `planning.py`, `contextual_chunking.py` | 将可识别的损坏表格划为独立原文区间，分块和重分时保留原位置，普通块的相邻上下文避开该区间。 |
| `automatic_execution.py`, `execution.py`, `chunk_dispatch.py` | 对受影响的执行计划更新恢复指纹，独立保留回退请求的失败和未确认状态，继续可执行的块。 |
| `pipeline.py`, `models.py` | 将回退候选写入单独的结果字段，检查表号、页码和原文范围，标记局部请求失败。 |
| `cli.py`, `input_paths.py`, `parallel_runtime.py` | CLI、Python 入口和文件夹清单传递表级异常，保留更严重错误的状态。 |
| `reporting.py`, `diagnostics.py` | 报告指出原文位置和候选位置，运行清单记录需要复核的表。 |
| `verification_sources.py`, `verification.py`, `verification_replay.py` | 查证搜索、阅读和回放使用可用原文区间，在命中和可见引文处执行边界检查。 |
| `analysis.py` | 对含回退区间的新结果拒绝恢复旧版整篇查证，避免以旧证据范围调用模型。 |
| `dataset.py`, `dataset_io.py`, `dataset_snapshot.py` | 组表、从文件重建及冻结证据的入口沿用回退范围，拒绝跨入该范围的普通证据。 |
| `dataset_citation.py`, `dataset_supplement_packs.py` | 引文回查、补读窗口和新发现的数值避开损坏区间。 |
| `dataset_resolution.py`, `dataset_extraction_owner.py`, `dataset_identity.py` | 对象定义、别名、局部语句与归属在连续可用的原文内查找。 |
| `dataset_resolution_table.py`, `dataset_filing.py`, `dataset_measurement_use.py`, `dataset_field_fit.py`, `dataset_shared_settings.py` | 表头路径、归档、数值使用方式、字段匹配和共享条件继承同样的证据边界。 |
| `dataset_source_roles.py`, `dataset_subject_identity.py`, `dataset_subject_rows.py`, `dataset_prose_rows.py` | 主体及其角色、指代和相邻正文的分组避免把损坏区间当作上下文。 |
| `archive.py`, `decision_bundle.py` | 原有纯正文归档和决策包入口同样识别仅含回退表格的结果。 |
| `tests/test_document_routing.py`, `tests/test_table_fallback_planning.py` | 更新原先要求整篇失败的测试并检查前后正文、表号、截断和未闭合情形。 |
| `tests/test_table_fallback_results.py`, `tests/test_table_fallback_evidence.py` | 检查候选位置、局部调用失败、恢复、查证、补读和离线组表。 |
| `tests/test_input_paths.py`, `tests/test_table_entry_cli.py` | 比较 CLI 与 Python 批次的正常项、复核项、失败项和预检。 |
| `tests/test_analysis_entry.py`, `tests/test_analysis_routes.py` | 核实回退调用失败后，正常候选仍能查证和组表，同时出现的失败或中断按严重程度返回。 |
| `scripts/table_entry_smoke.py`, `tests/test_table_entry_smoke.py` | 在安装后的环境运行有正常文献和混合文献的合成批次。 |
| `pyproject.toml`, `__init__.py` | 包元数据与 CLI 使用 `0.1.0.dev65`。 |
| `CHANGELOG.md`, `README.md`, `README.zh-CN.md`, `docs/TABLE_EXTRACTION.md`, `docs/pdf-input.md` | 发布说明、安装方式、表格路由、状态及文件位置。 |
| `docs/reviews/README.md`, `docs/reviews/2026-12-03-table-grid-fallback.md` | 保存版本审查与索引。 |

按 Git 暂存差异统计，业务代码 37 个文件，增 512 行删 140 行。测试和安装验收 10 个文件，增 523 行删 12 行。文档 7 个文件，增 89 行删 10 行。包元数据 1 个文件，增删各 1 行。

## 2. 默认行为

dev64 的自动表格路由要求文内所有表格都有有效单元格。一张不规则表就会让整篇在规划阶段退出。dev65 逐表判断，保留有效表的原始顺序、表号和单元格坐标。损坏表按原始字符分块，回退候选附原文位置和 `needs_review`，并单独保存在 `result.json` 的 `table_fallbacks`。原文缺少闭合标签时，从已知开标签到文末的范围进入复核，之前的正文继续处理。

文件夹批次写出全部 `jobs` 和仅需关注的 `needs_attention`。正常完成且只有表格回退时，单篇抽取返回 3。局部回退请求失败、其余工作部分完成时返回 4，同篇的查证也失败或中断时分别返回 2 或 130。`--check` 可在零抽取调用下列出可能回退的表。坏表回退的候选、别名和数值不会自动写入普通数据行。

## 3. 审查发现

实现者核对了分块的原文覆盖、恢复指纹、结果投影和安装入口。另由独立只读审阅交叉检查路由、执行、报告和组表。审阅复现到单篇回退请求失败会跳过后续正常工作，而全局别名扫描及相邻语句查询可能使用损坏表中的词。针对已发现的路径增加了合成回归。显式人工裁决沿用既有的证据要求。

## 4. 验证证据

| 检查 | 覆盖范围与结果 |
| --- | --- |
| 在项目根目录运行 `python -m pytest -q`，并在允许本机回环连接的环境运行 `python -m pytest -q tests/test_tls_first_local.py` | 冻结代码的全套共 3,257 项。沙箱内 3,251 项通过、3 项目录链接测试跳过、3 项本机 TLS 测试失败。回环环境中该文件的 4 项均通过，合计 3,254 个不同测试通过、3 项跳过。真实抽取服务调用为零。 |
| 在独立环境安装 wheel，运行 `python -I scripts/table_entry_smoke.py --output-dir <新目录>` | Python 3.12.13 在检出目录外加载已安装的 dev65。依赖检查通过。合成批次的两篇文献分别返回 0 和 3，异常清单只含后一篇。整个验收中共 7 次模拟生成，网络和真实模型调用均为零。 |
| 私有原始 PDF 文件夹的本地 `extract --check` | CPU MinerU 3.4.4 用本地权重完成四篇预检。批次异常清单只列一篇，该篇保留八张正常表并列出两张损坏表的原始页码和位置。抽取端点调用为零。 |

本轮不对真实模型解释损坏行列的质量作结论。公开回归使用合成材料。本摘要在推送前编写，各平台的最终状态见目标提交的 GitHub Actions。

## 5. 人工审查入口

- 路由对表号和文本区间的划分。有效表和待审查表应覆盖各自的原文。[document_routing.py 第 108 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev65/src/attestextract/document_routing.py#L108)
- 局部请求失败后正常块的调度与恢复。传输结果未知时需保留既有预留。[pipeline.py 第 633 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev65/src/attestextract/pipeline.py#L633)
- 搜索、窗口和局部归属所用的原文区间。[verification_sources.py 第 29 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev65/src/attestextract/verification_sources.py#L29)
- 批次结果如何挑出需要关注的文献和表格。[input_paths.py 第 72 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev65/src/attestextract/input_paths.py#L72)

## 6. 结论与限制

本轮独立复核所发现的阻断问题均已修正。当前可接受范围是解析器能标出表格区间的输入。未闭合表的尾部可能包含正文，这段会在异常清单中标为边界不明。完全未识别为表格的内容仍按原有正文路径处理。损坏表中的行列归属仍需核对原页。自动重建这些行列需要独立验收，留作可选后续改进。
