# 双语首页 Logo 与配置示例链接

2026-12-25，以公开主分支 `e0eb60eb2881fab2ecd85e2b4b22e6e0d781b6dc` 为基准，审查目标为 `871d169bfa32b871c820a0b389b9407a95b904a9`。独立工作树起始干净，未包含其他分支或用户改动。实现者自查，另有独立只读审阅核对原图、首页链接与候选地址。

## 范围与行为

- `README.md` 和 `README.zh-CN.md` 均改用 jsDelivr 提供的 `v0.1.0a5` 原图，保留居中、560 像素显示宽度和双语替代文字。配置示例改为打开 GitHub 的 `v0.1.0a1` 文件页，可查看、复制或下载。
- 首页合计新增 4 行、删除 4 行。业务代码、测试、函数行为及包版本均未变。后续归档提交仅新增本摘要，更新 `docs/reviews/README.md` 索引。

## 现象与核验

- 浏览器在原英文首页显示破图，图像自然尺寸为 0 × 0。仓库中的 PNG 能正常解码。原地址跳转至 raw 域名后，一次请求在 22 秒时超时，仅收到 393,216 字节。配置示例的原始文件地址两次返回 HTTP 503。
- 新图地址返回 HTTP 200 和 `image/png`，共 1,213,914 字节。Git 对象 ID 与仓库原图一致。配置文件页返回 HTTP 200，可看到示例内容。
- 逐份解析首页图片、比对改动行和 8 个仓内相对链接及页内锚点，均通过。`git diff --cached --check` 通过。此次只改文档，未运行本地全量测试、重建安装包或调用模型。未创建版本标签，推送及 CI 以远端记录为准。

## 人工复核与结论

- [英文首页第 2 行](https://github.com/CharlieKyan/NiceExtract/blob/871d169bfa32b871c820a0b389b9407a95b904a9/README.md#L2) 和[中文首页第 2 行](https://github.com/CharlieKyan/NiceExtract/blob/871d169bfa32b871c820a0b389b9407a95b904a9/README.zh-CN.md#L2) 核对固定标签与图片宽度。日后更换 Logo 时需同步更新两个地址。
- [英文首页第 173 行](https://github.com/CharlieKyan/NiceExtract/blob/871d169bfa32b871c820a0b389b9407a95b904a9/README.md#L173) 和[中文首页第 173 行](https://github.com/CharlieKyan/NiceExtract/blob/871d169bfa32b871c820a0b389b9407a95b904a9/README.zh-CN.md#L173) 核对示例文件版本和查看入口。

当前可接受，未发现其他必须修复项。图片仍依赖外部网络和 GitHub 图片代理。如需进一步降低传输量，可单独评估小尺寸预览图。
