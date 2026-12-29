"""Deterministic synthetic data for the first-run Dashboard demo."""
import math
from datetime import date, datetime, time, timedelta

from . import config


def __getattr__(name):
    if name == "random":
        import random as _mod
    elif name == "readers":
        from . import readers as _mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = _mod
    return _mod


def _get_random():
    return globals()["random"] if "random" in globals() else __getattr__("random")


def _get_readers():
    return globals()["readers"] if "readers" in globals() else __getattr__("readers")


DEMO_DAYS = 91
DEMO_SEED = 0x70C3A
DEMO_SOURCES = ("claude", "gemini", "codex", "opencode", "antigravity")
EXTENDED_DEMO_SOURCES = ("cline", "pi", "qwen", "ccr")
ALL_DEMO_SOURCES = DEMO_SOURCES + EXTENDED_DEMO_SOURCES

_MODELS = {
    "claude": ("claude-sonnet-5.5", "claude-opus-5.5"),
    "gemini": ("gemini-2.5-pro", "gemini-2.5-flash"),
    "codex": ("gpt-5.3-codex", "gpt-6.1-sol"),
    "opencode": ("deepseek-v4.1-flash", "kimi-k3"),
    "antigravity": ("gemini-4-hydrogen", "gemini-4-neon"),
}
# Extended synthetic sources use built-in COST_REFERENCE models whose active
# billing components have official published rates.
_EXTENDED_MODELS = {
    "cline": ("claude-sonnet-4.6", "gpt-5.6-terra"),
    "pi": ("claude-sonnet-5", "gpt-6-sol"),
    "qwen": ("glm-5.4", "deepseek-v4-pro"),
    "ccr": ("glm-5.4", "deepseek-v4-flash"),
}
_ALL_MODELS = {**_MODELS, **_EXTENDED_MODELS}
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


def _resolve_demo_day(now=None):
    """Resolve a date/datetime anchor (or None) into a local demo date."""
    if now is None:
        return datetime.now(config.TZ).date()
    if isinstance(now, datetime):
        if now.tzinfo is not None:
            return now.astimezone(config.TZ).date()
        return now.date()
    if isinstance(now, date):
        return now
    raise TypeError("now must be a date, datetime, or None")


def _build_records(today, selected, days=DEMO_DAYS, extended_mode=False):
    """Generate deterministic synthetic records for ``selected`` sources."""
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("days must be a positive integer")

    random_mod = _get_random()
    readers_mod = _get_readers()
    rng = random_mod.Random(DEMO_SEED + today.toordinal())
    first_day = today - timedelta(days=days - 1)
    model_map = _ALL_MODELS if extended_mode else _MODELS
    records = []
    session_titles = {
        f"demo-session-{index:02d}": title
        for index, title in enumerate(_SESSION_TITLES, 1)
    }

    for day_offset in range(days):
        current_day = first_day + timedelta(days=day_offset)
        progress = day_offset / max(1, days - 1)
        wave = 1 + 0.22 * math.sin(day_offset / 4.7)
        weekend = 0.72 if current_day.weekday() >= 5 else 1.0
        spike = 1.65 if day_offset in (20, 47, 75, 88) else 1.0
        daily_scale = (0.72 + progress * 0.76) * wave * weekend * spike
        call_count = 3 + rng.randrange(4)
        if extended_mode:
            call_count = max(len(selected), call_count)

        for call_index in range(call_count):
            source = selected[(day_offset + call_index) % len(selected)]
            models = model_map[source]
            model = models[(day_offset // 5 + call_index) % len(models)]
            project_index = (day_offset * 3 + call_index * 5) % len(_PROJECTS)
            project = _PROJECTS[project_index]
            session_index = (project_index * 3 + day_offset // 6 + call_index) % len(_SESSION_TITLES)
            session = f"demo-session-{session_index + 1:02d}"

            hour_pattern = (8, 10, 14, 17, 21, 1)
            hour = hour_pattern[(day_offset + call_index) % len(hour_pattern)]
            if current_day == today:
                if extended_mode:
                    today_hours = (6, 7, 8, 9, 10, 10, 11, 11)
                    hour = today_hours[call_index % len(today_hours)]
                else:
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
            if (
                source in ("claude", "cline", "pi")
                or (source == "opencode" and model == "kimi-k3")
                or (source in ("qwen", "ccr") and model == "glm-5.4")
            ):
                cache_write = raw_cache_write
            else:
                cache_write = 0
            fresh_input = max(5000, base - output - cache_read - cache_write)
            if source == "claude":
                input_tokens = fresh_input
                total = input_tokens + output + cache_read + cache_write
                billing = readers_mod._claude_billing({
                    "input_tokens": input_tokens,
                    "output_tokens": output,
                    "cache_read_input_tokens": cache_read,
                    "cache_creation_input_tokens": cache_write,
                })
            elif source == "gemini":
                input_tokens = fresh_input + cache_read
                thoughts = int(output * 0.25)
                total = input_tokens + output
                billing = readers_mod._gemini_billing({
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
                billing = readers_mod._codex_billing({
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
                billing = readers_mod._opencode_billing({
                    "input": input_tokens,
                    "output": output - reasoning,
                    "reasoning": reasoning,
                    "cache_read": cache_read,
                    "cache_write": cache_write,
                })
            elif source == "cline":
                input_tokens = fresh_input
                total = input_tokens + output + cache_read + cache_write
                billing = readers_mod._cline_billing({
                    "tokensIn": input_tokens,
                    "tokensOut": output,
                    "cacheReads": cache_read,
                    "cacheWrites": cache_write,
                })
            elif source == "pi":
                input_tokens = fresh_input
                total = input_tokens + output + cache_read + cache_write
                billing = readers_mod._pi_billing({
                    "input": input_tokens,
                    "output": output,
                    "cacheRead": cache_read,
                    "cacheWrite": cache_write,
                })
            elif source == "qwen":
                input_tokens = fresh_input + cache_read
                thoughts = int(output * 0.22)
                total = input_tokens + output + cache_write
                billing = readers_mod._qwen_billing({
                    "input": input_tokens,
                    "output": output - thoughts,
                    "cached": cache_read,
                    "cache_write": cache_write,
                    "thoughts": thoughts,
                    "tool": 0,
                    "total": total,
                })
            elif source == "ccr":
                input_tokens = fresh_input
                total = input_tokens + output + cache_read + cache_write
                billing = readers_mod._ccr_billing({
                    "input_tokens": input_tokens,
                    "output_tokens": output,
                    "cache_read_tokens": cache_read,
                    "cache_write_tokens": cache_write,
                })
            else:
                input_tokens = fresh_input
                total = input_tokens + output + cache_read
                billing = readers_mod._antigravity_billing({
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
                "session": None if source == "ccr" else session,
                "cwd": None if source == "ccr" else f"/synthetic/{project}",
                "billing": billing,
            }
            records.append(record)

    return records, session_titles


def generate_records(now=None, days=DEMO_DAYS, sources=None):
    """Return deterministic synthetic records for ``sources`` (default: all 9)."""
    today = _resolve_demo_day(now)
    selected = tuple(sources) if sources is not None else ALL_DEMO_SOURCES
    if not selected:
        raise ValueError("sources must not be empty")
    unknown = sorted(set(selected) - set(ALL_DEMO_SOURCES))
    if unknown:
        raise ValueError("unsupported demo source: " + ", ".join(unknown))
    extended_mode = any(name in EXTENDED_DEMO_SOURCES for name in selected)
    records, _ = _build_records(today, selected, days=days, extended_mode=extended_mode)
    return records


def generate_extended_records(now=None, days=DEMO_DAYS):
    """Return deterministic synthetic records covering all 9 supported sources."""
    today = _resolve_demo_day(now)
    records, _ = _build_records(today, ALL_DEMO_SOURCES, days=days, extended_mode=True)
    return records


def describe_demo_sources(records):
    """Return deterministic, JSON-safe per-source summary stats for demo records."""
    by_source = {}
    for record in records or ():
        if not isinstance(record, dict):
            continue
        source = record.get("source")
        if not isinstance(source, str) or not source:
            continue
        total = record.get("total", 0)
        if (
            isinstance(total, bool)
            or not isinstance(total, (int, float))
            or not math.isfinite(total)
            or total < 0
        ):
            raise ValueError(f"invalid token total for source {source!r}: {total!r}")
        entry = by_source.get(source)
        if entry is None:
            entry = {"calls": 0, "tokens": 0, "models": set()}
            by_source[source] = entry
        entry["calls"] += 1
        entry["tokens"] += int(total)
        model = record.get("model")
        if isinstance(model, str) and model:
            entry["models"].add(model)

    ordered = sorted(by_source)
    return {
        "source_count": len(ordered),
        "sources": {
            name: {
                "calls": by_source[name]["calls"],
                "tokens": by_source[name]["tokens"],
                "models": sorted(by_source[name]["models"]),
            }
            for name in ordered
        },
    }


def build_demo(today=None, sources=None, *, include_extended_sources=False):
    """Return stable, timezone-aware synthetic records anchored to one day."""
    today = today or datetime.now(config.TZ).date()
    allowed = ALL_DEMO_SOURCES if include_extended_sources else DEMO_SOURCES
    selected = tuple(sources or allowed)
    unknown = sorted(set(selected) - set(allowed))
    if unknown:
        raise ValueError("unsupported demo source: " + ", ".join(unknown))

    generated_at = datetime.combine(today, time(12, 0), tzinfo=config.TZ)
    first_day = today - timedelta(days=DEMO_DAYS - 1)
    records, session_titles = _build_records(
        today,
        selected,
        days=DEMO_DAYS,
        extended_mode=include_extended_sources,
    )

    return {
        "records": records,
        "generated_at": generated_at,
        "since": first_day.isoformat(),
        "until": today.isoformat(),
        "sources": list(selected),
        "session_titles": session_titles,
        "quota": build_demo_quota(generated_at, selected),
    }
