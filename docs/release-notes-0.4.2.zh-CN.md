# 0.4.2 发行说明

## 核心更新

- 视图交互新增日均参考线与峰值日按钮，按选中日期联动展示工具构成、缓存和 Token 数据，按 `Esc` 可快速复位视图。
- 套餐额度保留 0%，有历史百分比的过期窗口标灰。只有周额度时显示单环，没有可显示数据时整张卡片隐藏。
- 自动定价默认关闭，在实时页面开启后，Token 视图也可同步更新，并在失败后按短间隔重试。
- 定价编辑器支持筛选未匹配型号并查看原因，同时补充经核实的 OpenCode Zen `deepseek-v4.1-flash-free` 零费用记录与 LiteLLM 同厂商明确 Gemini 别名参考价。

## 三步快速体验

1. 在 Python 3.9+ 环境中通过 GitHub Release 获取并安装 0.4.2 版本。
2. 运行 `tokens demo --open` 或打开 [demo](https://lingxi-fur.github.io/tokens/demo/?lang=zh) 浏览界面，所有演示与分享样例均仅使用合成数据。
3. 运行 `tokens serve --open --port 0` 启动本地实时页面，使用峰值日按钮、日均参考线与 `Esc` 复位查看数据，并按需开启自动定价或在编辑器中查看未匹配型号。

## 定价与额度边界

- 费用仅为估算值，不作为实际结算依据。
- 自动定价默认关闭，需在实时页面手动开启后才会生效，并在 Token 视图同步更新，拉取失败后按短间隔重试。
- 参考价仅覆盖经核实的 OpenCode Zen `deepseek-v4.1-flash-free` 零费用记录以及 LiteLLM 同厂商明确 Gemini 别名，不会猜测其他免费型号。
- Antigravity 的 `agy usage` 按模型组显示。它和 Gemini CLI 使用不同的额度来源。探测默认限时 3 秒，可通过 `TOKENS_AGY_TIMEOUT_SECONDS` 调整到 1–30 秒。
- 当前安装渠道为 GitHub Release，支持 Python 3.9+。
