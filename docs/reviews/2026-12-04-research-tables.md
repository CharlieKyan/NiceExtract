# 科研主表与有依据的定性补读

2026-12-04。基准为已发布 dev68 的 `5a0c4b5c900f3e36037fe0b874fd02853e955116`，审查对象为本地候选版本 0.1.0.dev69 的代码提交 `e44b7163c74c815edea88e3249f04925ccebed3f`。开发从独立的干净基准开始。摘要与索引随后单独提交。实现者完成自查，另由独立审阅者用构造的反例检查代码和安装包，并逐项将交付内容与来源核对。

## 1. 变更概览

| 文件 | 修改职责 |
| --- | --- |
| `src/attestextract/row_task.py`、`pipeline.py`、`dataset.py` | 将列任务的正常入口接到研究表，支持显式选择正式表。为没有命名主体列的任务选择由原文支持的对象列。 |
| `src/attestextract/dataset_research.py`、`dataset_formal.py`、`dataset_organization.py` | 从严格投影和同一原文建立研究表。保留直接对象、工况、来源与复核前状态，通过原账本重新投影。 |
| `src/attestextract/dataset_research_fit.py`、`dataset_research_table.py`、`dataset_research_use.py`、`dataset_research_context.py` | 分别验证字段口径、表格中主体及数值与单位表头的物理对应、模拟结果用途以及当前场景的原文出处。 |
| `src/attestextract/dataset_io.py`、`dataset_hierarchy.py` | 对齐用户表格的数值、统计量、用途、备注与证据，按实际展示的直接对象或所属对象查询。 |
| `src/attestextract/dataset_owner_reading.py`、`jev_evidence_questions.py`、`jev_review.py` | 为有争议的直接对象提供带原文限定的可选项，区分归属与字段适用性，约束本地复核对研究表的改动。 |
| `src/attestextract/models.py`、`prompting.py`、`row_relations.py`、`table_routes.py` | 提示模型保留具实际出处的读数与陈述，把模拟输出、模型输入和实测区分开。 |
| `src/attestextract/automatic_execution.py`、`execution.py`、`format_recovery.py` | 记录提问协议版本，避免把旧回答错误当成新任务的命中，保留旧检查点的恢复边界。 |
| `src/attestextract/dataset_statement_review.py`、`dataset_supplement.py`、`dataset_reading_review.py`、`cli.py` | 按显式累计调用预算补读候选语句，输出与原文绑定的补读清单，合并时验证和检查重复。 |
| `tests/test_column_task.py`、`test_jev_evidence_review.py`、`test_simple_task_prompts.py`、`test_research_projection.py`、`test_research_scenario_context.py`、`test_research_statements.py` | 检查列任务、复核范围、请求协议、数值／字段／对象的对应，以及同句多个陈述的归属。 |
| `README.md`、`README.zh-CN.md`、`CHANGELOG.md`、`docs/dataset-assembly.md` | 说明新入口、展示列、版本变化和预算边界。 |
| `src/attestextract/__init__.py`、`pyproject.toml` | 运行时和发行包一致标示 dev69。 |

代码提交共 38 个文件。按 Git 相对基准计，文档 4 文件 +18/−3，配置 1 文件 +1/−1，业务 27 文件 +1618/−79，测试 6 文件 +409/−5。本次另外维护本页及摘要索引。

## 2. 核心行为

列任务默认生成科研主表。每个被保留的属性都能回指原文或表格坐标。旧运行保存的组表方式仍可重放。直接对象可以自成一行，具名上级可以用于关联检索。读数的条件、单位、统计量和计算复用同格可查。若字段限定更细，可随值提示口径。遇到用途明确不合或相对差无法填绝对值时，备注保留原文读数。

本地复核可对已展示的对象和字段提出异议。只确认一个已知包含关系时，保留部件自身的行。有预算的定性补读接收模型从原句提出的增补，再核查原文、比较方向、工况和重复。用户可以把已保存的答复交给新的组表逻辑重算。

## 3. 审查中发现的问题

逐条核对时发现过聚合表头单位串列、模拟读数遗漏条件、比较差值进入绝对值列、把从属关系写成上级本身的属性、及核验后再次移动直接对象等问题。已加入针对机制的合成用例，并在实际输出重新确认。完整测试另发现旧精简查询输入可不提供观测编号，科研备注的查找已兼容缺号输入。

独立选段仍有一个复合句的第二个定性结果没被提出，复核亦无法凭空生成这个事实。表格或程序测试通过，不能代替源文覆盖率检查。

## 4. 测试、安装与真实调用

- 业务及测试快照共有 490 个文件，清单 SHA-256 为 `4662e2a28f30abe84bdfee38213b5f9df8d70134201bef256b8f2bde8c60adb9`。在隔离目录执行 `python -m pytest -q` 得到 3373 通过、1 跳过（384 秒）。跳过项依赖 Windows 创建符号链接的权限。离线回放和模拟 HTTP 在此处按软件测试统计。
- 最后清理五处文件尾空行，逐文件核对后以候选代码构建（`python -m build --no-isolation`）。在全新环境安装 wheel，运行 `pip check`、CLI 示例和 SDK 合成抽取，并经 CLI 重新组表、查询、零调用补读。wheel 及 sdist 的 SHA-256 分别为 `e18718e11d2762c397d06f233279cc75bbf4b26ba772bc0f95ba0096c2c93db1` 与 `a05cdfa0ef4aa7849c4fc018caef70f14b17cd9820db21698ede4b17d01d1095`。wheel 内 151 个 Git 来源文件全部与 Git 内容一致；sdist 内 484 个 Git 来源文件中，历史未改文档 `docs/pdf-input.md` 使用工作区 CRLF 换行，另 483 个完全一致。逐项检查包成员、改动文件及凭据标记，历史 TLS 合成测试使用的 PEM 已核对用途。对应构建早于本审查摘要的文档提交。
- 四份授权输入均完成真实全文抽取。全文和补充归属共 187 次可追踪 POST，186 个完整回答。另经批准的 3 次定性补读全部收到答复，合计 189 个成功响应。更早的三次补读尝试缺少可核实的服务端结果。成功响应共报告 2,210,148 tokens。账单金额未核实。一次归属请求的结果未知，输出保留归属核查未完成状态。
- 真实回答重新组表、真实本地模型推理、同指纹缓存以及离线合成案例分别核算。两套主表均找回 94/94 项点名读数。先读原文另列的 6 项中，有 4 项进入属性格，1 项在同一行备注中妥善保留，1 项遗漏。最终字段抽查两份均为 31/31，其中数值 9/9、定性 22/22。这四篇已用于调试。本轮没有第二个领域的真实在线样本；跨领域行为由不同字段的合成材料验证。

## 5. 五个审阅入口

下列仓库内链接指向候选源码，固定提交定位可通过本地 Git 查询。

- [src/attestextract/dataset_research.py 第 455 行](../../src/attestextract/dataset_research.py#L455)。核对直接对象、仅备注的记录以及上级关联，避免把部件性质算作整体性质。 固定定位为 `e44b7163c74c:src/attestextract/dataset_research.py:455`。
- [src/attestextract/dataset_research_table.py 第 67 行](../../src/attestextract/dataset_research_table.py#L67)。核对合并格所属行、表头及单位，尤其是连续表头下的读数。 固定定位为 `e44b7163c74c:src/attestextract/dataset_research_table.py:67`。
- [src/attestextract/dataset_statement_review.py 第 118 行](../../src/attestextract/dataset_statement_review.py#L118)。核对单句多个结论、比较对象、否定和条件，区分提议与实际交付。 固定定位为 `e44b7163c74c:src/attestextract/dataset_statement_review.py:118`。
- [src/attestextract/jev_review.py 第 101 行](../../src/attestextract/jev_review.py#L101)。核对有异议时的重新归属以及保留已知上级关联的情形。 固定定位为 `e44b7163c74c:src/attestextract/jev_review.py:101`。
- [src/attestextract/dataset.py 第 375 行](../../src/attestextract/dataset.py#L375)。核对按上级、直接对象和条件查询时的值、限定和重复计数。 固定定位为 `e44b7163c74c:src/attestextract/dataset.py:375`。

## 6. 交付结论

候选包可安装并供科研人员检查单元格与原文。已知数值回归通过。另选原文事实找回 5/6（83.3%），低于本轮提出的 90% 标准，复合句内多个独立定性结果的漏抽仍需改进。版本作为本地候选提交，未打发布标签，未向远端推送，GitHub CI 未触发。真实原文、原始答复、运行记录和研究结果只保存在私有工作区。
