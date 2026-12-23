"""Deterministic synthetic data for the first-run Dashboard demo."""
import math
import random
from datetime import date, datetime, time, timedelta

from . import config, readers


DEMO_DAYS = 91
DEMO_SEED = 0x70C3A
DEMO_SOURCES = ("claude", "gemini", "codex", "opencode", "antigravity")

_MODELS = {
    "claude": ("claude-sonnet-5.5", "claude-opus-5.5"),
    "gemini": ("gemini-2.5-pro", "gemini-2.5-flash"),
    "codex": ("gpt-5.3-codex", "gpt-6.1-sol"),
    "opencode": ("deepseek-v4.1-flash", "kimi-k3"),
    "antigravity": ("gemini-4-hydrogen", "gemini-4-neon"),
}
_PROJECTS = (
    "pixel-garden",
    "orbit-notes",
    "quiet-api",
    "lantern-docs",
    "tiny-compiler",
    "weekend-lab",
)
_SESSION_TITLES = (
    "Shape the onboarding story",
    "Trace a stubborn regression",
    "Refactor the data pipeline",
    "Polish the local Dashboard",
    "Write the release checklist",
    "Explore a faster parser",
    "Review accessibility details",
    "Prototype a sharing flow",
    "Tighten privacy boundaries",
    "Document the CLI journey",
    "Reduce cold-start friction",
    "Test the cross-platform build",
    "Simplify the aggregation core",
    "Tune the cache strategy",
    "Audit empty states",
    "Design a useful demo",
    "Map the next growth sprint",
    "Close the final edge cases",
)


def build_demo_quota(generated_at=None, sources=None):
    """Return deterministic synthetic quota entries for the demo Dashboard.

    Uses quota._entry() so the field structure is exactly the same as the
    real DATA.quota.entries payload, and anchors every timestamp to the demo
    day so repeated builds are identical.
    """
    from . import quota

    if generated_at is None:
        generated_at = datetime.now(config.TZ)
    if generated_at.tzinfo is None:
        generated_at = generated_at.replace(tzinfo=config.TZ)
    selected = set(sources or DEMO_SOURCES)

    agy_observed = generated_at - timedelta(minutes=2)
    expired_observed = generated_at - timedelta(days=2)
    entries = [
        quota._entry(
            "codex",
            window="week",
            window_minutes=quota.WEEK_WINDOW_MINUTES,
            used_percent=37.0,
            resets_at=(generated_at + timedelta(days=3)).isoformat(),
            signal="official",
            status="current",
            observed_at=generated_at.isoformat(),
        ),
        quota._entry(
            "claude",
            window="5h",
            window_minutes=quota.SHORT_WINDOW_MINUTES,
            used_percent=82.0,
            resets_at=(generated_at + timedelta(hours=2)).isoformat(),
            signal="estimate",
            status="current",
            observed_at=generated_at.isoformat(),
            reason="safe_floor",
        ),
        quota._entry(
            "claude",
            window="week",
            window_minutes=quota.WEEK_WINDOW_MINUTES,
            used_percent=61.0,
            resets_at=(generated_at + timedelta(days=2, hours=12)).isoformat(),
            signal="estimate",
            status="current",
            observed_at=generated_at.isoformat(),
            reason="safe_floor",
        ),
        quota._entry(
            "antigravity",
            window="5h",
            window_minutes=quota.SHORT_WINDOW_MINUTES,
            used_percent=38.0,
            resets_at=(generated_at + timedelta(hours=3)).isoformat(),
            signal="official",
            status="current",
            observed_at=agy_observed.isoformat(),
        ),
        quota._entry(
            "antigravity",
            window="week",
            window_minutes=quota.WEEK_WINDOW_MINUTES,
            used_percent=49.0,
            resets_at=(generated_at + timedelta(days=4, hours=12)).isoformat(),
            signal="official",
            status="current",
            observed_at=agy_observed.isoformat(),
        ),
        quota._entry(
            "gemini",
            window="5h",
            window_minutes=quota.SHORT_WINDOW_MINUTES,
            used_percent=24.0,
            resets_at=(expired_observed + timedelta(hours=5)).isoformat(),
            signal="official",
            status="expired",
            observed_at=expired_observed.isoformat(),
            reason="past_reset",
        ),
        quota._entry(
            "opencode",
            signal="none",
            status="unavailable",
            reason="provider_dependent_no_local_quota",
        ),
    ]
    entries = [entry for entry in entries if entry["source"] in selected]
    if not any(entry["signal"] != "none" for entry in entries):
        return None
    return {
        "generated_at": generated_at.isoformat(),
        "timezone": config.timezone_name(),
        "codex": [],
        "claude": None,
        "entries": entries,
    }


def build_demo(today=None, sources=None):
    """Return stable, timezone-aware synthetic records anchored to one day."""
    today = today or datetime.now(config.TZ).date()
    selected = tuple(sources or DEMO_SOURCES)
    unknown = sorted(set(selected) - set(DEMO_SOURCES))
    if unknown:
        raise ValueError("unsupported demo source: " + ", ".join(unknown))

    rng = random.Random(DEMO_SEED + today.toordinal())
    generated_at = datetime.combine(today, time(12, 0), tzinfo=config.TZ)
    first_day = today - timedelta(days=DEMO_DAYS - 1)
    records = []
    session_titles = {
        f"demo-session-{index:02d}": title
        for index, title in enumerate(_SESSION_TITLES, 1)
    }

    for day_offset in range(DEMO_DAYS):
        current_day = first_day + timedelta(days=day_offset)
        progress = day_offset / max(1, DEMO_DAYS - 1)
        wave = 1 + 0.22 * math.sin(day_offset / 4.7)
        weekend = 0.72 if current_day.weekday() >= 5 else 1.0
        spike = 1.65 if day_offset in (20, 47, 75, 88) else 1.0
        daily_scale = (0.72 + progress * 0.76) * wave * weekend * spike
        call_count = 3 + rng.randrange(4)

        for call_index in range(call_count):
            source = selected[(day_offset + call_index) % len(selected)]
            models = _MODELS[source]
            model = models[(day_offset // 5 + call_index) % len(models)]
            project_index = (day_offset * 3 + call_index * 5) % len(_PROJECTS)
            project = _PROJECTS[project_index]
            session_index = (project_index * 3 + day_offset // 6 + call_index) % len(_SESSION_TITLES)
            session = f"demo-session-{session_index + 1:02d}"

            hour_pattern = (8, 10, 14, 17, 21, 1)
            hour = hour_pattern[(day_offset + call_index) % len(hour_pattern)]
            if current_day == today:
                hour = (7, 8, 9, 10, 11, 11)[call_index]
            minute = (day_offset * 11 + call_index * 17) % 60
            timestamp = datetime.combine(
                current_day,
                time(hour, minute),
                tzinfo=config.TZ,
            )

            if model in ("claude-opus-5.5", "gemini-2.5-pro"):
                model_scale = 1.18
            elif model in ("gemini-2.5-flash", "deepseek-v4.1-flash"):
                model_scale = 0.26
            else:
                model_scale = 0.92
            jitter = 0.82 + rng.random() * 0.38
            base = int(92000 * daily_scale * model_scale * jitter)
            output = max(1800, int(base * (0.12 + rng.random() * 0.07)))
            cache_read = max(0, int(base * (0.34 + rng.random() * 0.24)))
            raw_cache_write = max(0, int(base * (0.05 + rng.random() * 0.06)))
            if source == "claude" or (source == "opencode" and model == "kimi-k3"):
                cache_write = raw_cache_write
            else:
                cache_write = 0
            fresh_input = max(5000, base - output - cache_read - cache_write)
            if source == "claude":
                input_tokens = fresh_input
                total = input_tokens + output + cache_read + cache_write
                billing = readers._claude_billing({
                    "input_tokens": input_tokens,
                    "output_tokens": output,
                    "cache_read_input_tokens": cache_read,
                    "cache_creation_input_tokens": cache_write,
                })
            elif source == "gemini":
                input_tokens = fresh_input + cache_read
                thoughts = int(output * 0.25)
                total = input_tokens + output
                billing = readers._gemini_billing({
                    "input": input_tokens,
                    "output": output - thoughts,
                    "cached": cache_read,
                    "thoughts": thoughts,
                    "tool": 0,
                    "total": total,
                })
            elif source == "codex":
                input_tokens = fresh_input + cache_read
                reasoning = int(output * 0.2)
                total = input_tokens + output
                billing = readers._codex_billing({
                    "input_tokens": input_tokens,
                    "output_tokens": output,
                    "cached_input_tokens": cache_read,
                    "reasoning_output_tokens": reasoning,
                    "total_tokens": total,
                })
            elif source == "opencode":
                input_tokens = fresh_input
                total = input_tokens + output + cache_read + cache_write
                # OpenCode counts reasoning inside output but keeps it as a
                # separate billing component; emit thoughts only for models
                # with an official thoughts rate in COST_REFERENCE.
                reasoning = int(output * 0.3) if model == "deepseek-v4.1-flash" else 0
                billing = readers._opencode_billing({
                    "input": input_tokens,
                    "output": output - reasoning,
                    "reasoning": reasoning,
                    "cache_read": cache_read,
                    "cache_write": cache_write,
                })
            else:
                input_tokens = fresh_input
                total = input_tokens + output + cache_read
                billing = readers._antigravity_billing({
                    "input": input_tokens,
                    "output": output,
                    "cache_read": cache_read,
                })

            record = {
                "source": source,
                "ts": timestamp.isoformat(),
                "date": current_day.isoformat(),
                "model": model,
                "input": input_tokens,
                "output": output,
                "cache_read": cache_read,
                "cache_write": cache_write,
                "total": total,
                "session": session,
                "cwd": f"/synthetic/{project}",
                "billing": billing,
            }
            records.append(record)

    return {
        "records": records,
        "generated_at": generated_at,
        "since": first_day.isoformat(),
        "until": today.isoformat(),
        "sources": list(selected),
        "session_titles": session_titles,
        "quota": build_demo_quota(generated_at, selected),
    }
