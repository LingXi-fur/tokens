# 0.7.0 Release Candidate (Not Yet Released)

Midday token totals rarely show whether today is busy for this hour. Pulse adds a Mon–Sun local-hour heatmap and same-time pace check based on timestamped usage.

## Try locally

    ./run pulse --demo
    ./run pulse --demo --format html --output pulse.html
    ./run pulse
    ./run pulse --format svg --output pulse.svg

`--demo` prints a labeled, fixed synthetic snapshot without reading usage logs. `./run pulse` reads upstream-selected records and outputs a 28-day English terminal summary by default (optional `--days 14|28|84`, `--format term|html|svg|json`, `--lang en|zh`, `--source`, `--timezone`, `--output`). Timestamps convert to the reporting zone before bucketing. Pulse aggregates timestamps and token totals. HTML and JSON include exact usage and times. SVG shares relative activity by hour and active days while hiding usage totals, dates and identifiers.

## Pace baseline and gaps

Malformed, missing-time, date-only, invalid (including boolean), out-of-range, and future records are skipped. The baseline uses dates with records in the previous seven calendar days, summed through the current local `HH:MM` inclusive (zero if only later records exist). Empty days are never padded with zero. Token and call medians are computed independently as a comparison. With fewer than three sample days, the comparison is hidden.

## Already on main

- Read-only `tokens setup status/list`
- `tokens card` / `wrapped` SVG skins (`classic`, `glass`, `titanium`, `ink`)
- Budget source contributions and cap-hit forecast
- `compare --sort/--top`
- Dashboard command palette Model Replay jump and currency switch
- Pricing refresh lock
