# Release 0.4.2

## Highlights

- Added a daily average reference line and a peak day button.
- Linked tool breakdown, cache, and token details to the selected day, with `Esc` to reset.
- Quota rings show reported percentages, including 0%. Expired readings appear in gray. Weekly-only quotas use one ring and empty cards stay hidden.

## Pricing and Quota Boundaries

- Auto-pricing is off by default. When enabled on the live page, updates also apply in the Token view, with short-interval retries after failures.
- The pricing editor filters unmatched models and shows the reason each model did not match.
- Reference pricing can be supplemented from verified zero-cost records for OpenCode Zen `deepseek-v4.1-flash-free` and explicit same-vendor Gemini aliases in LiteLLM. Other free models are not guessed.
- Cost figures are estimates only.
- Antigravity groups from `agy usage` are separate from Gemini CLI. Set `TOKENS_AGY_TIMEOUT_SECONDS` to 1–30 seconds to change the default 3-second timeout.
- Demo and sharing samples use synthetic data only.

## Try It in 3 Steps

1. Install version `0.4.2` from GitHub Releases in a Python 3.9+ environment.
2. Run `tokens demo --open` or visit the [demo](https://lingxi-fur.github.io/tokens/demo/) to inspect the synthetic-data dashboard, jump to the peak day, and press `Esc` to reset.
3. Run `tokens serve --open --port 0` to start the live dashboard, enable auto-pricing on the live page if needed, and review unmatched models in the pricing editor.
