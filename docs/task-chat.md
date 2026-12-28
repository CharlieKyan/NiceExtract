# 只给字段，先看清每行会记录什么

每个任务使用一个单独的目录，后续换一批文章时继续用它。任务对话默认在本地运行，不打开论文，也不调用模型。

## 首次使用

~~~console
niceextract task-chat --fields 设备名称 温度 压力 --output-dir tasks
~~~

先核对字段、每行代表的对象、分行规则和两行模拟数据。模拟数据只展示格式，不会用作抽取示例或证据。默认要求保留原值和单位，缺失留空，不同对象、实验或测量条件分行。如果多个列名都可能标识对象，先输入其中一个列名。只有属性列时，按原文中的对象归属，不强制增加一列。

可以直接输入一段话替换任务说明，也可以逐项修改。每次修改后都会再次展示完整要求。

| 你可以输入 | 会发生什么 |
| --- | --- |
| 只记录设备稳定运行时的读数 | 替换整段任务说明，保留其他单独设置 |
| 主体 设备名称 | 指定哪个字段用于识别对象 |
| 分行 同一设备不同日期单独记录 | 修改分行要求 |
| 收录 主设备和备份设备 | 指定收录范围 |
| 排除 未投入使用的设备 | 指定排除范围 |
| 补充 保留型号中的连字符 | 设置补充要求 |
| 确认 | 保存可供抽取的任务 |
| 取消 | 退出，保留此前版本 |

默认使用固定问答。自由文本会写入任务说明，不会被自动解释为更换主体列等结构调整。要改主体请用“主体 列名”。没有主体列时，分行要求会随抽取说明发送，后续组表仍按既有原文归属规则执行。

## 让模型根据字段含义提问

仅在希望启用模型时，给第一条命令加上 `--model-id 模型名`。可以一并指定 `--env-file 配置文件路径`、`--base-url 接口地址` 和 `--api-key-env 密钥变量名`。这会向所选服务发送一次请求，可能计费。只发送字段名称、字段含义和用户的任务说明，不附带论文、标注样例或其他文档。

模型按重要性提出最多三个问题。例如，看到“设备名称”和“温度”，它可能会问“同一台设备在不同日期的温度是否分开记录”。每题可以输入“采用”接受建议，输入自己的答案修改，或者回车跳过。建议不能增删字段。最后核对整份草案并输入“确认”，任务才会保存。连接失败、回答不完整或格式错误时会中止，不会自动重试。直接复用、只改列顺序和提交确认码都不再发起请求。

Python 可以传 `model=` 选择模型，或者传 `backend=` 使用已有的单次请求后端。非交互模式会把建议列在 `preview.optional_questions`。如要采用建议，用对应的命令行选项修改任务并去掉模型连接参数，再离线查看新草案。直接确认原草案将跳过建议。

## 复用与修改

确认后，首个版本位于 `tasks/v0001/task.json`，同目录的 `confirmation.json` 保存确认信息。后续抽取命令直接使用 `--task tasks/v0001/task.json`。完整说明的已有任务可以继续走原入口。想用对话检查已有列任务时，使用 `niceextract task-chat --task old.json --output-dir tasks`。自定义 `record_types` 任务沿用原入口。

再次给出同样的字段会复用最近确认的版本，保留原字段含义、类型及用户示例。只调整列顺序时，无需再次确认，程序会按新顺序保存一个版本。旧文件不变，请使用返回的 `task_path`。如果需要模型预判字段类型，请先用原始任务运行 `task-chat`，再对确认版本运行 `prepare-task`。要在原有要求上修改，运行下面的命令。

~~~console
niceextract task-chat --edit --output-dir tasks
~~~

修改主体、分行、范围等要求后，先查看与上一版的差异再确认。更换任务主题时请换目录，避免沿用无关要求。

## 在脚本里确认

~~~console
niceextract task-chat --fields 设备名称 温度 --output-dir tasks --non-interactive
~~~

首次运行返回 `pending` 和草案，退出码为 2。草案仅输出到终端，不会创建可用于抽取的文件。若返回问题，补上 `--subject 设备名称` 等答案后再查看草案。可用 `--description`、`--split-by`、`--include`、`--exclude` 和 `--instructions` 给出其他要求。

人工查看草案后，用相同字段和选项重新运行，把 `--non-interactive` 换成 `--confirm 确认码`，其中确认码取自 `confirmation_token`。草案或上一版变化后，旧码失效。保存或复用成功返回 0，取消返回 1。终端默认开启对话，管道输入可显式选 `--interactive`。

~~~python
from niceextract.task_chat import prepare_task_chat

fields = ["设备名称", "温度"]
result = prepare_task_chat(fields, "tasks")
print(result)
if result["status"] == "pending" and "confirmation_token" in result:
    if input("已核对以上草案，输入确认保存。") == "确认":
        result = prepare_task_chat(fields, "tasks", confirm=result["confirmation_token"])
if result["status"] in ("confirmed", "reused"):
    print(result["task_path"])
~~~

Python 也可以传入 `interactive=True` 启用同样的问答，或用 `task=` 传入现有列任务。确认码用于识别要保存的草案，不提供身份认证。任务文件会保留用户原有的字段定义和标注示例，请按输入内容的保密级别保存。
