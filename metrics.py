"""In-process operational counters for health and status reporting."""

import threading
import time
from collections import defaultdict

_lock = threading.Lock()
_counts = defaultdict(int)
_durations = defaultdict(list)
_started = time.time()


def increment(name: str, amount: int = 1) -> None:
    with _lock:
        _counts[name] += amount


def observe(name: str, duration_ms: float) -> None:
    with _lock:
        values = _durations.setdefault(name, [])
        values.append(float(duration_ms))
        if len(values) > 1000:
            del values[:-1000]


def snapshot() -> dict:
    with _lock:
        durations = {}
        for name, values in _durations.items():
            durations[name] = {
                "count": len(values),
                "avg_ms": round(sum(values) / len(values), 2) if values else 0.0,
                "max_ms": round(max(values), 2) if values else 0.0,
            }
        return {
            "uptime_seconds": int(time.time() - _started),
            "counts": dict(_counts),
            "durations": durations,
        }
