# 2026-12-03 观测、行主体和本地复核

基准为任务开始时的 `27eff4f3362249eb3b0e33b99ddc6c6757c33dcf`，对应 dev65。实施检出起始干净。目标为开发版本 `v0.1.0.dev66`，覆盖同一修改中的代码、测试、示例脚本和说明。其他检出中的既有工作及私有验收材料均保存在此提交之外。

## 变更文件

下表中的模块名相对于 `src/attestextract/`。

| 文件 | 职责与改动原因 |
| --- | --- |
| `models.py`、`task_input.py`、`row_task.py`、`__init__.py` | 按用户的列序接收任务与可选行定义，离线确定主体、上下文和属性。缺少主体列或身份解释冲突时给出可修改的字段。兼容旧任务快照。 |
| `pipeline.py`、`parallel_runtime.py`、`cli.py` | 单篇与批次在付费请求之前校验任务。每批每任务确定一次行定义。普通抽取、预检、复核和恢复均使用同一选择。 |
| `dataset.py`、`dataset_organization.py`、`dataset_formal.py` | 先保留全部观测，再从具有依据的目标属性成行。不同测量范围独立。每次重新组表可恢复冻结的观测和先前布局。 |
| `dataset_resolution_table.py`、`dataset_formal_routes.py` | 检查格内确有当前原值及行列表头。逐格记录原文位置、原文关系或本地复核作业。 |
| `dataset_io.py`、`dataset_hierarchy.py` | 保存可恢复的行定义、正式主表、逐格注释与明细。查询按最终采用的对象和关系检索，导出仍保留原始候选。 |
| `jev_evidence_questions.py`、`jev_evidence_review.py`、`jev_review.py` | 逐疑点找证据和候选、运行本地选择题并保存回执。直接对象不明时，先核对象再处理与该答案相符的归档问题。 |
| `tests/test_column_task.py`、`tests/test_formal_rows.py`、`tests/test_jev_evidence_review.py` | 用合成任务覆盖入口、恢复、单位与数值、重复、缺失、冲突、两级对象、共享范围和题目依赖。 |
| `scripts/formal_question_smoke.py`、`MANIFEST.in` | 源码包包含可离线查看、也可在真实本地权重下比较的七组合成案例。 |
| `pyproject.toml`、中英文 README、`CHANGELOG.md`、`docs/dataset-assembly.md`、本摘要和摘要索引 | 包版本、最小示例、运行开关、产物含义、兼容范围和验收记录。 |

## 关键行为与独立审阅

实现者检查了公开包内容、恢复路径和审计导出。分别负责组表和复核的审阅者交叉只读检查了对方的代码，另用合成例复查入口。发现并修正以下可以重现的问题。

- 表格的原文位置正确仍可能指向另一个数值。校验现在同时核对值格内容和引用位置，损坏的网格保留待核。编号相当接近的两个对象也有单独的反例。
- 对象登记中有一个名称不足以证明该名称是原句的主体。局部原名、明确别名定义或可检查的指代是入表依据。一个测量对象归到上级时保留两者。
- 当某一道题有两个可能的直接对象时，两个答案现在各有自己的后续问题。归档回执与所选对象和实际作业号绑定。证据不足的回答使该分支停止。
- 一份无效行定义曾触发多余 PDF 转换。批次里所有任务均未通过预检时，现在返回各项错误并跳过转换。
- 旧复核曾用“是否已同行”跳过某些问题。独立构造的两个测点和局部属性反例证实，这会跳过拆行或共享范围疑点。最终派题根据身份证据、出处与范围决定。原先锁定的文献对照与后验重放分别留存。

## 核验入口

- 列清单、主体候选和批次复用的入口。[row_task.py 第 66 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev66/src/attestextract/row_task.py#L66)
- 原文核对、去重、属性与范围的正式组表入口。[dataset_formal.py 第 387 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev66/src/attestextract/dataset_formal.py#L387)
- 候选选择、退出选项、上下游问题与材料上限。[jev_evidence_questions.py 第 338 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev66/src/attestextract/jev_evidence_questions.py#L338)
- 实际选项顺序、候选依赖、缓存和建议的使用权限。[jev_evidence_review.py 第 18 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev66/src/attestextract/jev_evidence_review.py#L18)
- 每个导出格子的来源路线和作业编号。[dataset_formal_routes.py 第 8 行](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev66/src/attestextract/dataset_formal_routes.py#L8)

## 验证与使用范围

公开回归仅含合成资料。合成问法实测覆盖七组情况，每组正反两种选项顺序。十二次模型选择中十次符合预期，另有两次缺少可归属对象，由程序在推理前拦下。探头读数题在两种顺序下都误判，显示出单独依赖选项换序的一致性会高估正确率。

私有验收独立比较已存观测的重放、真实端点的新抽取及本地模型判断。实测包含源内正确对象没有进入候选、正确候选仍被退回、正确数值挂在泛称对象上，以及比值被误判为其他字段。正式主表的召回在部分任务较低。历史任务仍可通过原布局恢复。当前可接受的范围是证据记录、正式组表开发入口和研究者逐项复核。五类判断均仅供建议。科学事实自动确认仍待独立验证。本次没有对未标注的整篇论文给出准确率结论。

| 本轮检查 | 结果 |
| --- | --- |
| 锁定源码后在 Windows、Python 3.13 运行 `python -m pytest -q` | 3,285 项通过，1 项跳过。较早的尝试遇到本机回环端口受限与并行编辑触发源码指纹保护。最终整套测试使用同一检出。 |
| 构建与安装 | wheel 安装于独立环境。在检出之外以 `python -I` 核对版本、派题修订、普通抽取、主表、下属对象查询及冻结回放。`pip check` 通过。已有表格入口安装验收使用模拟后端，7 次合成生成。 |
| 真实抽取与本地权重 | 在线启动 24 个任务，17 个完成首轮抽取。另对 21 份可读旧归档做冻结回放。本地 Intern-Decision-4B 的回执与在线抽取分开计数。45 个数据集的主表证据、主体、属性和观测去向检查通过。 |
| 发布检查 | 提交前检查文件清单、私有路径、密钥模式及 `git diff --cached --check`。固定版本提交及平台运行状态由 GitHub 记录。[GitHub Actions](https://github.com/CharlieKyan/NiceExtract/actions) |

相对 dev65，包内代码增加 1,487 行、删除 40 行，测试与合成验收脚本增加 682 行，打包配置增加 2 行、删除 1 行。六份说明及索引文件合计增加 122 行、删除 2 行。
