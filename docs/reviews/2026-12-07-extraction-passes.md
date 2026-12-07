# 用轮数控制抽取和补读

基准为本轮开始时干净的开发分支 `e1882b5d72206febde26287f1161ab9e79868fe8`。目标为 `v0.1.0.dev70`。审查覆盖命令入口、补读、项目文件、测试和安装包。实现者核对过旧脚本的调用顺序，独立审阅者另外以合成反例检查了数值归属、预算和安装版。真实项目配置、论文、模型原始回答及明细仅保存在私有工作区。

## 1. 文件与职责

代码提交为 `3766fdc4567c836aa28d4015f052bcd3179eae87`。相对基准，7 个业务文件增加 565 行、删除 32 行，3 个测试文件增加 377 行，3 个使用文档增加 34 行，包配置修改一行。本摘要和索引在随后的文档提交中记录。

| 文件 | 用途 |
|---|---|
| `src/attestextract/cli.py` | 在普通抽取、文件夹抽取和本地预检中接入轮数，保留首轮和归属分析的退出状态。 |
| `src/attestextract/extract_project.py` | 解析相对路径和逐篇预算，先验证全部输入，再按配置顺序运行并保存各篇状态。 |
| `src/attestextract/extraction_passes.py` | 保存每轮快照、合并新增观测、处理结束条件，复用已预留的调用。 |
| `src/attestextract/dataset_statement_review.py`、`dataset_discovery.py`、`dataset_supplement.py` | 保留原定性补读请求，增加一般正文的补漏请求、原文位置与完整量值检查，优先把额度留给尚未读过的片段。 |
| `tests/test_cli_passes.py`、`test_extract_project.py`、`test_extraction_passes.py` | 用合成文献验证主表、离线预算、旧版请求复用、错误归属和中断续做。 |
| `pyproject.toml`、`src/attestextract/__init__.py`、`CHANGELOG.md`、`README.zh-CN.md`、`docs/dataset-assembly.md`、本摘要与索引 | 声明版本，说明一次与多次阅读、最终输出位置、项目配置及验收边界。 |

## 2. 用户能看到的变化

原先，用户需要分别抽取、发起定性补读和导出科研主表。现在 `extract --passes 2` 可以串起这些步骤。首轮算第一轮，额外轮次回看原文并合并有出处的发现。选择 `statements` 可以复现旧版定性补读。省略轮数或使用一轮时，普通单篇命令保留原来的输出。指定最终组表配置时，即使补读预算为零，也会生成科研主表。

## 3. 审阅中发现并处理的问题

独立反例显示，同一句内的工况温度可能被填成质量，或将范围、负号、复合单位截短。新增的数值检查要求在同一分句中找齐对应的属性、值和完整单位。并列分句也有独立的主体检查。未能满足这些条件的补读提议不能直接补入属性格。

当每轮额度较小时，已更新的片段可能再次抢占额度。现在优先读取此前未读过的片段。补读回执分别保存首轮抽取、原有归属分析和本轮补读的状态，使早先的缺口在导出最终表后仍然可见。

## 4. 验证范围

- 功能冻结时在独立环境执行 `python -m pytest -q`，3413 项通过，1 项因 Windows 符号链接权限跳过。之后修正了未声明字段类型时预检少算一次字段准备的问题，最终代码另跑 8 个相关测试文件，85 项全部通过。
- 从最终代码构建 wheel 和 sdist，逐项核对包内文件，并在独立环境安装 wheel。`pip check`、安装版入口、合成多轮补读和续跑测试均通过。实际四篇的项目预检退出码为 0，两轮的四篇模型请求上限分别为 31、73、87、51，合计 242 次。此数包含 3 次额外补读额度。
- 代码、测试和归档成员已排查凭据和私有材料。wheel 的 SHA-256 为 `de3cef7ecb053c0e69ffe1ed2b7e334abb07ae600dcdd9eedb6aaa03c61e671c`。写入摘要时 GitHub CI 尚未触发。

四篇历史文献的冻结结果与原先保存的三份在线补读答复再现了原先的三份请求。四份主表 CSV 和四份注释 JSON 均逐字节相同。单独复用本地判定缓存也再现了四份复核主表。此轮真实模型请求为零。原文核对清单中的 94 个数值全部保留，另选六条原文事实中，四条进入相应字段，一条保留为备注，一条遗漏。该指标沿用上轮的样本和定义。

## 5. 人工审查入口

- 项目预检应计入初次解释字段的调用以及每个追加轮次的预算。[项目入口](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev70/src/attestextract/extract_project.py#L102)
- 额外轮次应复用已发送的请求，并单独保留原有任务状态；可从此处检查停止与恢复条件。[多轮执行](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev70/src/attestextract/extraction_passes.py#L57)
- 一个数值要与原文中同一属性、同一分句的完整量和单位相符。[数值核对](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev70/src/attestextract/dataset_discovery.py#L30)
- 旧版定性补读的语句与请求编号应可重现，以便继续使用历史账本。[选择补读原句](https://github.com/CharlieKyan/AttestExtract/blob/v0.1.0.dev70/src/attestextract/dataset_statement_review.py#L112)

## 6. 交付判断

本次按旧脚本等价性验收命令行功能。表格里的数值仍由首轮读取，补读覆盖可分句的正文。跨句归属、图片和复杂公式不在这次补读的验收范围内。新的在线生成可能返回不同的候选。科研质量仍可用独立的原文清单继续衡量，先前定性事实的 90% 目标仍有一个漏项待解决。
