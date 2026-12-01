# dev64 文件夹与 PDF 输入审查

实现提交 `f1f202b93147047d55342c490e2effeb253eb613`，基准为 dev63 的 `eadefbdc89960b028068cd57b9de72f8cb11d717`。本文在后续文档提交中归档。原工作区 HEAD 为 `c8d49a4`，开始时有 71 个已跟踪文件的未提交改动和一批未跟踪文件。交付差异在 dev63 的独立检出中检查。原工作区的历史文档差异、私有输入、模型权重及运行产物均在提交范围以外。

## 文件与接口

| 文件 | 改动 |
|---|---|
| `src/attestextract/input_paths.py`、`parallel_runtime.py` | 发现文件、跳过同名 Markdown 和运行目录，写批次清单。在原多任务调度上增加一条有界的文档准备队列。 |
| `src/attestextract/pipeline.py`、`cli.py` | 提供 Python 文件路径与 CLI 目录入口，传递解析选项、失败原因和已有检查点，共用已准备好的文档。 |
| `src/attestextract/mineru_input.py` | 选择本地 MinerU 3.4.4 环境，隔离配置，验证源文件、转换页数、模型和产物，完整写入后才发布结果目录。 |
| `src/attestextract/pdf_evidence.py`、`structure.py`、`models.py` | 用原始 Markdown、阅读顺序内容清单和物理页数据交叉对齐，生成可查询的页码区间。 |
| `src/attestextract/reporting.py`、`archive.py` | 报告显示已定位的页码，归档检查文档与抽取结果的 PDF 来源是否一致。 |
| `tests/test_input_paths.py`、`test_mineru_input.py`、`test_pdf_page_evidence.py` | 覆盖输入选择、流水调度、错误隔离、恢复、缓存完整性、离线模式及重复或跨页证据。 |
| `scripts/mineru_acceptance_fixture.py`、`mineru_acceptance_score.py`、`mineru_acceptance_benchmark.py` | 在本地生成两篇合成 PDF 和独立预期，比较原始转换质量并测量等待时间和占用。 |
| `pyproject.toml`、`src/attestextract/__init__.py`、`MANIFEST.in` | 设置版本、可选依赖及源码包验收脚本。补充全新环境实际需要的 OCR 依赖 six。 |
| `README.md`、`README.zh-CN.md`、`CHANGELOG.md`、`docs/pdf-input.md` | 文件夹与 PDF 用法、安装、证据边界及中文双栏限制。 |

实现提交的改动规模为业务源码 +827/−39 行，测试 +356 行，验收脚本 +319 行，文档 +44/−4 行，打包配置 +4/−1 行。审查来源为实现者自查及独立只读审阅。

## 人工核对入口

1. 直接点名 Markdown 优先采用该文件。扫描目录则跳过同一目录、同主文件名 PDF 对应的 Markdown。[输入发现](https://github.com/CharlieKyan/NiceExtract/blob/f1f202b93147047d55342c490e2effeb253eb613/src/attestextract/input_paths.py#L29)
2. 每篇只提交一次转换，多个任务共用结果；即使抽取并发为 1，下一篇仍可预先转换。每项在稳定的文档与任务位置返回。[批次调度](https://github.com/CharlieKyan/NiceExtract/blob/f1f202b93147047d55342c490e2effeb253eb613/src/attestextract/parallel_runtime.py#L196)
3. 恢复时验证匹配的模型、配置、源 PDF 和产物哈希，仅复制已验证的文件。真实离线检查允许本机进程通信，阻止外部传输。[转换与缓存](https://github.com/CharlieKyan/NiceExtract/blob/f1f202b93147047d55342c490e2effeb253eb613/src/attestextract/mineru_input.py#L244)
4. 合并后的跨页表只有继承的表首页时，不能给表中每个值填该页。引句仍指向原始转换文本。[PDF 页码绑定](https://github.com/CharlieKyan/NiceExtract/blob/f1f202b93147047d55342c490e2effeb253eb613/src/attestextract/pdf_evidence.py#L96)

## 验证

- 在基于 dev63 的交付检出执行 `python -m pytest -q`，全套 3218 项通过、1 项跳过；最后补充的恢复和缓存用例随三个输入与证据测试文件另跑，20 项全部通过。两组计数包含重叠。首次全套运行暴露了已有输出保护的报错顺序回归，修复后复跑全套通过。
- Python 3.13 基础 wheel 在独立环境通过依赖检查和离线 demo，环境中没有安装 MinerU。Windows Python 3.11.14、3.12.13 的独立环境安装带 `[pdf]` 的 wheel，分别通过依赖检查和真实合成扫描件的本地 CLI `extract --check`。纯 CPU 和加速后端均完成预检。全新安装曾因上游 OCR 模块缺少 six 失败，增加可选依赖后复验成功。
- 本地真实 MinerU 转换使用两篇合成文献、共三页，包含合并表头、跨页续表、同值异列、负指数、中文双栏和模糊扫描。CPU `pipeline/auto` 通过 12/12；RTX 5070 Ti Laptop GPU 的 `hybrid-engine/high/auto` 通过 11/12。两者的表格行列、数值及扫描件检查均通过。GPU 双栏读序交错。强制 OCR 仍为 11/12；强制文本模式为 9/12。该例显式选择 CPU 后读序正确。
- 额外的非空离线回放从实际扫描件抽取 `14.75 mg`，返回结果、重载结果和报告均定位到 PDF 第 1 页。全套测试含模拟 HTTP 与本机回环测试。本轮未调用真实 LLM 端点。

| 环境与调度 | 首个结果（秒） | 总耗时（秒） | 进程树峰值 RSS（MiB） | 设备显存峰值增量（MiB） |
|---|---:|---:|---:|---:|
| CPU，整批转完再抽取 | 45.92 | 46.86 | 2300 | 0 |
| CPU，转换与抽取重叠 | 24.50 | 40.75 | 2308 | 0 |
| GPU，整批转完再抽取 | 56.64 | 57.56 | 3391 | 8743 |
| GPU，转换与抽取重叠 | 30.97 | 52.28 | 3423 | 8743 |

每项仅测一次，下游为每次等待 1 秒的合成空响应。两种调度在同一解析后端生成的 Markdown 字节一致。RSS 为采样的进程树合计，可能包含共享页；GPU 数字是整卡相对起始占用的增量。

## 结论

已修复并复查的事项包括首次下载后的缓存发现、部分模型缓存补全、Windows 离线进程通信、缓存文件复制范围、显式多输入的失败隔离，以及递归误扫运行产物。已知质量缺口为上述 GPU 双栏读序；该检查仍报告失败。文档已提供逐篇指定 CPU 的用法。可选的后续验证是扩大不同版式与扫描质量的评估集。以上公开记录仅含合成材料结论。
