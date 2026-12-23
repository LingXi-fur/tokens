# tokens

Compare token usage and estimated costs across Claude Code, Codex, Gemini CLI, OpenCode, Antigravity, and Cline or Roo Code. The dashboard reads local usage records. You can [try the synthetic demo](https://lingxi-fur.github.io/tokens/demo/) without installing anything.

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

- Run `tokens diff --period week` to compare this week with the previous one.
- Check your spending with `tokens budget status` or look up a local rate with `tokens pricing search gemini`.
- Connect a compatible assistant to `tokens mcp` to query aggregate metrics over standard input and output.

Prices are estimates. Check unmatched models separately and use your provider’s bill for actual charges. Review any dashboard before sharing it.

[Documentation](https://lingxi-fur.github.io/tokens/) · [中文文档](https://lingxi-fur.github.io/tokens/zh/) · [Source and issues](https://github.com/LingXi-fur/tokens) · [Releases](https://github.com/LingXi-fur/tokens/releases)
