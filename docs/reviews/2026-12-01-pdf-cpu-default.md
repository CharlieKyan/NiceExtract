# dev64 默认 CPU 解析

本次变更基于干净的 dev64 候选提交 `1dc3cf5c19e6142b2284f9abe84c7a03aac5fe69`，目标为 `v0.1.0.dev64`。原开发目录已有的未提交改动在交付差异之外。此前的 [PDF 输入验收](2026-12-01-mineru-input.md) 包含独立的两后端对照和已知的 GPU 双栏读序差异。

## 改动与依据

| 文件 | 行为和理由 |
|---|---|
| `src/attestextract/pipeline.py`、`parallel_runtime.py`、`input_paths.py`、`cli.py` | 单文件、文件夹和命令行缺省均传入 `pipeline`。文件夹保持单路转换和下游抽取重叠。 |
| `src/attestextract/mineru_input.py` | 选择后端时不再按显存自动升级。历史选项 `auto` 对应 CPU，显式 `hybrid-engine` 对应高精度加速后端。独立解释器仍校验 MinerU 版本。 |
| `tests/test_input_paths.py`、`tests/test_mineru_input.py` | 检查文件夹转交的实际后端、CLI 默认与显式值，并核对 CPU 子进程环境和最终解析清单。 |
| `CHANGELOG.md`、`docs/pdf-input.md`、本记录与索引 | 说明新的默认值、GPU 选择方法及实测范围。 |

独立只读审阅检查了公开签名、CLI 转发、单篇处理与批次调度、转换器、恢复时后端匹配和文档。实际后端参与缓存校验，GPU 历史转换不能当作 CPU 结果复用。业务代码 +12/−22 行，测试 +24/−2 行；使用说明与变更日志 +4/−2 行，另归档本记录并更新索引。

## 验收

- 在 CUDA 可见的 RTX 5070 Ti Laptop 12 GiB 环境，把两篇合成 PDF 的目录直接传给 `extract(input_path=...)`，未提供后端或设备覆盖。真实 MinerU 3.4.4 重新转换了两篇共三页，两个清单均记录 `pipeline` 和 `reused=false`。两项抽取作业完成，人工预设的 12 项解析检查全部通过，包括中文双栏顺序、重复数值的表格归属、公式及扫描件页码。
- 这次运行首篇结果 29.50 秒，总耗时 49.33 秒。下游为每次固定延迟一秒的离线回放。计时仅代表这一次合成批次。本次未调用真实 LLM 端点。
- 输入、转换、证据和并行 CLI 专项共 30 项通过。Windows Python 3.11.14 与 3.12.13 的独立 PDF 环境均安装从源码分发包构建的 wheel，依赖检查与已安装 Python 入口默认值核对通过。
- 最终候选完整回归使用 `python -m pytest -q`，3224 项通过、1 项跳过。安装后的 Python 3.12 CLI 未指定后端对同一目录执行离线 `--check`，两项成功、两个来源清单均为 CPU `pipeline`，预检记录为零外部请求。

## 人工复核重点与结论

1. [默认值与用户参数](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev64/src/attestextract/cli.py#L131) 同时覆盖 CLI 和 Python，GPU 单独选择。
2. [解析配置与复用](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev64/src/attestextract/mineru_input.py#L118) 清单记录实际后端，OCR 方法 `auto` 仍独立控制文字识别。
3. [批次调度](https://github.com/CharlieKyan/NiceExtract/blob/v0.1.0.dev64/src/attestextract/parallel_runtime.py#L196) 按篇转换并允许抽取同时进行。

当前默认路径的验收通过。显式选择 GPU 时仍需在代表性论文上核对版式质量，尤其是中文双栏。未来可扩大长篇和重扫描样例的测量范围。
