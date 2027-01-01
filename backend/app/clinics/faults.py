"""Calendar failure handling (ARCHITECTURE_V2.md section 14).

FaultySchedule simulates an outage. ResilientSchedule applies the timeout rules:
a read is retried once, a write is never retried.
"""

import sqlite3
from typing import Optional

from app.clinics import clock
from app.clinics.config import ClinicConfig
from app.clinics.schedule import (
    CalendarUnavailable,
    ScheduleSource,
    SqliteSchedule,
    WriteOutcomeUnknown,
)
from app.clinics.store import ClinicStore, PlatformStore

CALENDAR_OFFLINE = "calendar_offline"


class FaultySchedule(ScheduleSource):
    """Raises what a real outage would. Nothing reaches the wrapped source."""

    def _down(self, *args, **kwargs):
        raise CalendarUnavailable("simulated outage")

    def __init__(self, source: ScheduleSource):
        self.source = source

    open_slots = book = move = cancel = find = slot = is_free = _down


class ResilientSchedule(ScheduleSource):
    def __init__(self, source: ScheduleSource):
        self.source = source

    def _read(self, name, *args, **kwargs):
        for attempt in (1, 2):
            try:
                return getattr(self.source, name)(*args, **kwargs)
            except TimeoutError:
                if attempt == 2:
                    raise CalendarUnavailable("read timed out twice")
            except sqlite3.OperationalError as error:
                # sqlite gave up waiting for a lock after its 2 s timeout.
                if "locked" not in str(error) or attempt == 2:
                    raise CalendarUnavailable(type(error).__name__)
            except (sqlite3.Error, OSError) as error:
                raise CalendarUnavailable(type(error).__name__)

    def _write(self, name, *args):
        try:
            return getattr(self.source, name)(*args)
        except TimeoutError:
            # The first attempt may have worked, so it is never sent again.
            raise WriteOutcomeUnknown(name)
        except sqlite3.IntegrityError:
            raise
        except (sqlite3.Error, OSError) as error:
            # A locked database (sqlite's own 2 s timeout) lands here too; nothing was written.
            raise CalendarUnavailable(type(error).__name__)

    def open_slots(self, doctor_id=None, day=None, include_short_notice=False):
        return self._read("open_slots", doctor_id=doctor_id, day=day, include_short_notice=include_short_notice)

    def find(self, patient_id):
        return self._read("find", patient_id)

    def slot(self, slot_id, any_notice=False):
        return self._read("slot", slot_id, any_notice=any_notice)

    def is_free(self, slot):
        return self._read("is_free", slot)

    def book(self, patient_id, doctor_id, start_at, reason):
        return self._write("book", patient_id, doctor_id, start_at, reason)

    def move(self, appointment_id, doctor_id, start_at):
        return self._write("move", appointment_id, doctor_id, start_at)

    def cancel(self, appointment_id):
        return self._write("cancel", appointment_id)


def calendar_is_offline(visitor_id: Optional[str], clinic_id: str) -> bool:
    if not visitor_id:
        return False
    with PlatformStore() as platform:
        return (
            platform.one(
                "SELECT 1 FROM faults WHERE visitor_id = ? AND clinic_id = ? AND kind = ?",
                (visitor_id, clinic_id, CALENDAR_OFFLINE),
            )
            is not None
        )


def set_calendar_offline(visitor_id: str, clinic_id: str, offline: bool) -> None:
    with PlatformStore() as platform:
        if offline:
            platform.execute(
                "INSERT OR REPLACE INTO faults (visitor_id, clinic_id, kind, created_at) VALUES (?, ?, ?, ?)",
                (visitor_id, clinic_id, CALENDAR_OFFLINE, clock.stamp(clock.utcnow())),
            )
        else:
            platform.execute(
                "DELETE FROM faults WHERE visitor_id = ? AND clinic_id = ? AND kind = ?",
                (visitor_id, clinic_id, CALENDAR_OFFLINE),
            )


def schedule_for(store: ClinicStore, config: ClinicConfig, visitor_id: Optional[str]) -> ScheduleSource:
    """The calendar as this visitor sees it for this clinic."""
    source: ScheduleSource = SqliteSchedule(store, config)
    if calendar_is_offline(visitor_id, config.id):
        source = FaultySchedule(source)
    return ResilientSchedule(source)
