"""Bounded, live-only lookback counters. No log access or persistent storage."""
from datetime import date, datetime

from . import config


MINUTES = 360  # Three hours plus the preceding three hours.
MAX_KEYS = 2048


def minute(stamp):
    return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() // 60)


def _combine(out, key, tokens, calls, parts):
    bucket = out.get(key)
    if bucket is None:
        out[key] = [tokens, calls, list(parts) if parts is not None else None]
    else:
        bucket[0] += tokens
        bucket[1] += calls
        if parts is None:
            bucket[2] = None
        elif bucket[2] is not None:
            for i, n in enumerate(parts):
                bucket[2][i] += n


class RecentUsage:
    """Accumulate alongside the daily ledger, then seal before publication."""

    def __init__(self, end):
        self.end = end
        self.first_day = datetime.fromtimestamp((end - MINUTES) * 60, config.TZ).date().isoformat()
        self._minutes = {}
        self._unplaced = {}
        self._rows = None
        self._limited = False

    def add(self, day, local_dt, model_key, total, parts):
        if self._limited:
            return
        if type(total) is not int or not 0 <= total <= 2 ** 53 - 1:
            self._limited = True
            return
        if local_dt is None or local_dt.date().isoformat() != day:
            if day not in self._unplaced:
                try:
                    canonical = date.fromisoformat(day).isoformat()
                except ValueError:
                    canonical = None
                if len(self._unplaced) >= 4 or canonical != day:
                    self._limited = True
                    return
                self._unplaced[day] = 0
            self._unplaced[day] += 1
            return
        # Use UTC minutes, including both occurrences of a repeated local hour.
        # Keep a partial last minute for the next unchanged-signature check.
        at = int(local_dt.timestamp() // 60)
        if at < self.end - MINUTES:
            return
        key = at, day, model_key
        if len(self._minutes) >= MAX_KEYS and key not in self._minutes:
            self._limited = True
            self._minutes.clear()
            return
        _combine(self._minutes, key, total, 1, parts)

    def seal(self, model_index):
        # Only numeric indices into the corresponding snapshot survive. Never
        # retain tool/model strings, timestamps of individual calls or records.
        self._rows = tuple(
            (at, day, model_index[model_key], tokens, calls, parts)
            for (at, day, model_key), (tokens, calls, parts) in self._minutes.items()
        )
        self._minutes.clear()

    def report(self, end):
        if self._limited:
            return {"unavailable": "limit"}
        if self._rows is None or end < self.end:
            return {"unavailable": "incomplete"}
        # Slot zero is the most recent five *complete* minutes. No rounding
        # to wall-clock hours. A quiet check shifts the cutoff without a scan.
        slots = {}
        for at, day, index, tokens, calls, parts in self._rows:
            if end - MINUTES <= at < end:
                slot = (end - 1 - at) // 5
                _combine(slots, (slot, day, index), tokens, calls, parts)
        return {
            "v": 1, "end": end,
            "rows": [[*key, *counts] for key, counts in sorted(slots.items())],
            "unplaced": sorted(self._unplaced.items()),
        }
