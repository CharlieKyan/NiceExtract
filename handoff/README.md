# NiceExtract @VERSION@ · 表格抽取接入指南

一次调用处理一篇 Markdown 或纯文本和一张目标表。返回可直接转为 JSON 的 Python 字典。**每行一条观测，所有结果都要人工确认。** 后端负责 PDF 解析、任务队列、授权和保存，前端负责展示、核对和确认。

| 开发任务 | 从这里开始 |
|---|---|
| 后端接入 | [离线入口](demo.py) · [任务配置](example/task.json) · [待抽原文](example/input.md) |
| 前端联调 | [完整返回值](example/expected.json) · [TypeScript 接口](contract.d.ts) |

## 1　先运行一个离线示例

在解压后的本目录运行。使用 Python 3.11 及以上版本的新虚拟环境。首次安装需能访问依赖源或本地依赖缓存。

```sh
python -m pip install .
python demo.py
```

脚本读取 [预设模型答复](example/replay.json)，执行实际抽取和复核流程，逐项比较预期 JSON，匹配后打印结果。无需密钥，运行时不联网。应看到 `mode = replay`、`status = needs_review`、`calls = 5` 和两行草稿。

| 对象 | 档位 | 功率 | 转速 | 单位 |
|---|---|---:|---:|---|
| 晨星号 | 低速档 | 18 | — | W |
| 晨星号 | 高速档 | — | 720 | rpm |

两行的对象相同，档位不同。空格在 JSON 中是 `null`。不要按对象名合并两行。回放只适用于这份固定输入，换原文或任务时使用真实模型。源文件用 UTF-8 和 LF 换行，编辑器自动转换换行也会改变位置和摘要。

### 怎样核对第一格

打开 `expected.json` 的第一行。`cells["功率"]` 是字符串 `"18"`，`cells["转速"]` 是 `null`。在传入的原文中，`text[20:22]` 取出 `18`，`text[8:25]` 取出包含设备名、档位和单位的整句。第二行属于高速档，不能用来补第一行。

## 2　把表单转成任务

业务系统给 `extract_table(text, task, backend=..., max_calls=...)` 传入原文字符串和已解析的任务对象。保留表头、分隔行、空格、换行和脚注。不要传路径、PDF 字节或渲染后的网页。需要从原文跳转到 PDF 时，由解析层保存字符与页码的映射。

1. 在 `prompt_description` 写明收集对象、分行条件、排除项和单位处理规则。
2. 将全部目标列按显示顺序放进 `field_list`。列名是唯一键，值是非空的字段说明。可用 `field_types` 声明列的 `kind`。数字、范围和前导零在结果里都保留为字符串。
3. 有易混淆的口径时，在 `examples` 中提供短文 `text` 和标注数组 `extractions`。每条标注写一个已声明的 `field`、字符串 `value` 和从该示例逐字摘录的 `quote`。可选 `entity`、`unit`、`conditions`。若某项依据在另一句，用 `quotes.conditions` 等分项引文指明。没有示例可以省略整个数组。

示例中的青禾号用来说明应取实测功率 12 W，排除额定功率 30 W。真正要抽的是 [input.md](example/input.md) 中的晨星号。把示例作为任务的一部分传入即可，别拼到待抽正文里。`replay.json` 仅用于离线演示，无需让用户填写。

## 3　后端连接模型

以下代码从同一目录运行，**会向模型服务发送原文、字段说明和示例，可能产生费用**。仅在授权范围内使用。把密钥放在后端环境变量。服务地址、模型和调用上限由后端配置，禁止由浏览器指定。示例沿用历史 DeepSeek 配置，部署前核对账号可用模型。

```python
import json
import os
from pathlib import Path
from niceextract_bridge import ExtractionError, extract_table, openai_backend

text = Path("example/input.md").read_bytes().decode("utf-8")
task = json.loads(Path("example/task.json").read_bytes())
try:
    backend = openai_backend(
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        api_key=os.environ["DEEPSEEK_API_KEY"],
        provider_options={"thinking": {"type": "disabled"}},
    )
    result = extract_table(text, task, backend=backend, max_calls=20)
except ExtractionError as exc:
    print(exc.stage, exc.code)
    raise
print(json.dumps(result, ensure_ascii=False))
```

- 其他 OpenAI 兼容服务请替换 HTTPS API 根地址、模型和对应密钥，去掉 DeepSeek 专用的 `provider_options`。例如根地址以 `/v1` 结尾时，程序自动拼接 `/chat/completions`。需要支持非流式 JSON Object、`max_tokens` 和复核阶段的 `temperature=0`。每次首读和复核分别申请最多 16,384 和 32,768 个输出 token，按 128,000 token 上下文估算。不同服务的限制和效果可能不同。
- 这是同步函数。长文请在后端工作进程运行，每篇、每张目标表单独调用。一次抽取可产生多次模型请求。正整数 `max_calls` 限制两阶段合计调用次数，省略时不设次数上限。首读已排定的请求超过上限时，发送前直接返回 `first_read/call_limit`。复核请求数取决于模型答复，达到上限后返回 `review/call_limit`，之前的调用可能已计费。示例的 20 只供短文联调。该上限不代表费用上限。调用中断或达到上限，先核对已发生的请求再决定是否重跑。
- 只用 `niceextract_bridge` 导出的接口。模型配置单独传给后端，不要写进任务、前端代码或日志。结果含原文引文，按文献权限管理。

## 4　前端展示和复核

按 [contract.d.ts](contract.d.ts) 对接。可直接使用 [expected.json](example/expected.json) 作为联调数据。

| 字段 | 展示及处理 |
|---|---|
| `columns`、`rows[].cells` | 按列序渲染。每行的 `field` 是本次命中的列，值为 `cells[field]`。其余列留空，不填零，不用同名行补齐。 |
| `subject`、`unit`、`conditions` | 展示对象、单位、条件。`occasion` 和 `scope` 可提供场次、适用范围。缺失时为 `null`。条件可能是模型概括，需回到原文确认。 |
| `id`、`review` | 行号仅在当次结果内使用。业务层用任务和运行编号区分不同批次。行初始状态为 `pending`。保存人工修改时保留原值和引用。 |
| `measurement_id` | 可选。标签与读数已经明确配对，且同表同对象只有一个仍在输出的父记录时，指向该记录的 `id`。展示时可联查父记录的条件和依据。跨次导出不能按此编号拼接。 |
| `value_span`、`evidence[]` | 前者定位原始读数，后者是该格的全部关联片段。`roles` 标明依据，例如 `entity`、`value`、`unit`、`headers`、`context`。表格片段可带表编号和从零开始的行列号。保留所有片段，支持查看上下文。引文可定位仍需复核对应对象与含义。 |
| `source_sha256` | 对传入字符串的 UTF-8 字节求摘要。高亮前确认原文版本一致。偏移按 Unicode 码点从 0 计数，含起点、不含终点。 |
| `mode`、`calls` | `replay` 为固定答复，`live` 为真实服务适配器。次数统计包含复核，不能据此计算账单。 |

浏览器遇到表情等字符时，直接对 JS 字符串调用 `slice` 会按 UTF-16 计数。可先转换为码点数组，再按原文位置取出证据。对齐失败时显示提示，禁止猜位置。原文和模型返回值应作为文本渲染。

```js
const chars = Array.from(text)
const ref = result.rows[0]?.evidence[0]
if (ref && chars.slice(ref.start, ref.end).join("") === ref.quote) {
  preview.textContent = ref.quote
}
```

## 5　任务状态与异常

- `needs_review` 表示流程已返回草稿。即使 `rows` 为空，也只说明没有形成候选。查看 `review.uncertain_chunks`、`table_fallbacks` 和 `withheld_first_read`，分别表示首读有疑问的片段数、回退处理的表数、未保留的首读事实数。它们不能当成错误率。
- `partial` 表示部分处理异常。展示“结果不完整”，保留可核查行，查看 `review.first_read` 和 `review.problems`。遇到 `incomplete_heading_review` 时，请复核表头和数值的对应关系。漏答、重复、额外分组以及未能引用本组表头均会触发提示。不要标为全文成功。
- 失败时捕获 `ExtractionError` 的 `stage` 和 `code`。输入与配置问题如 `invalid_task`、`invalid_connection` 先检查配置。权限、额度或长度问题如 `authentication_error`、`call_limit`、`context_overflow` 先修正对应限制。`timeout`、`invalid_response` 可能已发生请求。异常不应转换成空表或自动整篇重试。缺少环境变量时示例会先触发 Python `KeyError`，请在服务启动时检查。
- 服务端保存人工复核状态。只将确认后的记录提供给正式数据表。原文证据、原始草稿与人工修改分开存放。

### 错误排查

- `input/invalid_unicode` 表示原文包含无法编码为 UTF-8 的字符，请回到解析层检查字符解码。
- 离线回放使用默认的 `flat-v1`。旧的 `native-v1` 在调用前返回 `setup/unsupported_protocol`。
- `invalid_task` 先检查字段、说明和示例引文。`adapter_error` 请检查后端适配器，`internal_error` 请保留阶段、版本和任务编号，交维护者排查。禁止将原始服务报错、密钥和论文内容带入前端错误提示。

## 6　维护者从哪里开始

| 想了解的内容 | 阅读位置 |
|---|---|
| 两阶段总预算、错误码、逐行 JSON | [bridge.py](src/niceextract_bridge/_core/bridge.py) 的 `extract_table`、`_row`、`_result` |
| 怎样分段和发送单次请求 | [first_read.py](src/niceextract_bridge/_core/first_read.py) 的 `read_original` 和 `_read_assignment` |
| 观测怎样关联原始引文 | [frozen_reading.py](src/niceextract_bridge/_core/frozen_reading.py) 的 `_freeze` |
| 怎样复核和补查 | [observation_draft.py](src/niceextract_bridge/_core/observation_draft.py) 的 `build_draft` 和 `review_rows` |

核心版本为 `@VERSION@`。默认走 `coverage`。只支持 `niceextract_bridge` 导出的四项接口。`_core` 随源码提供，供排查和维护。批处理、断点恢复与 PDF 解析不在这个包内。文件校验值见 [SHA256SUMS](SHA256SUMS)，许可见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。

试验时可给 `extract_table` 增加 `refinements=("types", "conditions", "links", "members", "rescue", "events", "interpret")`。
指定非空修订会切换到 `reconciled`，增加模型请求，仍受同一 `max_calls` 限制。旧任务已指定的
`field_types` 随任务传入。依次复核条件、读数标签和成员，恢复首读引文，核对活动与字段。
最后一步可换成 `roles`，直接检查原字段。显式关联也可通过 `measurement_id` 指向本次输出中的主行。
dev23 还可以把最后一步换为 `align`，先对照原文说明再核实这一格。换为 `purpose` 时先读用户字段定义，
同次任务的各批复核共用逐列要求。上述四种方式只能选一种。`resolve` 只能与 `roles` 配合。
试验批处理可附加 `batch_coverage`，也可用 `focus_events` 代替 `events`。两者都会改变模型请求，
可能影响参与对象、场次和条件归属。请独立核对输出。无参数时继续使用原有交付方式。
参数冲突会在首读前返回 `input/invalid_refinements`。试验输出仍须复核，完整决策台账请用主包的研究接口。
