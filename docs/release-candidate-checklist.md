# tokens 0.6.0 候选发布核对清单

以下检查按候选提交逐次记录。清单不代表已发布。保存候选 SHA、环境、退出码、失败及跳过项，区分本机结果和远程 CI。

## 版本与来源

- [ ] 核对 `pyproject.toml`、`tokens_cli.__version__` 与已安装的 `tokens --version` 均为 0.6.0。
- [ ] 检查当前公开版本、首页安装命令与演示说明。新安装包可下载且校验通过后再切换下载链接。
- [ ] 对照同一提交的中英文发布说明，保留定价覆盖范围和数据来源说明。

## 源码白名单暂存区（clean staging）：

- [ ] 从干净的候选提交构建。用受控清单逐项比较源码与包内全部 `src/tokens_cli` 模块，包含 `card.py`、`setup_cli.py`、`pricing_catalog.py`、`pricing_overrides.py`、`projects_cli.py`、`badge_cli.py`、`wrapped_cli.py`、`completion_cli.py`、`compare_cli.py`、`heatmap_cli.py`、`watch_cli.py`、`audit_cli.py`、`audit_core.py`、`pi_usage.py` 和 `qwen_usage.py`。
- [ ] 核对内联资产 `bento_main.js`, `budget_core.js`, `calendar_core.js`, `cost_core.js`, `replay.js`, `credit_core.js`, `dashboard.css`, `dashboard.js`, `insight_core.js`, `period_core.js`, `subscription_core.js`, `template.html`, `terrain_core.js`。
- [ ] 按 `MANIFEST.in` 验证源码发行包。排除测试、开发工具、本机配置、未跟踪文件和日志。拒绝绝对路径、越界路径、符号链接及敏感内容。

## 工具与依赖（离线纪律）：

- [ ] 先在独立环境备齐 `setuptools>=77`、`wheel`、`build`、`twine`，并按锁文件安装浏览器测试依赖。构建和安装检查使用隔离 HOME 与临时目录。
- [ ] 运行 `python -m build --no-isolation`、`python -m twine check --strict dist/*`，核对两个包的 SHA256SUMS。用新环境分别从 wheel 和 sdist 安装，确认入口和资产一致。
- [ ] 用合成数据检查 `tokens demo`、`tokens card --demo`、`tokens setup claude-statusline --dry-run`、`tokens pricing status`。不修改真实配置。
- [ ] 在 UTC 与 Asia/Shanghai 分别运行全量测试。核对 Linux、macOS、Windows、各 Python 版本和浏览器 CI。失败、取消或未执行的任务应单列。
- [ ] 验证手机和桌面中英文入口、复制链接、安装页、离线演示。确认示例金额为估算值，公开图片仅含合成数据。
- [ ] 正式发布前复核标签对应的提交、GitHub Release 草稿及附件，不从本机候选包推断已上线。
