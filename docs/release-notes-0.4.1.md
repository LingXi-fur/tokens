# tokens 0.4.1

[中文](release-notes-0.4.1.zh-CN.md) · [Try the demo](https://lingxi-fur.github.io/tokens/demo/?lang=en) · [Installation](https://lingxi-fur.github.io/tokens/getting-started.html#quickstart)

## Pricing and small screens

- Scroll the price editor on phones and short desktop windows to reach Restore, Save and Cancel. Settings have an opaque background on phones.
- If a catalog update succeeds but the dashboard cannot load the new snapshot, the old data stays visible with a warning. Retry reads the local snapshot without requesting prices from the provider again. A successful background refresh also clears the warning.
- Restore prompts distinguish official references from public catalog prices. Offline snapshots leave your live sync preference unchanged. Costs are estimates. Check your provider's bill for actual charges.

## First use and sharing

- Demo and static dashboards honor the selected language on first open. Your saved browser language still takes precedence.
- Demo cards identify synthetic data. Tool shares use consistent rounding. Before sharing real cards, check the dates, model names and totals.
- [Report a first-run problem](https://github.com/LingXi-fur/tokens/issues/new/choose) even if setup failed. Omit private logs, local paths and credentials.
