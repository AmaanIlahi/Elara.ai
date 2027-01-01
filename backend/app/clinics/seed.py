"""Synthetic demo data from backend/seed/<clinic_id>.json.

Dates are day offsets from today, and the data is rebuilt once a day, so the demo
never goes stale.
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from app.clinics import clock
from app.clinics.config import WEEKDAYS, ClinicConfig
from app.clinics.store import ClinicStore

SEED_DIR = Path(__file__).resolve().parents[2] / "seed"


def load_seed(clinic_id: str) -> Optional[dict]:
    path = SEED_DIR / f"{clinic_id}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_start(config: ClinicConfig, doctor_id: str, day_offset: int, time_index: int) -> Optional[str]:
    """The doctor's visit nearest the offset, moving further from today past closed days."""
    doctor = config.doctor(doctor_id)
    if doctor is None:
        return None
    step = -1 if day_offset < 0 else 1
    current = clock.local_today(config.timezone) + timedelta(days=day_offset)
    for _ in range(60):
        weekday = WEEKDAYS[current.weekday()]
        if weekday in doctor.days and current.isoformat() not in config.closed_dates:
            return f"{current.isoformat()}T{doctor.times[time_index % len(doctor.times)]}"
        current += timedelta(days=step)
    return None


def _seed_is_current(store: ClinicStore, today: date, tz: str) -> bool:
    row = store.one("SELECT max(created_at) AS latest FROM patients WHERE is_seed = 1")
    if not row or not row["latest"]:
        return False
    seeded = datetime.strptime(row["latest"], "%Y-%m-%dT%H:%M:%S%z")
    return seeded.astimezone(ZoneInfo(tz)).date() == today


def apply_seed(store: ClinicStore, config: ClinicConfig) -> None:
    seed = load_seed(config.id)
    if seed is None:
        return
    today = clock.local_today(config.timezone)
    with store.transaction():
        if _seed_is_current(store, today, config.timezone):
            return
        now = clock.stamp(clock.utcnow())
        store.execute("DELETE FROM appointments WHERE is_seed = 1")
        store.execute("DELETE FROM reviews WHERE is_seed = 1")

        for person in seed["patients"]:
            key = (person["first_name"], person["last_name"], person["dob"])
            row = store.one(
                "SELECT id FROM patients WHERE is_seed = 1 AND first_name = ? AND last_name = ? AND dob = ?", key
            )
            visited = 1 if person.get("visited") else 0
            note = person.get("last_visit_note")
            if row:
                patient_id = row["id"]
                store.execute(
                    "UPDATE patients SET phone = ?, visited = ?, last_visit_note = ?, created_at = ? WHERE id = ?",
                    (person["phone"], visited, note, now, patient_id),
                )
            else:
                patient_id = store.add_patient(*key, person["phone"])
                store.execute(
                    "UPDATE patients SET is_seed = 1, visited = ?, last_visit_note = ? WHERE id = ?",
                    (visited, note, patient_id),
                )
            for visit in person.get("appointments", []):
                start_at = resolve_start(config, visit["doctor_id"], visit["day_offset"], visit.get("time_index", 0))
                if start_at is None:
                    continue
                # OR IGNORE: a visitor may already hold that slot.
                store.execute(
                    "INSERT OR IGNORE INTO appointments "
                    "(patient_id, doctor_id, start_at, reason, status, is_seed, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 1, ?)",
                    (
                        patient_id,
                        visit["doctor_id"],
                        start_at,
                        visit.get("reason", ""),
                        "done" if visit["day_offset"] < 0 else "booked",
                        now,
                    ),
                )

        for index, review in enumerate(seed.get("reviews", [])):
            payload = dict(review["payload"])
            if "day_offset" in review:
                start_at = resolve_start(config, payload["doctor_id"], review["day_offset"], review.get("time_index", 0))
                if start_at is None:
                    continue
                payload["start_at"] = start_at
            if "dob_days_ago" in payload.get("patient", {}):
                patient = dict(payload["patient"])
                patient["dob"] = (today - timedelta(days=patient.pop("dob_days_ago"))).isoformat()
                payload["patient"] = patient
            store.execute(
                "INSERT INTO reviews (id, kind, reason_code, payload_json, callback_phone, is_seed, created_at) "
                "VALUES (?, ?, ?, ?, ?, 1, ?)",
                (
                    f"seed-{config.id}-{index}",
                    review["kind"],
                    review["reason_code"],
                    json.dumps(payload),
                    review.get("callback_phone"),
                    now,
                ),
            )
