"""Schedules (ARCHITECTURE_V2.md section 14).

Tools reach the calendar only through ScheduleSource. Today there is one
implementation, on the clinic's SQLite file. Open slots are not stored: they are
computed from the config minus booked appointments.

Appointment times are stored as clinic-local "YYYY-MM-DDTHH:MM".
"""

import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import List, Optional
from zoneinfo import ZoneInfo

from app.clinics import clock
from app.clinics.config import WEEKDAYS, ClinicConfig
from app.clinics.store import ClinicStore

START_FORMAT = "%Y-%m-%dT%H:%M"


class CalendarUnavailable(Exception):
    """The calendar cannot be read or written right now."""


class WriteOutcomeUnknown(Exception):
    """A write timed out: it may or may not have happened. Never retry it."""


class SlotTaken(Exception):
    pass


class AlreadyBooked(Exception):
    """The patient already has an upcoming visit with this doctor."""


@dataclass(frozen=True)
class Slot:
    doctor_id: str
    doctor_name: str
    start: datetime  # aware, in the clinic's timezone
    short_notice: bool = False

    @property
    def start_at(self) -> str:
        return self.start.strftime(START_FORMAT)

    @property
    def slot_id(self) -> str:
        return f"{self.doctor_id}@{self.start_at}"


def clinic_is_open(config: ClinicConfig, now: datetime) -> bool:
    local = now.astimezone(ZoneInfo(config.timezone))
    hours = config.hours.get(WEEKDAYS[local.weekday()])
    if not hours or local.date().isoformat() in config.closed_dates:
        return False
    return hours[0] <= local.strftime("%H:%M") < hours[1]


class ScheduleSource(ABC):
    @abstractmethod
    def open_slots(
        self,
        doctor_id: Optional[str] = None,
        day: Optional[date] = None,
        include_short_notice: bool = False,
    ) -> List[Slot]:
        """Bookable slots, soonest first."""

    @abstractmethod
    def book(self, patient_id: int, doctor_id: str, start_at: str, reason: str) -> int:
        """Book a slot and return the appointment id."""

    @abstractmethod
    def move(self, appointment_id: int, doctor_id: str, start_at: str) -> None:
        """Reschedule in one step, so a failure keeps the old visit."""

    @abstractmethod
    def cancel(self, appointment_id: int) -> None:
        pass

    @abstractmethod
    def find(self, patient_id: int) -> List[dict]:
        """The patient's upcoming appointments, soonest first."""


class SqliteSchedule(ScheduleSource):
    def __init__(self, store: ClinicStore, config: ClinicConfig):
        self.store = store
        self.config = config

    def _local_now(self) -> datetime:
        return clock.local_now(self.config.timezone)

    def _grid(self, include_short_notice: bool, any_notice: bool = False) -> List[Slot]:
        """Every slot the config produces in the bookable window, booked or not."""
        config = self.config
        zone = ZoneInfo(config.timezone)
        now = clock.utcnow()
        today = now.astimezone(zone).date()
        notice = timedelta(hours=config.booking.min_notice_hours)
        # A slot inside the notice window needs staff approval, which only makes
        # sense while someone is at the desk.
        short_ok = any_notice or (
            include_short_notice and config.review.short_notice and clinic_is_open(config, now)
        )

        slots = []
        for offset in range(config.booking.max_days_ahead + 1):
            current = today + timedelta(days=offset)
            weekday = WEEKDAYS[current.weekday()]
            if weekday not in config.hours or current.isoformat() in config.closed_dates:
                continue
            for doctor in config.doctors:
                if weekday not in doctor.days or not doctor.accepts_new_patients:
                    continue
                for time_text in doctor.times:
                    start = datetime.combine(current, time.fromisoformat(time_text), tzinfo=zone)
                    wait = start - now  # aware subtraction: correct across clock changes
                    if wait <= timedelta(0):
                        continue
                    short = wait < notice
                    if short and not short_ok:
                        continue
                    slots.append(Slot(doctor.id, doctor.name, start, short))
        slots.sort(key=lambda s: (s.start, s.doctor_id))
        return slots

    def open_slots(self, doctor_id=None, day=None, include_short_notice=False):
        taken = {
            (row["doctor_id"], row["start_at"])
            for row in self.store.all("SELECT doctor_id, start_at FROM appointments WHERE status = 'booked'")
        }
        return [
            slot
            for slot in self._grid(include_short_notice)
            if (slot.doctor_id, slot.start_at) not in taken
            and (doctor_id is None or slot.doctor_id == doctor_id)
            and (day is None or slot.start.date() == day)
        ]

    def slot(self, slot_id: str, any_notice: bool = False) -> Optional[Slot]:
        """The slot with this id if the config produces it right now (booked or not).

        any_notice is for staff, who may approve a visit inside the notice window.
        """
        grid = self._grid(include_short_notice=True, any_notice=any_notice)
        return next((s for s in grid if s.slot_id == slot_id), None)

    def is_free(self, slot: Slot) -> bool:
        return (
            self.store.one(
                "SELECT 1 FROM appointments WHERE doctor_id = ? AND start_at = ? AND status = 'booked'",
                (slot.doctor_id, slot.start_at),
            )
            is None
        )

    def mark_past_done(self) -> None:
        """Past visits stop counting as upcoming, and their patients have now visited."""
        now = self._local_now().strftime(START_FORMAT)
        with self.store.transaction():
            self.store.execute(
                "UPDATE patients SET visited = 1 WHERE id IN "
                "(SELECT patient_id FROM appointments WHERE status = 'booked' AND start_at < ?)",
                (now,),
            )
            self.store.execute(
                "UPDATE appointments SET status = 'done' WHERE status = 'booked' AND start_at < ?", (now,)
            )

    @staticmethod
    def _conflict(error: sqlite3.IntegrityError) -> Exception:
        message = str(error)
        if "appointments.patient_id" in message:
            return AlreadyBooked()
        if "appointments.doctor_id" in message:
            return SlotTaken()
        return error

    def book(self, patient_id, doctor_id, start_at, reason):
        with self.store.transaction():
            self.mark_past_done()
            try:
                cursor = self.store.execute(
                    "INSERT INTO appointments (patient_id, doctor_id, start_at, reason, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (patient_id, doctor_id, start_at, reason, clock.stamp(clock.utcnow())),
                )
            except sqlite3.IntegrityError as error:
                raise self._conflict(error)
            return cursor.lastrowid

    def move(self, appointment_id, doctor_id, start_at):
        with self.store.transaction():
            self.mark_past_done()
            try:
                # A moved visit becomes visitor data, so the seed refresh leaves it alone.
                cursor = self.store.execute(
                    "UPDATE appointments SET doctor_id = ?, start_at = ?, is_seed = 0, created_at = ? "
                    "WHERE id = ? AND status = 'booked'",
                    (doctor_id, start_at, clock.stamp(clock.utcnow()), appointment_id),
                )
            except sqlite3.IntegrityError as error:
                raise self._conflict(error)
            if cursor.rowcount != 1:
                raise LookupError("appointment is not booked")

    def cancel(self, appointment_id):
        cursor = self.store.execute(
            "UPDATE appointments SET status = 'cancelled' WHERE id = ? AND status = 'booked'",
            (appointment_id,),
        )
        if cursor.rowcount != 1:
            raise LookupError("appointment is not booked")

    def find(self, patient_id):
        now = self._local_now().strftime(START_FORMAT)
        rows = self.store.all(
            "SELECT * FROM appointments WHERE patient_id = ? AND status = 'booked' AND start_at >= ? "
            "ORDER BY start_at",
            (patient_id, now),
        )
        return [dict(row) for row in rows]
