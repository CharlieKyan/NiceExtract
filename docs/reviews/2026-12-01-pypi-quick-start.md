# 双语首页的 PyPI 安装入口

2026-12-01，以任务开始时的公开主分支 `2344d1076d79b7c58fbfa02236fa29b4e2c297c4` 为基准。审查目标为 `5999b309a9a0165473a8fd6ffff5237b4a96c5ea`。本次在干净的独立检出中修改双语首页，归档提交另含本摘要与索引。文档由实现者自查，安装与离线演示由独立验收复核。

## 修改范围

- `README.md` 与 `README.zh-CN.md` 将首选安装命令改为 `pip install niceextract`，并链接正式 PyPI 项目页。原有 GitHub Release 下载和校验清单入口继续供手动安装使用。
- 上述提交的文档新增 4 行、删除 4 行。包版本为 `0.1.0a1`。本次仅调整使用说明，业务代码、测试和函数行为均无变更。

## 检查结果

原首选命令绑定 GitHub 的单一 wheel 地址。正式 PyPI 现已提供相同版本的发行包，因此可直接使用发行名称安装。

- 在全新 Windows 虚拟环境（Python 3.13.11、pip 25.3）使用 `pip install --index-url https://pypi.org/simple niceextract`。安装成功，解析为 `0.1.0a1`。
- 在临时目录运行已安装的 `niceextract demo --output result.json`，退出码为 0。JSON 包含 `ccus` 和 `procurement` 两个离线示例。此次验证未调用模型端点。
- 已核对双语安装顺序、PyPI 链接、输出文件名和手动下载入口，`git diff --check` 通过。本次文档调整未重建分发包或运行全量单测。

## 人工复核与结论

[英文首页第 15 行](https://github.com/CharlieKyan/NiceExtract/blob/5999b309a9a0165473a8fd6ffff5237b4a96c5ea/README.md#L15) 与[中文首页第 15 行](https://github.com/CharlieKyan/NiceExtract/blob/5999b309a9a0165473a8fd6ffff5237b4a96c5ea/README.zh-CN.md#L15) 可核对环境要求、示例边界和安装命令。

审查结论为当前可接受，未发现必须修复的问题。本次不创建版本标签，远端 CI 以推送后的实际状态为准。
