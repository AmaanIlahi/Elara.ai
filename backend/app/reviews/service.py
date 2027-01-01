"""Listing and deciding reviews. Nothing here is reachable from an agent tool."""

import json
from typing import Optional

from app.clinics import clock
from app.clinics.config import ClinicConfig
from app.clinics.faults import schedule_for
from app.clinics.schedule import AlreadyBooked, CalendarUnavailable, SlotTaken, WriteOutcomeUnknown
from app.clinics.store import ClinicStore

REASONS = {
    "age_margin": "The patient's age is just outside this clinic's limit.",
    "short_notice": "Short notice: inside the booking notice window.",
    "calendar_offline": "The calendar was offline, so the caller needs a call back.",
    "callback_requested": "The caller asked for someone to call back.",
    "outcome_unknown": "The calendar did not answer. Check whether the change was made.",
}


class ReviewNotFound(Exception):
    pass


class ReviewConflict(Exception):
    """Already decided the other way."""


def _visible(row, visitor_id: Optional[str]) -> bool:
    return bool(row["is_seed"]) or (visitor_id is not None and row["visitor_id"] == visitor_id)


def _public(config: ClinicConfig, row) -> dict:
    payload = json.loads(row["payload_json"])
    patient = payload.get("patient") or payload
    doctor = config.doctor(payload.get("doctor_id", ""))
    name = " ".join(filter(None, (patient.get("first_name"), patient.get("last_name"))))
    return {
        "id": row["id"],
        "kind": row["kind"],
        "action": payload.get("action", "book") if row["kind"] == "booking" else "callback",
        "reason_code": row["reason_code"],
        "reason": REASONS.get(row["reason_code"], row["reason_code"]),
        "patient_name": name,
        "doctor": doctor.name if doctor else None,
        "requested_start": payload.get("start_at"),
        "note": payload.get("reason", ""),
        "callback_phone": row["callback_phone"],
        "status": row["status"],
        "created_at": row["created_at"],
        "decided_at": row["decided_at"],
    }


def list_reviews(store: ClinicStore, config: ClinicConfig, visitor_id: Optional[str]) -> list:
    rows = store.all(
        "SELECT * FROM reviews WHERE is_seed = 1 OR visitor_id = ? ORDER BY created_at DESC, id", (visitor_id,)
    )
    return [_public(config, row) for row in rows]


def _book(store, schedule, payload: dict) -> Optional[str]:
    """Write an approved request. Returns why it could not be done, or None."""
    action = payload.get("action", "book")
    if action == "cancel":
        if any(v["id"] == payload["appointment_id"] for v in schedule.find(payload["patient_id"])):
            schedule.cancel(payload["appointment_id"])
        return None

    doctor_id, start_at = payload["doctor_id"], payload["start_at"]
    if action == "book":
        person = payload["patient"]
        patient = store.find_patient(person["first_name"], person["last_name"], person["dob"])
    else:
        patient = {"id": payload["patient_id"]}
    # The change may already be there, for example after a write that timed out.
    if patient and any(
        v["doctor_id"] == doctor_id and v["start_at"] == start_at for v in schedule.find(patient["id"])
    ):
        return None

    slot = schedule.slot(f"{doctor_id}@{start_at}", any_notice=True)
    if slot is None:
        return "That time has passed or is no longer offered."
    if not schedule.is_free(slot):
        return "That time has since been booked by someone else."
    if action == "reschedule":
        schedule.move(payload["appointment_id"], doctor_id, start_at)
    else:
        patient_id = (
            patient["id"]
            if patient
            else store.add_patient(person["first_name"], person["last_name"], person["dob"], person["phone"])
        )
        schedule.book(patient_id, doctor_id, start_at, payload.get("reason", ""))
    return None


def decide(store: ClinicStore, config: ClinicConfig, review_id: str, visitor_id: Optional[str], decision: str) -> dict:
    """decision is "approve" or "decline". A problem leaves the review pending."""
    wanted = "approved" if decision == "approve" else "declined"
    schedule = schedule_for(store, config, visitor_id)
    problem = None
    try:
        with store.transaction():
            row = store.one("SELECT * FROM reviews WHERE id = ?", (review_id,))
            if row is None or not _visible(row, visitor_id):
                raise ReviewNotFound()
            if row["status"] != "pending":
                if row["status"] != wanted:
                    raise ReviewConflict(row["status"])
                return {"ok": True, "status": wanted}
            if wanted == "approved" and row["kind"] == "booking":
                problem = _book(store, schedule, json.loads(row["payload_json"]))
            if problem is None:
                store.execute(
                    "UPDATE reviews SET status = ?, decided_at = ? WHERE id = ?",
                    (wanted, clock.stamp(clock.utcnow()), review_id),
                )
    except CalendarUnavailable:
        problem = "The calendar is offline. Try again when it is back."
    except WriteOutcomeUnknown:
        problem = "The calendar did not answer. Check it before trying again."
    except SlotTaken:
        problem = "That time has since been booked by someone else."
    except AlreadyBooked:
        problem = "This patient already has an upcoming visit with that doctor."
    except LookupError:
        problem = "The visit being changed is no longer on the calendar."
    if problem:
        return {"ok": False, "status": "pending", "message": problem}
    return {"ok": True, "status": wanted}
