"""Numbers from VAPI's end-of-call report. Only what the report carries is
stored: a missing value is null and is never estimated."""

import math
from datetime import datetime
from typing import Optional

from app.clinics.store import PlatformStore


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _percentile(values: list, fraction: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _seconds(message: dict) -> Optional[float]:
    given = _number(message.get("durationSeconds"))
    if given is not None:
        return given
    # The report carries start and end times; their difference is the call length.
    try:
        start, end = (
            datetime.fromisoformat(message[key].replace("Z", "+00:00")) for key in ("startedAt", "endedAt")
        )
        return _number((end - start).total_seconds())
    except (KeyError, AttributeError, TypeError, ValueError):
        return None


def extract_metrics(message: dict) -> dict:
    artifact = message.get("artifact")
    performance = artifact.get("performanceMetrics") if isinstance(artifact, dict) else None
    performance = performance if isinstance(performance, dict) else {}
    turns = performance.get("turnLatencies")
    turns = turns if isinstance(turns, list) else []
    latencies = [
        value for value in (_number(t.get("turnLatency")) for t in turns if isinstance(t, dict)) if value is not None
    ]
    return {
        "turn_latency_p50_ms": _percentile(latencies, 0.5),
        "turn_latency_p95_ms": _percentile(latencies, 0.95),
        "turn_latency_average_ms": _number(performance.get("turnLatencyAverage")),
        "turns": len(latencies) or None,
        "seconds": _seconds(message),
        "cost": _number(message.get("cost")),
    }


def store_metrics(line_id: str, message: dict) -> None:
    values = extract_metrics(message)
    with PlatformStore() as platform:
        if not platform.one("SELECT 1 FROM lines WHERE id = ?", (line_id,)):
            return
        platform.execute(
            f"INSERT OR REPLACE INTO call_metrics (line_id, {', '.join(values)}) "
            f"VALUES (?, {', '.join('?' for _ in values)})",
            (line_id, *values.values()),
        )
