# 分块、调用预算与恢复

## 连接中断时怎样恢复

先看 `diagnostics/http/` 里的传输记录。连接没建好和回答只收到一部分，处理方式不同。

| 情况 | 程序的行为 |
| --- | --- |
| TCP 或 TLS 握手临时中断，有证据确认模型请求还没发出 | 在首次运行或恢复命令中加 `--retry-unsent`，项目 JSON 可设 `options.retry_unsent` 为 `true`。连接探测和正式连接合用一次额外重连，不增加模型生成额度。证书校验失败、权限错误和无法确定发送阶段时不启用这次重连。 |
| 已收到 HTTP 响应头，回答中途断开 | 即使串行执行，普通恢复也会保留这笔占用并跳过该块。其余可读块可继续。状态码 200 不能证明回答完整。 |
| 已知模型因长度停止 | 继续按原有细分规则和深度限制处理。不要使用下面的丢失回答替换选项。 |

建议使用内置 HTTP 适配器、`--max-attempts 1`、`--retry-unsent` 和新的持久化输出目录。开启后，串行执行也会在请求前保存未确认状态。确认未发出的临时连接失败可在后续恢复中继续。未开启的旧串行模式仍允许手动恢复没有收到响应头的正文超时，服务端可能已计费。多次 HTTP 尝试配置沿用原正式请求重试限制。Python 可向内置适配器传 `retry_unsent=True`。

请在原运行时就开启在途保护。升级或恢复时才开启，无法补写旧串行断点没有记录的发送状态。

### 核对和补读中断时怎样续跑

从 dev7 起，使用 `--retry-unsent` 时，归属核对遇到一次临时建连失败可以继续处理下一组。上一个请求可能已提交时，只跳过这个请求。连续发生传输故障后，会在下一组前分别等待约 1 秒、2 秒。收到回答后，连续失败次数清零。核对或补读阶段连续 3 次传输失败时，该阶段暂停，保留已完成结果。核对暂停后，后面的补读只回放已有记录。密钥、权限、余额和证书校验错误会直接停止后续派发。没有通过核对的事实仍须满足原有入表要求。

1. 先看 `analysis/analysis.md` 的停止原因和 `passes/passes.json`。出现 `transport_paused` 时等连接恢复，出现 `service_blocked` 时先检查访问权限、账户和证书。
2. 用同一篇原文、任务、模型和端点，在单篇命令中指定 `--resume <上一次运行目录> --retry-unsent --check`，使用新的输出目录。核对计划中 `pending_jobs` 是尚未做完的组数，`unsent_jobs` 列出可恢复的未发送组。这两个数不含结果未知的请求。预检不发模型请求，也不能提前知道后续回答会使补读问题发生哪些变化。
3. 确认计划后，去掉 `--check` 运行。优先使用本次程序给出的单篇续跑命令。首次按项目共用额度时，续跑命令把剩余额度换算为各阶段累计上限，不能同时再加 `--project` 或 `--share-recovery-budget`。每次都从最新的有效断点恢复。不要并行启动同一个断点的多个副本。

核对只接回能证明未发送的临时故障。dev6 记录为未知的探测失败，须同时满足零次模型提交、同一请求的连接记录可核实且无相反证据。旧档丢失证据时继续保留未知状态。不能用首轮的 `--retry-unknown-chunk` 重发核对或补读。即使所有待执行组都完成，仍有未知请求时整篇会继续报告不完整。

这两阶段的预留可在确认未发送后沿用。核对先写新断点，再在旧运行旁独占登记，随后才发请求。补读共用原来的 `ledger.sqlite`，旧失败记录会保留，已转出的记录所占额度改为 0。归属更新使原问题消失时，同一篇、同一服务配置且没有发送历史的新问题可使用这笔空余额。不会把已发、未确认或有回包的预留转给新问题。总预留受原上限约束，生成函数进入次数可以多于预留数，不能据此推算服务端账单。保留历次运行目录、共享账本和 `.niceextract-recovery`，移动或复制到其他父目录会影响本地重复执行保护。

### 首轮抽取的丢失回答

若某个首次提交的回答已丢失，可在原抽取参数上追加下列**一组**参数。示例假定断点已预留 20 次，任务未另行占用字段准备额度。请按实际预留和允许新增的次数填写累计上限，用原模型和原输入，指定全新输出目录。

```text
--resume run-1 --retry-unknown-chunk prose-0003 --max-model-calls 21 --max-attempts 1 --passes 1 --check
--resume run-1 --split-unknown-table table-0002 --max-model-calls 24 --max-attempts 1 --passes 1 --check
```

第一种原样替换一次。第二种先把同一张表分成两个互不重叠的负责范围，每份仍可见原表上下文。若回答确认截断，可在限额内继续细分。至少留两次额度。拆分可以减少每次要输出的读数，也可能增加输入用量。

预检中的 `transport_replacement` 列出块号、原请求摘要和最多新增的抽取请求数。预检不占用替换机会。**去掉 `--check` 可能产生额外费用**，原请求费用无法由本地程序核销。这轮只处理指定目标，复用已核验的缓存，不新发归属核对、格式重生成、覆盖检查或补读请求。其他缺口仍显示在结果中。

仅支持单任务、单个固定内置 HTTP 适配器、可查到原请求和中断记录的首次提交。必须能够校验输入、模型、端点、原请求和缓存。自动选择路由、自定义身份、旧版整篇分析断点和缺少传输凭据的未知请求不能定向替换。Python 在 `extract` 中使用 `retry_unknown_chunk` 或 `split_unknown_table`，并在 `ExecutionOptions` 中指定累计额度。

开始替换前，程序在原运行目录旁的 `.niceextract-recovery` 中独占创建标记。同一原始回执的两种替换互斥，并发运行也只有一个能取得标记。即使替换失败或进程中断，标记也保留。请保留整条历史和标记。把归档复制到其他父目录或机器后，无法依靠该本地标记防止重复计费。

## 同一次运行中处理回答截断

首次抽取时，若允许在同一篇论文的同一份任务内调配调用次数，可加 `--share-recovery-budget`。需要指定 `--table-subject` 和 `--max-model-calls`。项目 JSON 在 `options` 中设置 `"share_recovery_budget": true`。旧命令和未开启的项目继续使用各自独立的上限。下面是一个离线预检示例。

```sh
niceextract extract --input paper.md --task task.json --table-subject "每个受试样品和测点各占一行" --max-model-calls 12 --max-analysis-calls 8 --passes 2 --pass-calls 3 --share-recovery-budget --check
```

这份任务最多用 23 次。假设回答达到输出长度上限，程序把一个块拆小，首轮需要 16 次才能读完。此时归属核对至多用 7 次。如果核对实际用了 6 次，最后还可补读 1 次。若 7 次全部用完，程序直接用已有证据组表。未使用的调用不会自动用完，其他论文的额度也不会转进来。次数相同仍可能有不同的 token 用量和费用。

- 首轮原额度耗尽时，只有被截断细分或已预留的格式重生成挤掉的首次请求，才能按需使用剩余额度。归属核对至少预留原核对上限和单组最大步数中较小的那个数。可选的表格覆盖检查、再次生成和重发结果未知的请求都不能直接借用额度。
- 预检中的 `recovery_budget` 给出总额和阶段边界。查看执行记录中的 `policy_changes` 以及分析结果中的 `budget.recovery`，可核对实际调配。Python 的 `extract` 接受 `recovery_call_limit` 作为合计上限，需同时提供 `table_subject`、设置了 `max_model_calls` 的 `ExecutionOptions`，并为原抽取和核对留足总额。独立调用 `run_extraction_passes` 时用 `additional_call_limit` 限制后续各轮合计次数。
- 使用 `--resume` 时沿用已有断点和已计费次数，不要再加共享开关。总额、最大深度或可拆范围耗尽时仍可能部分交付。分块读完也不代表每个归属判断都已通过。

有持久化诊断和执行记录时，程序收到因长度截断的正文回答，会检查首个 `records` 数组中结构完整的条目。原样逐条核对字段和原文引文，在 `diagnostics/recovery/<请求编号>.json` 中保留可定位的不同条目、原始序号及引文位置。序号从 0 开始，位置为原文 Unicode 字符的左闭右开区间。仅当整段完整条目从头重复至少三轮、周期不超过 32 条时，才报告循环。当前接口一次返回整段回答，程序在收到回答后识别循环，无法提前终止服务端生成。

待核条目不能证明对象、条件和用途均正确。它们不进入成功缓存，不计入已读范围，也不会直接填进主表。原回答和截断状态保留，拆分后正常返回的记录继续按完整流程核验。拒答、工具调用和表格专用输出不走这条正文检查路径。

## 并行抽取多篇论文和多个任务

重复提供 `--input` 或 `--task`，每篇论文运行所有指定任务。正文块、原始表格、重试和已启用的分析共享 `--max-concurrency` 个模型请求位。每项任务的累计调用预算独立计算。批次默认上限为 4。单篇单任务可以显式开启并行，设为 1 可以串行执行。

```text
niceextract extract --input examples/parallel/paper_a.md --input examples/parallel/paper_b.md --task examples/parallel/basin_layers.json --task examples/parallel/grid_parameters.json --model offline --base-url https://example.invalid/v1 --max-concurrency 4 --check
```

Python 入口使用 `extract(text=[doc_a, doc_b], task=[task_a, task_b], max_concurrency=4, output_dir="run")`。返回列表按文档和任务的输入顺序排列，每项包括从零开始的 `document_index` 和 `task_index`、`status`、`result`、`output_dir` 和 `error`。单篇单任务返回一个 `ExtractionResult`。内置的按位置回放保持顺序，自定义并发后端应按请求分别返回答案。并行时，调用者负责关闭自己传入的 HTTP transport，并保证它支持多线程请求。

部分完成时查看相应任务的 `chunk_failures` 和诊断文件。恢复时指定原论文、任务、模型、该项的检查点和新的输出目录。结果未知的在途请求会保留已消耗的预算，等待核对。使用 `python scripts/parallel_acceptance.py` 可用合成文档和本机模拟 HTTP 对照串行和并行结果。

dev33补齐自动表格路线的已知截断细分与恢复：原表按物理行／单元格二分，每个子窗口只负责自己的观测，完整原表仍是共享上下文。父块与子块共同计费、共同受预算限制，旧成功块不重发。详见[表格恢复边界](TABLE_EXTRACTION.md#预算格式错误与恢复)。这不会判断观测的科学含义或把对象标签归并成数据库实体。

以下正文规划机制沿用dev20。当前普通Python模型入口默认启用执行管理。固定后端默认预算为初始块数三倍，自动适配入口为N＋2。表格初始仍为整表，默认只有明确长度截断才启用窗口。正文的最小字符数不阻止短而密集的表格按单元格细分。

dev16 回退了 dev13 的默认一次格式重生成：现在未配置时为 0，显式 `--format-retries 1`
或 profile 1 仍有效。同版本恢复若要继续使用尚未消耗的重生成机会，也须保留显式 1；
CLI 与 profile 均未配置时按 0 执行，并沿用已有 `policy_changes` 记录，不能默默新增调用。

dev15 为特定 JSON 结构错误增加脱敏位置和形状提示，持久化到同一个逐块格式反馈中。
额度规则不变；切换 Responses 协议仍需新运行。dev20 只为可验证的 dev19/v2 内置后端提供迁移，其余历史版本不能绕过指纹检查。
新通道与验收命令见[结构化输出指南](STRUCTURED_OUTPUT.md)。

CLI 默认按任务的输出复杂度规划分块；遇到明确的输出截断时，在统一调用预算内继续细分失败块。已完成的模型回答保存到本地检查点，恢复时无需再次生成，但必须重新校验结构、定位证据并计算候选关联。它不把截断回答中的部分记录当成成功结果，也不实现 Jev 或语义正确性判定。

## 默认行为

| 选项 | 默认值及含义 |
| --- | --- |
| `--chunking adaptive` | 根据字段数、测量证据组、数字语句密度、预计引文长度缩小初始块；`fixed` 只关闭这一步预规划 |
| `--max-chunk-chars 6000` | 初始字符目标；优先完整句子，原子词／公式／表格行可以超过目标 |
| `--max-output-tokens` | 模型预设 8192；`provider` 不发送上限，但不代表无限输出 |
| `--max-model-calls` | 未指定时为 **初始规划块数的 3 倍**，空文档至少设为 1；不是无限重试 |
| `--max-split-depth 3` | 初始块深度为 0；截断后的细分最多深入 3 层；设 0 禁止截断细分 |
| `--format-retries 0` | CLI 与 Python 默认不格式重生成；显式 CLI／profile 设置为 1 才允许每个失败块额外生成一次，也占用统一预算 |
| `--resume PATH` | 选择以前的运行目录、诊断目录或 `execution/checkpoint.json`；输出保存到新的运行目录 |

输出估计是通用启发式，不是服务商 tokenizer。数字语句按每三个密度单位估计一条观测，避免把数值、条件、公式中的每个数字都当成独立记录；同时保留按文本长度估计的下界。当前按输出预算的 70% 规划；服务商模式没有明确请求上限时用 8192 作为规划参考，不将它发送为上限。默认最小细分目标 500 字符，Python 可调整。

初始分块和截断细分共用句子边界：段落内优先完整中英文句子，超长句依次考虑换行、子句、词边界，最后在未受保护的字符边界降级。保护小数、科学计数、常见缩写及可识别的 LaTeX，不改写原始 Unicode、空格或换行；表格仍保留完整行和带来源的重复表头。长原子单元可以超过目标，`chunk_plan.json` 标注 `character_target_exceeded`。`fixed` 关闭复杂度规划，但仍使用句子边界。规则不是完整语言解析器，也不添加跨块语义上下文；长句仍可能拆开，跨块关系仍需单独评估。

程序保留任务字段和原文，不补造 JSON，不静默换模型，也不自动提高单次输出上限。长度截断可触发细分。另有独立的正文格式恢复路径，适用于两次完整回答均经核实存在 JSON 语法错误的情况。网络、鉴权、拒绝和空回答不能借此重发。到达深度、最小块或不可拆表格边界时明确报告未完成状态。

## 最少命令与预检

在仓库根目录配置好本地 `.env` 后：

```powershell
python -m niceextract extract --input src/niceextract/examples/procurement.md --task src/niceextract/examples/procurement.task.json --model-id deepseek:deepseek-flash --env-file .env --check
```

`--check` 显示块数、总调用预算、已预留次数及内置适配器 HTTP 尝试上界，不发请求、不验证密钥或模型效果，也不产生可恢复的抽取检查点。去掉 `--check` 即运行；输出位置沿用 `outputs/<时间-ID>/`。切换到 Qwen 时只改 `--model-id qwen:qwen3.8-27b`；切换模型是新运行，不能复用另一个模型的检查点。

需要自己限定工作量时，例如增加 `--max-model-calls 12`。CLI 显示预算、请求／已复用块、截断细分、失败原因和恢复路径；原文与完整响应在诊断目录，不刷到终端。

## 调用预算的精确定义

预算单位是统一后端的 **`backend.generate()` 调用次数**，包括原始请求、格式再生成、被截断的父块和所有子块。调用前原子保存预留；进程被中断时不退还这次预留，因为无法证明服务商没有处理它。格式重生成在同一恢复链内每块最多一次，预留也在调用前保存：中断或传输失败不会退还重生成额度。第一次格式失败后如果仅因预算不足没能发起重生成，恢复可以接着使用这一次机会，并携带已保存的结构反馈。

内置兼容适配器的 HTTP 重试另由 `max_attempts` 限制。dev24 的模型预设、高级 profile 和直接构造默认均为 1，因此未显式修改时一次生成最多一次 HTTP 尝试；显式设置更大的值仍受错误分类限制，总 HTTP 尝试上界为 `max_model_calls * max_attempts`。自定义适配器必须自行限制内部请求；框架不能约束自定义代码内部的网络操作。预算限制次数，不是金额／总 token 的财务上限。

预算针对所选检查点及其后续恢复链，不是账号级全局账本。不要同时从同一旧检查点启动多个恢复进程；分叉、重开新运行及其他程序的请求均不共享预算。恢复时不指定预算便继承原预算；若已耗尽会立即停止。传入新值是**这条恢复链的总额度**，不是追加次数。例如旧记录已预留 8 次，`--max-model-calls 12` 只允许最多 4 次新生成。小于已预留次数的值会被拒绝。

## 恢复与证据文件

使用相同 input、task、模型配置和规划参数，并增加 `--resume <旧运行目录>`。CLI 默认在旁边创建新输出目录。显式 `--output` 必须另配新的 `--log-dir`，且输出、报告、诊断均不得写入此前运行及恢复历史目录。不要删除旧运行：历史失败响应仍保存在那里，新检查点 `history` 保留路径。

恢复前核对精确原文 hash、任务、引擎兼容修订号、模型／端点、生成参数、规划及上下文设置。v3 允许修改连接超时、TLS 和 HTTP 尝试策略，变更记录在 `transport_changes`；包版本继续保存，纯连接修复不改变引擎修订号。总调用预算和格式重生成开关的变更仍写入 `policy_changes`；已用次数不变。把 0 改成 1 可以使用尚未预留的重生成机会，把 1 改成 0 会阻止待发的重生成。反复切换或增加总预算不能复活已经预留／耗尽的机会，此时明确报 `format_retry_exhausted`。密钥不进入指纹，可以轮换。改变模型、Schema 模式、输出 token 上限、任务或分块策略均需新运行，不能混用旧缓存。源文件名也属于身份。

| 路径（位于 diagnostics 内） | 内容 |
| --- | --- |
| `execution/checkpoint.json` | 带 SHA-256 的块树、状态、预留账本、逐块格式失败／重生成计数与有限反馈、配置指纹、策略变更、历史路径；每次状态变更原子替换 |
| `execution/cache/<chunk>.json` | 已通过 JSON／任务结构检查的统一响应；仍是待证据复核的模型数据 |
| `execution/summary.json` | 初始／当前叶块数、已完成／复用数、预算、已观察统计 |
| `chunks/<chunk>.json` | 原文块及原始 Unicode spans，调用前保存 |
| `responses/<chunk>.txt`、`.meta.json` | 回答、已知用量及结束原因；格式第二次请求使用 `.format-2` |
| `http/`、`validation/`、`error.json` | 已有传输／格式／运行失败诊断 |

恢复先检查**全部**完成缓存的完整性、结束原因与任务结构，再发任何新请求；缓存损坏、缺失、被脱敏改写时明确失败，不默默重发。校验和防止意外损坏，不提供真实性认证；只使用自己可信的运行目录。候选每次重新从原文定位、去重、分级和计算关联，未完成整轮前没有成功的 `result.json`。输出文件写入失败后也可从已完成检查点重新生成报告而不再调用模型。

`response_count`、`request_attempts` 和 `usage` 是恢复链中**已观测**的累计统计，包含能读取元数据的失败回答；`elapsed_seconds` 仅为本轮时间。连接断开／进程中断后的真实服务端用量可能未知，因此不能把这些统计当成完整账单。`calls_reserved` 用来保守控制预算，可能大于已观测响应数。

本版检查点格式为独立版本 3。dev19 的 v2 内置后端运行可限定迁移：旧 manifest、后端元数据、精确旧指纹、块树、缓存摘要、请求及响应契约必须验证通过；缺文件、未知旧版本或无法确认身份的自定义后端明确拒绝。新检查点记录迁移来源，旧目录不变。dev18 及更早运行须用原版本恢复，不能强改版本或摘要。结果仍为 dev19 的 schema 0.4，诊断 schema 仍为 0.3。没有持久化诊断目录的调用只有本轮内存预算，不支持跨进程恢复。

终端与 `execution/summary.json` 显示完成／首次调用通过／格式恢复／细分／复用／失败／待处理块数和调用预算。计数描述模型输出的结构处理过程，不代表事实接受或完整召回。解析失败不会返回空记录继续冒充成功；只有所有必要块处理完成才输出成功结果。

## Python 接口

普通Python模型选择默认启用执行管理；只有旧式后端注入的纯正文调用继续保留不启用执行策略的兼容行为。传入 `ExecutionOptions` 可以明确控制总预算：

```python
from pathlib import Path
from niceextract import ExecutionOptions, extract, load_task
from niceextract.diagnostics import RunTrace

result = extract(
    Path("src/niceextract/examples/procurement.md").read_bytes().decode("utf-8"),
    load_task("src/niceextract/examples/procurement.task.json"),
    model="deepseek:deepseek-flash", env_file=".env",
    execution=ExecutionOptions(max_model_calls=12),
    trace=RunTrace("outputs/python-run-1/diagnostics"),
)
```

恢复时增加 `resume_from="outputs/python-run-1"`，新 trace 使用 `outputs/python-run-2/diagnostics`；其他参数保持一致。自定义适配器还需显式传不含密钥的 `backend_identity` 字符串，绑定模型及所有会影响输出的配置；改变配置就改变该身份。自定义响应应归一化为 `finish_reason="stop"`／`None`，截断为 `"length"` 或抛出 `code="truncated_response"` 的后端错误。

## 不花费模型额度的验收

```powershell
python scripts/execution_smoke.py --output-dir outputs/execution-acceptance
```

使用尚不存在的目标目录；脚本只使用合成文本和 MockTransport，固定演示：父块截断 → 完成 1 个子块 → 预算用尽 → 恢复另外 2 个子块 → 再次恢复新增请求为 0。总计 4 次模拟 HTTP，真实请求 0 次；验证旧文件不变、值为 11／22／33、证据精确回指原文。它验证工程行为，不代表真实模型的召回率或准确率。

格式恢复另有独立验收（目标目录同样必须不存在）：

```powershell
python scripts/format_recovery_smoke.py --output-dir outputs/format-recovery-acceptance
```

固定 5 次模拟 HTTP、0 次真实调用：已完成块复用，格式失败块预算恢复后只重生成一次；连续两次格式失败后，多次恢复并增大预算仍不新增调用，不细分、不输出成功结果。检查完整响应、错误反馈、旧目录哈希和原文证据。


## dev20 连接失败后的恢复

读取超时只停止，不触发格式再生成或截断细分，也不自动重发可能已经执行的 POST。先复制终端完整恢复命令并追加 `--check`，离线确认 `resume.reusable_chunks`、`remaining_chunks`、`remaining_call_budget`；确认后去掉 `--check` 才会请求剩余块。显式旧 profile 的 60 秒不会自动被新默认覆盖，可追加 `--read-timeout 180`。新结果另存，旧运行保持原样。

例如合成验收在16块中完成11块、第12块超时，已预留12次。恢复总额度17只剩5次新生成机会。已超时的一次不退还，因为服务端状态未知；不能把观测到的 token 用量当成完整账单。TLS探测次数、模型 POST 尝试和 `backend.generate` 预留分别记录；预探测失败保守保留预留，但模型POST次数可以为0。

安装后合成验收（新建目标目录，不调用真实服务）：

```powershell
python scripts/transport_recovery_smoke.py --output-dir outputs/transport-recovery-acceptance
```
