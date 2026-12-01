# dev64 安装包 CI 校验

本次从已发布标签 `v0.1.0.dev64` 对应的 `77f0048` 开始，在同一发布分支追加 CI 修正。发布检出起始无未提交改动。此记录与索引随工作流一并提交。

## 失败原因与复核入口

- GitHub 上 Ubuntu 的两个 Python 版本均完成离线测试，在 wheel 安装后的用户入口冒烟验收中报告断言失败。原工作流对全部模拟模型请求的预期为 3。[首次 CI](https://github.com/CharlieKyan/NiceExtract/actions/runs/46587577205) · [旧断言](https://github.com/CharlieKyan/NiceExtract/blob/77f00489276ac1b5b288b2d7cf1aa7e73b506b76/.github/workflows/ci.yml#L286)
- 已发布的测试脚本分别统计规划和抽取请求。Python 入口、命令行入口和故障演练各触发一对，合计 6 次。项目已有测试同时检查总数和两类请求各自的次数。[脚本计数](https://github.com/CharlieKyan/NiceExtract/blob/77f00489276ac1b5b288b2d7cf1aa7e73b506b76/scripts/user_entry_smoke.py#L123) · [已有测试](https://github.com/CharlieKyan/NiceExtract/blob/77f00489276ac1b5b288b2d7cf1aa7e73b506b76/tests/test_user_entry_smoke.py#L16)
- Windows 3.13 作业在核对 wheel 导入来源时遇到同一目录的长短路径差异。工作流现在先取得临时目录的真实路径，再创建虚拟环境。包来源仍须位于该环境内。[Windows 作业](https://github.com/CharlieKyan/NiceExtract/actions/runs/46587577205/job/142437121108) · [脚本记录的真实路径](https://github.com/CharlieKyan/NiceExtract/blob/77f00489276ac1b5b288b2d7cf1aa7e73b506b76/scripts/protocol_evidence_smoke.py#L80)
- 继续执行整套安装验收时，分析冒烟脚本把两个站点的反应器都命名为 `R`。模拟模型登记了西站设备的介绍句，遗漏了关系原句中的 `West reactor R`。校验器正确将这条关系列为待复核。现将该处逐字引句一并登记给西站对象，继续要求三条观测、两个独立反应器和原本的样品归属。[合成返回值](https://github.com/CharlieKyan/NiceExtract/blob/77f00489276ac1b5b288b2d7cf1aa7e73b506b76/scripts/analysis_smoke.py#L128)

## 验证

- Windows Python 3.12 的独立环境预装缓存中的 MinerU 依赖后，执行文档中从 GitHub 标签安装 `[pdf]` 的完整命令。安装记录指向 `77f0048`，Python 入口默认使用 `pipeline`，MinerU 为 3.4.4，`pip check` 通过。
- PDF 默认路径的真实转换、离线回放、完整回归与 Python 3.11/3.12 安装结果见[默认 CPU 解析验收](2026-12-01-pdf-cpu-default.md)。
- 另用已安装的标签版本从项目外运行用户入口、表格窗口、查证恢复和分析四个冒烟脚本。在模拟响应补充上述逐字引句后，工作流末段 48 处输出断言通过，覆盖两种结构化输出模式和 Python/CLI 入口，全程零真实模型调用和对外网络请求。
- Windows Python 3.13 重新构建源码包及 wheel，使用本地依赖逐行执行工作流的完整安装验收步骤，退出码为 0。首次远端运行的四个作业均已通过离线测试，在安装验收步骤失败。修正后的远端结果由发布分支 CI 记录。

独立只读审阅确认三处修正保留了原有的安装隔离、模型请求数量、对象区分与样品归属要求。此次 CI 工作流增 3 行删 2 行，合成验收脚本增删各 1 行，业务代码和产品接口无改动。文档新增本记录并更新索引。运行日志、合成输出与虚拟环境均保留在提交之外。
