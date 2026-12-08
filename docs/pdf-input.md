# PDF 与文件夹输入

在 Windows 上使用 Python 3.11 或 3.12。源码检出可用 `python -m pip install ".[pdf]"`。发布标签对应的一条安装命令如下。

```powershell
python -m pip install "niceextract[pdf] @ git+https://github.com/CharlieKyan/NiceExtract.git@v0.1.0a5"
```

已有 MinerU 3.4.4 环境时，可通过 `mineru_executable` 或 `--mineru-executable` 指向那个环境中的 `mineru` 可执行文件。默认使用 CPU `pipeline`，即使机器带有兼容 GPU。用代表性论文比较质量和耗时后，可用 `pdf_backend="hybrid-engine"` 或 `--pdf-backend hybrid-engine` 显式启用 GPU 高精度解析。普通解析可以下载模型。离线机器应预先用所选环境的 `mineru-models-download -m all` 准备模型并配置本地模型目录。`--check` 只使用本地模型，缺少依赖或权重时会说明原因。

```python
from niceextract import extract

jobs = extract(input_path="papers/", task=task, backend=backend,
               output_dir="runs/experiment-01")
```

```powershell
niceextract extract --input papers/ --task task.json --model offline --base-url https://example.invalid/v1 --output-dir runs/experiment-01 --check
```

- 支持 PDF、UTF-8 TXT 和 Markdown。单文件单任务返回一个结果。文件夹即使只有一篇也返回任务列表，按输入文件相对路径和任务顺序排列。已有的模型选择、字段定义和调用预算参数继续适用。自定义后端使用持久化执行时需提供 `backend_identity`。
- 默认扫描当前层。`recursive=True` 和 `--recursive` 显式纳入子目录。同目录、同主文件名的 PDF 优先于 Markdown，直接指定 Markdown 即可使用人工校订稿。批次输出的 `batch-inputs.json` 列出入选、跳过的文件和各项结果。未给文件夹指定输出目录时，程序在其父目录的 `outputs` 下新建运行目录。
- `pdf_backend` / `--pdf-backend` 默认 `pipeline`；兼容值 `auto` 也使用 CPU。`ocr_language` / `--ocr-language` 默认 `ch`，可按论文语言调整。`pdf_method` / `--pdf-method` 默认 `auto`，遇到损坏的文字层可显式选 `ocr`。图像描述关闭。
- 每个批次一次只解析一篇 PDF，解析下一篇时可以同时抽取已准备好的论文。`max_concurrency` 控制抽取模型请求。解析错误会记录在相应文件上，其他论文继续。恢复已有抽取检查点时，使用原 PDF 和单个任务指定 `--resume`，新结果写入新的输出目录。
- 每篇 PDF 的 `source/` 保存原始 Markdown、`content_list.json`、`middle.json` 和校验清单。批次内的多个任务共用此目录。证据字符位置指向精确解码的 Markdown。报告在能定位时显示从 1 起算的 PDF 文件页码。Python 可用 `result.pdf_source.page_for(start, end)` 按已定位的引文区间查页，返回 `None` 表示证据不足。

## 批量处理坏表

框架逐表检查网格。有效表格保留原表号和单元格证据。网格损坏的表按原文读取，候选保存在该任务的 `result.json` 的 `table_fallbacks` 中，供复核。正文和有效表的结果继续组表。如果 HTML 表格缺少闭合标签，程序保留表格之前的正文，把从开标签到文末的区间标为边界不明，交给复核。结构与原文校验不一致仍会报告错误。

批量运行完成后打开 `batch-inputs.json`。其中 `jobs` 列出全部任务，`needs_attention` 只列需要关注的任务，可按表号、页码（若能定位）和原因回到原 PDF。单篇抽取仅因坏表回退需要复核时，CLI 返回 3。预算耗尽、解析失败或模型请求失败时，仍应查看对应任务的具体错误。运行前使用 `--check` 可预览回退范围，无需调用抽取模型。

## 找到每篇文章的主表

对文件夹运行 `niceextract extract --input papers --task conditions.task.json --table-name "实验工况" --passes 2` 后，终端会显示结果位置。默认批次目录的形式为 `outputs/YYYY-MM-DD_HH-MM-SS__实验工况__短码/`。打开目录中的 `index.html`，按文章名找到论文，点开对应的 CSV。页面会注明部分主表及各任务运行状态。多轮抽取链接到最后一轮交付的表。

未指定表名时，命令行使用任务文件名，如 `conditions.task.json` 会显示为 `conditions`。项目 JSON 可用 `table_name` 命名整张表。项目为某篇指定了 `id` 时沿用该目录名，省略时使用文章名。程序会从 Markdown 的开头读取明确的一级标题，找不到标题时沿用输入文件名。PDF 和纯文本也沿用文件名。过长的目录名会缩短，索引仍显示完整名称。同一秒重跑会得到不同目录。历史结果仍可按原路径打开；使用显式输出目录时，请以终端给出的路径为准。

## 适用范围

抽取范围包括正文、可解析的表格和图注中明确写出的数据。曲线高度、柱高、散点位置和颜色编码的数值不在抽取范围内，程序不生成“需看图”标记。公式、OCR 和阅读顺序可能出现识别错误。页码只帮助找到原页，不能证明数值、单位或行列归属正确。

本次合成双栏论文中，加速后端按左右行交错输出段落。依赖段落先后关系时可针对该篇指定 `--pdf-backend pipeline`，并核对原页。这一设置在该样例上恢复了先左栏、后右栏的顺序。
