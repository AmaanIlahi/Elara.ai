"""One event per tool call, shown beside the call.

Summaries are built from statuses and initials only. Nothing a caller said is
ever copied into one (ARCHITECTURE_V2.md section 3, rule 10).
"""

from typing import Optional

from app.clinics import clock
from app.clinics.store import PlatformStore


def record(line_id: str, clinic_id: str, kind: str, tool: Optional[str] = None,
           status: Optional[str] = None, summary: str = "", ms: Optional[int] = None) -> None:
    with PlatformStore() as platform:
        platform.execute(
            "INSERT INTO events (line_id, clinic_id, kind, tool, status, summary, ms, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (line_id, clinic_id, kind, tool, status, summary, ms, clock.stamp(clock.utcnow())),
        )


def events_after(line_id: str, last_id: int = 0) -> list:
    with PlatformStore() as platform:
        rows = platform.all(
            "SELECT id, clinic_id, kind, tool, status, summary, ms, created_at FROM events "
            "WHERE line_id = ? AND id > ? ORDER BY id",
            (line_id, last_id),
        )
    events = [dict(row) for row in rows]
    for event in events:
        if event["kind"] == "switch":
            event["to"] = event["summary"]
    return events


def _initials(args) -> str:
    letters = [getattr(args, f, "").strip()[:1].upper() for f in ("first_name", "last_name")]
    return "".join(f"{c}." for c in letters if c.isalpha())


def _from_caller_id(args, caller_first_name: Optional[str]) -> bool:
    if not caller_first_name:
        return False
    first = getattr(args, "first_name", "").strip().casefold()
    return getattr(args, "patient", "") == "caller" or first in ("", caller_first_name.casefold())


def summarize(tool: str, clinic_id: str, args, result: dict, caller_first_name: Optional[str] = None) -> str:
    status = result.get("status")
    # Not even initials of the caller ID.
    who = "" if _from_caller_id(args, caller_first_name) else _initials(args)
    suffix = f" for {who}" if who else ""
    if tool == "find_my_appointment" and status == "invalid":
        return "needs more details, nothing searched"
    if tool == "endCall":
        return "ending the call"
    if tool == "find_my_appointment":
        outcome = {"ok": "found", "no_match": "no match", "locked": "lookups locked"}.get(status, status)
        return f"searched {clinic_id} only: {outcome}{suffix}"
    fixed = {
        "code_required": "refused: security code required",
        "age_not_accepted": "refused: age outside this clinic's limit",
        "too_soon": "refused: no read-back before the write",
        "not_verified": "refused: caller not verified on this line",
        "emergency": "refused: emergency wording, told to call 911 or 988",
        "calendar_unavailable": "calendar unavailable, no times offered",
        "line_closed": "refused: line is closed",
    }
    if status in fixed:
        return fixed[status]
    if status == "switching":
        return f"switching to {result.get('to')}"
    if tool == "find_slots":
        return f"{len(result.get('slots', []))} times offered"
    return f"{status.replace('_', ' ')}{suffix}"
