# 文字描述的发现与核验

假设任务要求记录设备的信号、价格和与使用有关的限制。原文写着“中午，蓝色设备的信号比红色设备强。蓝色设备更容易维修。”第一句有明确的比较对象、方向和条件。第二句也有用，但维修便利程度没有对应列。两句话可以分别留存，后一句的字段用 `null` 表示。不能把容易维修解释成价格低。

## 先查看计划

命令行与 Python 均可用。下面的两条命令只做预检。第二条要求已有可信的原分段描述运行目录。实际执行需去掉 `--check`，指定模型与连接信息，并使用新的空目录。模型服务会收到原文、任务以及核验所需的候选内容，请先确认数据范围和费用。

~~~powershell
niceextract review-descriptions --input sample.md --task task.json --output-dir runs/discover-check --check
niceextract review-descriptions --input sample.md --task task.json --prior runs/base/document-0001/original/descriptions --batch-size 1 --output-dir runs/review-check --check
~~~

预检返回 0。实际执行将结果写到 `result.json`，返回 3 提醒查看。先查 `status`、`jobs` 和 `plan.prior_status`。若有错误或旧运行不完整，状态为 `partial_execution`。核验请求失败会保留候选，单独送审可减小一个格式错误波及的范围。已识别表格及损坏表格范围列在 `plan.excluded_tables`，另由读表流程处理。只使用自己保存且未经编辑的旧目录，本地一致性检查不能证明文件的来源。

```python
from niceextract.qualitative import review_descriptions

text = "中午，蓝色设备的信号比红色设备强。蓝色设备更容易维修。"
task = {
    "columns": ["设备", "信号", "价格"],
    "prompt_description": "记录各设备的信号比较和价格，保留与使用有关的限制。",
}
preview = review_descriptions(text, task, check=True)
print(preview["plan"]["discovery_calls"])
```

预检不联网。运行时用已配置且获准使用的 `backend=backend` 替换 `check=True`。默认每次核验最多 8 条，可用 `batch_size` 调整。首次发现的数量事前未知，所以只能预估发现请求数。两个环节分开发请求，可以使用同一模型。第二次答复仍可能重复第一次的误判。

- 新阅读按原文连续区间找出文字事实，给出属性、直接对象、原文值、条件和逐字引文。比较还须说明方向及比较对象。可填建议字段，也可留空。纯数值依旧由常规抽取处理，比较中的数值门槛应保留。
- 复核旧结果时，传入 `prior=previous`，其中 `previous` 为相同原文、任务和原分段的 `first_read(..., view="descriptions")` 返回值。已有 dev9 运行目录可用 `initial-plan.json` 和 `result.json` 分别作为 `prior["plan"]` 和 `prior["result"]`。只复核正文 `candidates`。每批提供原文全文，因此请预先核对模型的处理范围和上下文容量。跳过单独的 `table_results`，也不把带表格引用的旧证据当成已核实的文字。
- 核验模型看到任务、原文和待核内容，看不到先前的拟归字段、引文或检查意见。它需要判断原文是否支持整件事，自行寻找证据，再独立选择字段。对象是否指同一个人或物、是否颠倒因果、是否省略限定条件、比较是否反向，都需要理解上下文。

## 如何查看结果

`claims` 中的每条记录保留最初的 `field`、`quotes` 和 `issues`。核验模型自己的字段、理由、证据和检查问题分别在 `review.field`、`review.reason`、`review.quotes` 和 `review.issues`。位置 `spans` 对应原始 Unicode 文本，起点从 0 算起，右端不含。可用 `text[start:end]` 回查。

| 状态 | 解释 |
| --- | --- |
| `pending` | 已发现，等待核验。 |
| `verified` | 核验支持原断言，两次归列一致，未发现确定性问题。仍是候选。 |
| `unassigned` | 原文支持，但核验没有找到合适字段。保留事实和证据。 |
| `reclassify` | 模型建议另一个字段，或为未归列事实建议了字段。保留原字段，新归属还需单独确认。 |
| `rejected` | 核验明确不支持，记录理由和依据。 |
| `needs_review` | 证据、归列或返回格式有问题，或模型无法确定。查看两处 `issues` 及批次错误。 |

程序核对原文位置和字段清单，拦截未知字段、定性描述误投纯数字列、比较缺少方向或对象等情况。每段引文必须在本次展示范围内逐字且唯一匹配。两次证据要指向同一处原文值。同一列下，双方明确写出的属性若有差异也保留待核。旧结果若改写了条件、缺少直接对象、原有检查未通过，核验模型即使同意也不能消除这些问题。严格匹配可能让正确的改写进入待核。

返回漏项、重号、多出编号、格式不合规或被截断时，整批不采信。能识别各条编号但某条证据不合规时，该条单独留核。部分请求失败时先看报告中的 `status`、`jobs` 和错误码，不能把未读区间当成没有事实。待核条目的摘要值用于发现意外变化，不能代替可信的原始运行记录。

这些状态都不会写入主表。评估时把“属性是否归对字段”“证据是否充分”“最终是否正确交付”分开统计。同一事实出现多次要按目标去重，不能用核验通过率代替精确率或召回率。

## 已经核验过一轮，如何只追问疑点

从原始的 `review-descriptions` 运行目录出发。先在本地重建候选和原核验意见，核对原文、任务、阅读范围、编号和回执。预检不发请求。若上次传了 `--prior`，本次仍须传入同一个原分段目录。只使用可信目录，这些一致性检查不能鉴定文件来源。不能把已经追加复核的目录再当成首轮输入。

~~~powershell
niceextract review-descriptions --input sample.md --task task.json --resolve-from runs/review --batch-size 6 --check --output-dir runs/followup-check
~~~

Python 使用 `review_descriptions(text, task, resolve_from=report, check=True)`。查看计划中的 `review_items`、`not_resent`、`reasons` 和首批请求数 `review_calls`。批次格式错误或中途截断时，只将该批拆开，每条各重问一次。`max_review_calls` 包含这种情况下的请求上限。没有要重问的内容时可直接在本地生成报告。

- 已核实、双方均未归列且证据齐全的普通描述不再重问。若两次都选了纯数字列、取值含数字且未标为比较，仍保留在待核清单中，应与数值抽取一起看。这个筛选可能漏掉夹带数字的文字描述。
- 归列不同、证据不全、两次都没归列的比较、纯数字列中的比较或无读数断言且另有可接收文字的字段、模型存疑或上次调用失败时，再向模型提问。原核验使用的文本范围不变，可能是全文。模型会看到候选信息和原始片段编号提示，不接收先前的字段结论或判断理由。它需要自己选择支持这件事的原文段落。
- 程序按编号取回原文，重新核对对象、取值、属性和条件。若两次核验意见冲突，保留双方说法，不能靠多数票通过。单条返回无效、截断、拒答时仍保留记录。若单独重问全部成功，原失败回执中保留 `recovered` 和子请求编号。
- `result.json` 中的 `claims` 保存全部候选。用 `previous_status`、`previous_issues` 查看旧结论，`review` 查看按当前规则复查的旧意见，`resolution` 查看追加意见，`followup_reason` 解释为什么重问。建议改列只给出建议，原列不会被改写。
- `review-groups.json` 把 `needs_review` 和 `reclassify` 的候选按相邻原文集中展示。每组最多 5 条，合组后不跨空行，范围最多 500 字符，间隔最多 50 个字符。无法定位的候选单列。每个 `items` 成员仍有自己的编号和问题，不能整组一次通过。已经核验和当前没有对应列的记录仍可从 `claims` 查阅。只有发现覆盖、候选质量与人工判断量分别改善，才能说整体效果提高。
