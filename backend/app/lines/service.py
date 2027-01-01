"""Opening, resolving and ending lines."""

import hashlib
import secrets
from datetime import timedelta
from typing import Optional

from app.clinics import clock
from app.clinics.brief import build_brief
from app.clinics.config import ClinicConfig
from app.clinics.maintenance import MAX_LINE_AGE, delete_old_platform_data, refresh_clinic
from app.clinics.store import ClinicStore, PlatformStore
from app.lines.caller import CallerId
from app.lines.models import Line

DAILY_LINE_CAP = 60


class LineCapReached(Exception):
    pass


def spoken_today(config: ClinicConfig) -> str:
    today = clock.local_today(config.timezone)
    return f"{today.strftime('%A')}, {today.strftime('%B')} {today.day}, {today.year}"


def line_variables(config: ClinicConfig, caller_first_name: str = "") -> dict:
    """What fills the assistant's {{variables}}. Public config, and of the caller ID
    only the first name."""
    return {
        "clinic_name": config.name,
        "greeting": config.greeting,
        "clinic_brief": build_brief(config),
        "today": spoken_today(config),
        "caller_first_name": caller_first_name,
    }


def open_line(config: ClinicConfig, visitor_id: str, client: str, caller: Optional[CallerId] = None) -> Line:
    with PlatformStore() as platform:
        delete_old_platform_data(platform)
        with platform.transaction():
            # Counted in the database too, so a restart does not reset the daily cap.
            day_ago = clock.stamp(clock.utcnow() - timedelta(hours=24))
            used = platform.one("SELECT count(*) AS n FROM lines WHERE started_at >= ?", (day_ago,))["n"]
            if used >= DAILY_LINE_CAP:
                raise LineCapReached()
            line = Line(
                id=secrets.token_urlsafe(24),
                clinic_id=config.id,
                visitor_id=visitor_id,
                started_at=clock.stamp(clock.utcnow()),
                caller_first_name=caller.first_name if caller else None,
                caller_last_name=caller.last_name if caller else None,
                caller_phone=caller.phone if caller else None,
            )
            platform.execute(
                "INSERT INTO lines (id, clinic_id, status, visitor_id, client_key, started_at, "
                "caller_first_name, caller_last_name, caller_phone) VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?)",
                (line.id, line.clinic_id, visitor_id, hashlib.sha256(client.encode()).hexdigest()[:16], line.started_at,
                 line.caller_first_name, line.caller_last_name, line.caller_phone),
            )
    with ClinicStore(config.id) as store:
        refresh_clinic(store, config)
    return line


def get_line(platform: PlatformStore, line_id: str) -> Optional[Line]:
    if not isinstance(line_id, str) or not line_id:
        return None
    row = platform.one("SELECT * FROM lines WHERE id = ?", (line_id,))
    return Line.from_row(row) if row else None


def is_live(line: Optional[Line]) -> bool:
    if line is None or line.status != "active":
        return False
    return line.started_at >= clock.stamp(clock.utcnow() - MAX_LINE_AGE)


def record_failed_lookup(line: Line) -> None:
    line.failed_lookups += 1
    with PlatformStore() as platform:
        platform.execute("UPDATE lines SET failed_lookups = ? WHERE id = ?", (line.failed_lookups, line.id))


def set_verified_patient(line: Line, patient_id: int) -> None:
    line.verified_patient_id = patient_id
    with PlatformStore() as platform:
        platform.execute("UPDATE lines SET verified_patient_id = ? WHERE id = ?", (patient_id, line.id))


# Placeholders that VAPI's endedReason replaces. The page ends every line itself,
# often before the report arrives. "switched" and a real reason are kept.
_REPLACEABLE = ("browser_hangup", "ended")


def end_line(line_id: str, outcome: Optional[str] = None, reason: Optional[str] = None) -> bool:
    """Close a line: drop its drafts, verification and caller ID. Bookings and reviews stay.

    Safe to call twice. Returns False if there is no such line. The first outcome
    wins, except that reason (VAPI's endedReason) also replaces a placeholder.
    """
    with PlatformStore() as platform:
        line = get_line(platform, line_id)
        if line is None:
            return False
        platform.execute(
            "UPDATE lines SET status = 'ended', verified_patient_id = NULL, "
            "caller_first_name = NULL, caller_last_name = NULL, caller_phone = NULL, "
            "ended_at = COALESCE(ended_at, ?), outcome = CASE "
            "WHEN ? IS NOT NULL AND (outcome IS NULL OR outcome IN (?, ?)) THEN ? "
            "ELSE COALESCE(outcome, ?) END WHERE id = ?",
            (clock.stamp(clock.utcnow()), reason, *_REPLACEABLE, reason, outcome, line_id),
        )
    with ClinicStore(line.clinic_id) as store:
        store.execute("DELETE FROM drafts WHERE line_id = ?", (line_id,))
    return True
