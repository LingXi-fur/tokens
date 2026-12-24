# tokens

Compare token usage and estimated costs across 8 auto-discovered local AI coding tools: Claude Code, Codex, Gemini CLI, OpenCode, Antigravity, Cline / Roo / Kilo Code (5 editors), Pi, and Qwen Code. The dashboard reads local usage records on `127.0.0.1` only. You can [try the synthetic demo](https://lingxi-fur.github.io/tokens/demo/) without installing anything.

## Run once with uv

```sh
uvx --from ai-cli-tokens tokens serve --open --port 0
```

## Install with pipx

```sh
pipx install ai-cli-tokens
tokens doctor
tokens serve --open
```

Use Python 3.9 or later on macOS, Linux or Windows. Stop the local server with Ctrl+C. If you have no logs yet, run `tokens demo --open` to explore sample data.

## Explore your usage

- Open the **Liquid Glass Bento dashboard** (`tokens serve --open`) with a floating glass dock, `⌘K` command palette, read-only daily budget waterline, BigInt **"What would another model cost?"** replay, and 3-skin 2× Retina PNG share cards.
- Rank project spend offline (`tokens projects`), compare periods (`tokens diff --period week`, `tokens audit`), watch live loopback snapshots (`tokens watch`), or replay your workload across candidate models (`tokens compare`).
- Set offline budgets and CI gates (`tokens budget set`, `tokens budget check --fail-on warn`) or manage local custom and `--free` model rates (`tokens pricing override set <model> --free`, also synced one-click inside the live Cost Modal).
- Generate zero-network GitHub README visuals: `tokens heatmap`, `tokens badge`, and `tokens wrapped`.
- Wire 12 reversible integrations (`tokens setup claude-statusline|starship|tmux|swiftbar|raycast|sketchybar|waybar|mcp-claude|mcp-cursor|mcp-codex|mcp-gemini|mcp-windsurf`) or connect a compatible assistant to read-only `tokens mcp` (9 tools, 7 `tokens://*` resources, 4 bilingual prompts over stdio).

Prices are estimates. Check unmatched models separately and use your provider’s bill for actual charges. Review any dashboard before sharing it.

[Documentation](https://lingxi-fur.github.io/tokens/) · [中文文档](https://lingxi-fur.github.io/tokens/zh/) · [Source and issues](https://github.com/LingXi-fur/tokens) · [Releases](https://github.com/LingXi-fur/tokens/releases)
