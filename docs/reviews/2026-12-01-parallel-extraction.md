# dev63 统一入口与三层并行

审阅目标为 `v0.1.0.dev63`。原开发目录起点为 `c8d49a45371e3c2e0eb2e25166fa9f7d755e55fd`，其中已有跨版本的未提交改动。独立开发分支从公开的 dev49 恢复必要的 dev62 源码与回归材料，形成前置提交 `c7b9ea54621aed8d6150dc7636d1207593e1cd71`。dev63 功能差异仅与该前置提交比较。保留原开发目录的索引和既有改动。

前置提交经过单独的内容审查。105 个运行时 Python 文件及其余 28 个包内文件与已验证 dev62 wheel 内容一致（统一换行后）；28 个示例与 dev49 相同。新增测试和脚本使用合成材料。三份本地 TLS 测试在允许本机回环的环境中补验。前置版本合计 3171 个不同测试通过、3 个跳过。

## 文件与行为

| 文件（同组共用目录前缀） | 职责与改动原因 |
|---|---|
| `src/attestextract/parallel_runtime.py`、`chunk_dispatch.py` | 前者在一次调用中分配请求位并滚动安排论文。后者在获得位置后才推进一个块，协调器写预算和检查点，模型线程处理请求。 |
| 同目录的 `__init__.py`、`pipeline.py`、`cli.py`、`models.py` | 统一入口接收多篇、多任务；稳定归并返回顺序、公开失败范围并沿用原有输出。 |
| `errors.py`、`execution.py`、`automatic_execution.py`、`automatic_provenance.py` | 校验在途预留、确认未发送和成功来源，恢复时区分可处理项与结果未知项。 |
| `analysis.py`、`field_planning.py`、`verification.py` | 原先启用的分析、字段准备与核验共享同一次调用的并发额度。 |
| `backends.py`、`diagnostics.py`、`reporting.py` | 并发 HTTP 诊断按请求隔离；事件与文件写入有序；可读报告标出未完成块。 |
| `dataset.py`、`dataset_io.py` | 数据集和离线重建保留未覆盖范围，避免不完整结果被当作完整表。 |
| `tests/test_parallel_runtime.py`、`test_parallel_chunks.py`、`test_parallel_cli.py` | 检验并发上限、公平性、恢复、故障隔离、旧用法和证据归属。 |
| `examples/parallel/` 内的两篇合成论文、两份任务和说明；`scripts/parallel_acceptance.py` | 用同一输入比较串行和并行，记录每笔模拟 HTTP 请求的实测起止时间和输出。 |
| `pyproject.toml`、`MANIFEST.in`、`CHANGELOG.md`、`docs/EXECUTION.md`、本摘要和索引 | 版本、源码包、命令及验收说明。 |

## 独立审阅与验收重点

1. [按论文和任务分配请求位](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev63/src/attestextract/parallel_runtime.py#L196)。先为启动中的论文和目标表分配第一轮机会，首个工作返回后共用全部空位。已对队列、中断、等待线程及滚动补入论文做独立审阅。
2. [取得请求位后才推进块](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev63/src/attestextract/chunk_dispatch.py#L51)。6 个抽取块等待 2 个工作位时，检查点只出现 2 笔预留。正文、原始表格和定向补读遵守这项规则；单独启用的文档分析沿用原有保守恢复语义。
3. [预算回归测试](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev63/tests/test_parallel_chunks.py#L223)。区分连接尚未建立与读取响应时断线；后者不自动重发。自动路由的一块失败后，成功块的模型来源仍能通过校验。取消后排队请求能退出。
4. [验收计时](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev63/scripts/parallel_acceptance.py#L160)。合成网格表按文献内原文顺序在示例导出时分配 GRID 主键，原始抽取保持引文来源。相同候选、原文位置、请求数及重叠时间线分别比较。如某种重叠未出现在主计时窗口，脚本会单独用两次模拟请求验证，另列其调用数。

以上问题经过实现者自查及独立只读审阅。真实模型效果、实际提供商的限流和生产环境用时不在本地验收数据中。内置按位置回放的适配器顺序消费答案，自定义并发适配器需能按请求独立返回结果。

## 安装包实测

在独立虚拟环境离线安装 wheel，`pip check` 通过，107 个包内 Python 模块与发布源码一致。运行 `python scripts/parallel_acceptance.py --delay 0.4`，本机模拟端点收到串行 16 次、并行 16 次请求，服务端峰值分别为 1 和 8。包含解析和写盘的实测时间分别为 20.716 秒和 5.105 秒，节省 15.610 秒（75.4%，4.06 倍）。主对照已观察到全部四种重叠，无补充请求。串行和并行的记录、编号及引文对照一致。真实商业端点调用为零。

最终发布源码的全量 pytest 共 3201 项通过、1 项跳过（Windows 账户不能创建符号链接）。该结果包括本机 HTTP/TLS、模拟 HTTP 和离线回放。并行专项三个测试文件共 28 项通过。发布前实施者自查及独立只读审阅完成，未发现待修复的阻断问题。远程 CI 的结果由相应提交的 GitHub Actions 单独记录。

相对已核验的 dev62 前置提交，业务源码 18 个文件，增加 786 行、删除 74 行；测试 3 个文件，增加 562 行。验收脚本及合成输入增加 331 行，文档 5 个文件增加 95 行，打包配置增加 3 行、删除 1 行。
