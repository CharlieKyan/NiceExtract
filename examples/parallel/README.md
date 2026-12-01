# 两篇合成文献、两张目标表

在已安装 AttestExtract 的环境中，从源码仓库根目录运行

```powershell
python scripts/parallel_acceptance.py --delay 0.4
```

脚本使用两篇虚构文献、两份任务配置及本机模拟 HTTP 服务。每篇含两段正文和两张原始网格表。
脚本分别以 1 和 8 的并发上限运行同一个 `extract()`，比较候选、原文引文和请求数，
并从服务端请求的实测起止时间检查多篇文献、同篇目标表、正文块、原始表格之间的重叠。
调大 `--delay` 可以模拟响应更慢的服务。实测耗时包括本机的网络适配、解析和写盘。

输出保存在控制台打印的目录，默认位于当前工作目录的 `outputs/` 下。
`--output-dir` 可以指定一个尚未创建的目录。
`parallel_acceptance.json` 记录耗时、并发峰值、重叠请求及完整时间线。
主对照的串行、并行各发 16 次请求。若主计时时间线没有出现某类重叠，脚本会为该类型运行一个仅含两次请求的独立场景。
该场景的本机服务收到两次请求后才返回响应，同时到达的请求构成证据。附加请求数保存在 `extra_requests`，
独立场景的时间线保存在 `focused_checks`。主计时只统计原始的 16 次请求。各次运行也单独保存 `http_timeline.json`。
`serial/` 和 `parallel/` 保存按文献、目标任务归档的框架原始产物。
`paper_a/grid_parameters.csv` 和 `paper_b/grid_parameters.csv` 各有六列

| 字段 | 含义 |
| --- | --- |
| grid_parameter_unique_id | 输出记录主键，每篇文献从 GRID-001 起按原文顺序编号 |
| grid_parameter_basin_name | 网格所在盆地 |
| grid_parameter_block_name | 网格所在区块 |
| grid_type | 网格类型或局部加密方案 |
| grid_dimensions | 三个方向的划分规格或网格尺寸，保留原文表述 |
| grid_count | 文献明确报告的网格总数或分方向数量 |

示例的两套网格位于同一盆地和区块，分别保留。原始抽取中主键留空；
示例脚本在写出 CSV 时给每条独立记录分配编号，因此生成的主键没有论文引文。
