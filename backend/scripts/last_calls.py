"""Print the last calls: clinic, outcome, length, cost and latencies.

    python scripts/last_calls.py

Reads platform.db in DATA_DIR, which holds no names, phone numbers or transcripts.
Line ids are not printed, because one is enough to act on a line. Lines older than
24 hours have already been deleted.
"""

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
if __name__ == "__main__":
    os.chdir(BACKEND)  # so .env and ./data are found, before settings are read

from app.clinics.store import PlatformStore  # noqa: E402

LATENCIES = ("turn", "model", "voice", "transcriber", "endpointing")


def _number(value, pattern: str = "{:.0f}") -> str:
    return "-" if value is None else pattern.format(value)


def report(count: int = 5) -> str:
    with PlatformStore() as platform:
        rows = platform.all(
            "SELECT l.clinic_id, l.status, l.outcome, l.started_at AS line_started, m.* FROM lines l "
            "LEFT JOIN call_metrics m ON m.line_id = l.id ORDER BY l.started_at DESC, l.rowid DESC LIMIT ?",
            (count,),
        )
    if not rows:
        return "No calls yet."
    blocks = []
    for row in rows:
        seconds, cost = row["seconds"], row["cost"]
        per_minute = cost * 60 / seconds if cost is not None and seconds else None
        lines = [
            f"{row['line_started']}  {row['clinic_id']}  {row['outcome'] or row['status']}",
            f"  seconds {_number(seconds)}  cost {_number(cost, '${:.4f}')}  per minute {_number(per_minute, '${:.4f}')}",
            f"  interruptions: user {_number(row['user_interruptions'])}  assistant {_number(row['assistant_interruptions'])}",
        ]
        for name in LATENCIES:
            lines.append(
                f"  {name:<12} p50 {_number(row[f'{name}_latency_p50_ms']):>6} ms"
                f"  p95 {_number(row[f'{name}_latency_p95_ms']):>6} ms"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


if __name__ == "__main__":
    print(report())
