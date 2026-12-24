# tokens

`tokens` 0.6.0 compares local token usage and estimated costs across 8 auto-discovered sources including Claude Code, Codex, Gemini CLI, OpenCode, Antigravity, Cline or Roo Code, `pi`, and `qwen`. Usage logs stay on your machine. You can [try the synthetic demo](https://lingxi-fur.github.io/tokens/demo/) without installing anything.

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

Requires Python 3.9+ on macOS, Linux, or Windows. Stop the local server with Ctrl+C. If you have no logs yet, run `tokens demo --open` to explore sample data.

## Explore your usage

- Run `tokens audit --period week` to explain spending changes or `tokens compare --demo` to try a model comparison with sample data.
- Start `tokens serve` on the default port, then run `tokens watch` in another terminal. Try `tokens watch --demo --once` without a server.
- Check `tokens budget status`, `tokens projects`, `tokens pricing search gemini`, or connect a read-only `tokens mcp` server.

## Pricing and privacy

Prices are estimates. Check unmatched or missing-price models separately, use offline custom or `--free` pricing overrides when needed, and verify actual charges on your provider's bill. Review any dashboard before sharing it.

[Documentation](https://lingxi-fur.github.io/tokens/) · [中文文档](https://lingxi-fur.github.io/tokens/zh/) · [Source and issues](https://github.com/LingXi-fur/tokens) · [Releases](https://github.com/LingXi-fur/tokens/releases)
