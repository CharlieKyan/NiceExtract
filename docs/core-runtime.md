# 从一格功率读懂抽取流程

业务系统传入原始 Markdown 和任务字典，得到可序列化的待复核表格。对接只用 `niceextract_bridge` 导出的 `extract_table`、`ReplayBackend`、`openai_backend` 和 `ExtractionError`。维护算法时从 [bridge.py](../src/niceextract/bridge.py) 开始。完整仓库和开发包共用这里的实现。

## 第一次运行

在已安装本项目开发依赖的仓库根目录执行离线检查。

```sh
python -m pytest -q tests/test_table_bridge.py
```

用下面的代码验证一格。读取原始 UTF-8 字节可避免换行被编辑器或 Python 自动转换。

```python
import json
from pathlib import Path
from niceextract.bridge import ReplayBackend, extract_table

folder = Path("handoff/example")
text = (folder / "input.md").read_bytes().decode("utf-8")
task = json.loads((folder / "task.json").read_bytes())
answers = json.loads((folder / "replay.json").read_bytes())
result = extract_table(text, task, backend=ReplayBackend(answers), max_calls=5)
row = result["rows"][0]
assert row["cells"] == {"功率": "18", "转速": None}
span = row["value_span"]
assert text[span["start"]:span["end"]] == "18"
print(row["evidence"][0]["quote"], row["review"])
```

示例区分了两类输入。任务里的青禾号只用来说明如何排除额定值。正文里的晨星号才产生输出。低速档实测功率 18 W 位于原文区间 `[20, 22)`，包含主语和单位的证据句位于 `[8, 25)`。高速档的转速另起一行。每个区间以 Unicode 码点计，前端可用 `Array.from(text)` 切片。

## 什么时候打开哪个文件

| 看到的现象 | 阅读入口 | 必须保持的判断 |
|---|---|---|
| 任务被拒绝或预算不足 | [bridge.extract_table](../src/niceextract/bridge.py) → [first_read.read_original](../src/niceextract/first_read.py) | 先检查输入和已知首读预算。复核的请求数由提议决定，两阶段共享上限。 |
| 首读漏掉段落或表格行 | [first_read._run_assignments](../src/niceextract/first_read.py) → [chunk_response.parse_chunk_response](../src/niceextract/chunk_response.py) → [ExtractionRun.add](../src/niceextract/extraction_result.py) | 逐段发一次请求，分别记录没有观测、失败和部分解析。未完整返回的文本不能当成成功结果。 |
| 值和证据不对应 | [frozen_reading._freeze](../src/niceextract/frozen_reading.py) | 正文按候选 ID，表格按原始分块与核验后的候选序号。验证标识、内容摘要与原文位置。外部存档要重新校验。 |
| 复核时把对象或字段弄错 | [observation_draft.build_draft](../src/niceextract/observation_draft.py) → [coverage_review._ledger](../src/niceextract/coverage_review.py) | 局部记录、表格关系、复核、证据恢复和补查有先后顺序。台账保存真实列名，模型编号只在协议边界转换。 |
| 前端显示了空列、部分结果或未确认状态 | [bridge._row 与 _result](../src/niceextract/bridge.py) → [TypeScript 契约](../handoff/contract.d.ts) | 一个观测只填一列。任务 `partial` 表示有缺口，`needs_review` 仍需复核。行一律 `pending`，没有候选也不能推断原文没有信息。 |

## 怎样选入口

- 交付流程执行原始分段、直接阅读和 `coverage` 补查。复核会将按原文索引的资料交给模型。仅在授权范围内连接真实服务。演示只读取虚构答复。
- 研究对照入口 [compare_evidence](../src/niceextract/compare_evidence.py) 复用同一套观测逻辑，在输出报告时保留 A0、A1、B、C。只有这里需要理解对照组名。切换 `grounded`、`reconciled` 或章节阅读需使用完整库。
- 通用入口 [extract](../src/niceextract/pipeline.py) 通过 [parallel_inputs](../src/niceextract/parallel_runtime.py) 区分单篇与批量，另外处理恢复和重试。普通抽取中 `columns` 可能触发默认组表，已有 `field_list` 任务保留兼容行为，见[组表说明](dataset-assembly.md)。`describe_rows` 给出行定义建议，不承诺 `extract` 一定输出数据表。
- 默认说明与用户手填相同文案用 `description_source` 区分。历史存档没有这个标记，完全相同且没有分行规则的旧文案仍需确认。常规任务不新增序列化字段。

## 交付与回归

在仓库根目录执行 `python scripts/build_bridge.py team.zip`，目标文件须尚不存在。解压后进入包根目录，在新环境运行 `python -m pip install .` 和 `python demo.py`。示例需要 5 次离线回放并输出 2 行。构建时从 [安装元数据](../pyproject.toml) 填入版本，核对源码版本，生成文件校验清单。

[构建脚本](../scripts/build_bridge.py) 从 `bridge.py` 递归跟踪包内导入，包含函数内延迟导入。它按名称排除研究入口及批处理入口，两处仅供完整库使用的研究钩子在交付包内明确拒绝调用。变更这些边界时，请同时检查 [交付测试](../tests/test_table_bridge.py) 和生成的 ZIP。只在仓库修改源码，避免解压目录成为另一套实现。

| 变更 | 优先运行的合成测试 |
|---|---|
| 分段与请求 | [test_first_pass_runtime.py](../tests/test_first_pass_runtime.py) |
| 字段编码和补查 | [test_coverage_field_identity.py](../tests/test_coverage_field_identity.py) |
| 引文与记录身份 | [test_frozen_identity.py](../tests/test_frozen_identity.py) |
| 公开输入、错误与交付闭包 | [test_table_bridge.py](../tests/test_table_bridge.py) |
