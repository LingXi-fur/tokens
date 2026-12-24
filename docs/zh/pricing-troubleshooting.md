# tokens 0.6.0 定价排查指南

## 为何拉取公开价目表后仍有未定价型号？
点击拉取定价（或 `tokens pricing update`）仅更新本地静态公开 JSON 缓存，不会猜测或合并非精确型号。计价优先级为：`manual > user_override > built-in > catalog`。遇到缺少精确参考价、分档不明或底层型号缺失的记录时，系统保持未匹配（仅统计 token、不计金额），避免用近似价污染账本。

## 如何判断缺价原因
1. **`gemini-4-hydrogen-tiered-high`（精确变体名缺失）**：属 Antigravity 来源（`source==='antigravity'`），未找到该变体的精确单价；系统拒绝沿用基础型号单价，以防高阶分档计费失真。
2. **`gemini-3-pro-preview`（目录回退）**。旧缓存可能仅包含 `vertex_ai/gemini-3-pro-preview`。升级至 0.6.0 后重新拉取，若 LiteLLM 仍提供该条目且没有更高优先级的匹配，系统可用它作为参考。该估算无法还原历史账单或长上下文阶梯价格。
3. **`codex-auto-review`、`gpt-reserve`（内部别名/底层未确认）**：服务记录未确认实际调用的底层型号，无法直接映射公开单价，需核对渠道账单或服务记录后再决定是否覆写。
4. **`codex-unknown`（日志漏记）**：本地会话日志本身缺少模型 ID（`Missing model ID`），属漏记而非免费，无法核对单价。

## 关键边界：用户费率、免费与漏记
- **用户提供费率**：核实渠道账单后，用 `tokens pricing override`（落盘 `pricing-overrides-v1.json`，权限 `0600`）或在实时看板 Cost Modal 保存精确每百万 token 美元费率；切勿试探性改价。
- **免费（`$0/$0`）**：仅在确认渠道零费率时使用 `--free`（或看板一键 `Mark $0 (Free)`）；即便名称带 `-free`/`-trial` 后缀，也请核对实际渠道。
- **漏记（如 `codex-unknown`）**：因日志缺失型号导致未估价，请勿设为 `--free`，否则会把未知成本掩盖为 `$0`。

## 只读排障与撤销单个覆盖
- **只读排障**（零联网、不改写数据）：
  - `tokens doctor`（或加 `--models`）：检查定价覆盖、本地覆写健康度与模型归属。
  - `tokens pricing status` / `tokens pricing search <关键词>`：只读查看本地公开价目表缓存。
  - `tokens pricing override list`：只读列出当前本地覆写项。
- **撤销单个覆盖**：
  - CLI 执行 `tokens pricing override remove <model>`（仅移除该模型，不影响其他覆写）；或在 `tokens serve` 实时看板（非 `--anonymize`）的 Cost Modal 中点击对应行的 `Remove CLI override`。
