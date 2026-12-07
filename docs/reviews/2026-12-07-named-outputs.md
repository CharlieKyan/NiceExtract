# 按时间、表名和论文标题查找抽取结果

本轮从干净的 `feature/research-main-rows` 工作树开始，基准为 `5a9c2d7856f51fc991474e0b0c1e5eaf80e595f9`。代码提交为 `ed3cd7e133ee8a40b950381afa490fa609dd2975`，发布目标为 `v0.1.0.dev71`。本摘要和审查索引单独提交。实现者核对了普通命令、项目与 SDK 的行为，独立审阅者另用合成样本和深目录重复运行。私有输入、抽取文件、对照标注和本地诊断报告均保存在用户项目中。

## 1. 文件与职责

| 文件 | 本次作用 |
| --- | --- |
| `src/attestextract/output_names.py` | 读取篇首标题，生成可区分的目录名，并定位本次实际产生的 CSV。 |
| `src/attestextract/result_index.py` | 生成可以离线打开的 HTML，转义文章名、表名并保存相对链接。 |
| `src/attestextract/cli.py`、`input_paths.py` | 增加表名选项，将普通文件夹批次、结果清单、PDF 缓存及恢复命令接入新目录布局。 |
| `src/attestextract/extract_project.py` | 支持项目表名和可省略的篇目 ID，将各篇输出纳入同一个索引。 |
| `src/attestextract/parallel_runtime.py`、`pipeline.py` | SDK 文件输入采用同一组目录规则，内存文本继续使用序号。 |
| `src/attestextract/dataset_io.py` | 缩短写入中间快照时的临时目录名，使长篇名下的多轮导出能在 Windows 完成。 |
| `src/attestextract/__init__.py`、`pyproject.toml` | 将运行时和发布包的版本更新至 dev71。 |
| `scripts/mineru_acceptance_benchmark.py` | 在“文章目录／表目录”下查找结果，记录首次交付耗时。 |
| `tests/test_named_outputs.py`、`test_result_index.py`、`test_input_paths.py`、`test_table_entry_cli.py` | 检查默认与显式目录、同名消歧、标题识别、安全链接、预检及多轮输出。 |
| `CHANGELOG.md`、`README.md`、`README.zh-CN.md`、`docs/pdf-input.md` | 说明表名和稳定的结果查找入口。 |

代码提交共 19 个文件。9 个业务文件增加 270 行、删除 49 行，4 个测试文件增加 161 行、删除 2 行，4 个使用文档增加 14 行。另有包配置增加及删除各 1 行，验收脚本增加及删除各 2 行。

## 2. 用户能看到的变化

默认批次目录有本地启动时间、表名和防重名短码。CLI 接受 `--table-name`，项目文件接受 `table_name`。Markdown 开头能识别出一级标题时，目录和清单使用原文篇名。缺少明确标题的 Markdown、PDF 和纯文本使用文件名。项目显式设置的篇目 ID 继续决定其目录名。超长目录会缩短，索引显示完整篇名。

文件夹的 `batch-inputs.json` 与项目的 `project-run.json` 记录每个任务的实际 CSV 路径和状态，旁边的 `index.html` 给出相对链接。多轮任务检查最终目录；其中只有部分主表时链接到 `main.partial.csv`。运行状态与表文件各自展示，使用者可同时判断这篇交付了哪个文件、还有哪些环节需要关注。

## 3. 审阅中发现的问题

独立 Windows 回放曾在第一轮写完后，因补读快照的临时路径过长而失败。缩短内部临时目录并结合父目录长度调整生成的篇名后，同样路径可写出最后一轮的 CSV。另一项反例中，Unicode 表名和篇名拼接后的单个目录超过文件系统的字节限制，现同时考虑 UTF-8 字节数和 Windows 路径长度。

Markdown 标题识别检查开头 16 行、最多 8 KiB。遇到常见章节标题时回退到文件名。未识别的 OCR 排版文字仍可能被误认为标题。缺省路径的长度保护只能在父路径留有可用空间时生效；用户指定的深路径和 ID 仍受文件系统限制。

## 4. 本轮验证

- 在最终 Git 暂存快照运行 `python -m pytest -q -rs`。3,423 项通过，1 项因当前 Windows 账户无法创建符号链接而跳过，耗时 363.17 秒。
- 运行 `python -m build --no-isolation` 生成 wheel 和源码包。从本地 wheel 安装至独立 Windows 环境，核对包版本和文件，执行 `pip check`、CLI 示例、SDK 与多轮离线回放。两个发布包内容核对通过。安装版用合成文章标题生成目录并交付含 22 K 的主表，索引正确打开该表。
- 独立检查覆盖同一秒重跑、两个相同标题、显式输出目录、旧 PDF 缓存、超长标题、HTML 转义和部分主表。合成 Windows 路径回放验证长标题下可打开最终主表。另用已有 Markdown 本地核对 10/10 篇首标题，两份任务配置都能预检全部 10 篇。
- 离线请求回放使用合成内容。真实在线模型调用为 0。命名调整不构成本次重新抽取或测量模型质量的依据。GitHub CI 由推送触发，本摘要写于推送前。

## 5. 人工重点

| 固定版本入口 | 核对内容 |
| --- | --- |
| [读取文章标题](https://github.com/CharlieKyan/AttestExtract/blob/ed3cd7e133ee8a40b950381afa490fa609dd2975/src/attestextract/output_names.py#L17) | 只读取有限的篇首内容，跳过注释和常见章节。 |
| [生成目录名](https://github.com/CharlieKyan/AttestExtract/blob/ed3cd7e133ee8a40b950381afa490fa609dd2975/src/attestextract/output_names.py#L90) | 本地时间、用户表名、重名保护及长度限制。 |
| [文件夹任务](https://github.com/CharlieKyan/AttestExtract/blob/ed3cd7e133ee8a40b950381afa490fa609dd2975/src/attestextract/cli.py#L622) | 每个输入和每张表应对应独立目录，并链接到正确轮次的主表。 |
| [写结果索引](https://github.com/CharlieKyan/AttestExtract/blob/ed3cd7e133ee8a40b950381afa490fa609dd2975/src/attestextract/result_index.py#L10) | 以相对路径链接本批次实际存在的文件，区分部分主表。 |
| [写数据集](https://github.com/CharlieKyan/AttestExtract/blob/ed3cd7e133ee8a40b950381afa490fa609dd2975/src/attestextract/dataset_io.py#L454) | Windows 临时路径缩短后仍以独享临时目录完成写入。 |

## 6. 结论

两个可复现的路径长度问题已经修复。当前可接受。只提供 PDF 或纯文本时，建议用便于识别的文件名。若需从扫描 PDF 读取题名，需要另行评估解析质量和开销。
