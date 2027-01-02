"""The nine tools (ARCHITECTURE_V2.md section 7).

Every tool is tool(store, line, args). The store is already open and is the only
way to patient data, so no tool can reach another clinic. `say` is a short
sentence the agent can speak.
"""

import json
import re
import secrets
from datetime import date, datetime, timedelta
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from app.agent.matching import (
    DAY_AND_MONTH_WORDS,
    clean_name,
    doctor_by_name,
    doctors_for_reason,
    parse_day,
    part_of_day_matches,
    spoken_phone,
    words,
)
from app.agent.safety import emergency_message
from app.clinics import clock
from app.clinics.config import ClinicConfig
from app.clinics.faults import calendar_is_offline, schedule_for
from app.clinics.registry import get_clinic, load_clinics
from app.clinics.schedule import (
    START_FORMAT,
    AlreadyBooked,
    CalendarUnavailable,
    SlotTaken,
    WriteOutcomeUnknown,
)
from app.clinics.store import ClinicStore
from app.lines import service as lines
from app.lines.models import Line
from app.services.intake_service import normalize_dob, normalize_us_phone, validate_dob

DRAFT_TTL = timedelta(minutes=5)
MAX_FAILED_LOOKUPS = 5
MAX_SLOTS = 3
MAX_TEXT = 300


# --- arguments ---------------------------------------------------------------
# Every field has a default, so a missing value becomes an "invalid" answer the
# agent can act on, not an error. Unknown arguments are dropped.


DOB_HELP = "Date of birth exactly as the caller said it, year included. Never change it."
PHONE_HELP = "US phone number: only the digits the caller said. Never add, drop or guess one."
OWN_PHONE_HELP = PHONE_HELP + " Leave empty to use the number they are calling from."
NAME_HELP = " name. Leave empty if patient is caller and there is caller ID."
PATIENT = {"enum": ["caller", "someone_else"]}
PATIENT_HELP = "Whether the patient is the caller or someone else"


class Args(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)


class FindSlotsArgs(Args):
    reason: str = Field("", description="Why the caller wants a new visit, in their words. Leave empty when moving an existing visit.")
    day: str = Field("", description="A weekday, 'today', 'tomorrow', 'January 7' or YYYY-MM-DD. Pass the day the caller named, even if they then changed the body part.")
    part_of_day: str = Field("", description="morning, afternoon or evening")
    doctor: str = Field("", description="Doctor's last name, if the caller asked for one")


class PrepareBookingArgs(Args):
    slot_id: str = Field("", description="slot_id from find_slots")
    patient: str = Field("", description=PATIENT_HELP, json_schema_extra=PATIENT)
    first_name: str = Field("", description="Patient's first" + NAME_HELP)
    last_name: str = Field("", description="Patient's last" + NAME_HELP)
    dob: str = Field("", description=DOB_HELP)
    phone: str = Field("", description=OWN_PHONE_HELP)
    reason: str = Field("", description="Reason for the visit")


class IdentityArgs(Args):
    first_name: str = Field("", description="Patient's first name")
    last_name: str = Field("", description="Patient's last name")
    dob: str = Field("", description=DOB_HELP)


class FindAppointmentArgs(Args):
    patient: str = Field("", description=PATIENT_HELP, json_schema_extra=PATIENT)
    first_name: str = Field("", description="Patient's first" + NAME_HELP)
    last_name: str = Field("", description="Patient's last" + NAME_HELP)
    dob: str = Field("", description=DOB_HELP)


class PrepareChangeArgs(Args):
    action: str = Field("", description="reschedule or cancel", json_schema_extra={"enum": ["reschedule", "cancel"]})
    slot_id: str = Field("", description="New slot_id from find_slots, when rescheduling")
    doctor: str = Field("", description="Doctor of the visit to change, if the caller has more than one")


class ConfirmArgs(Args):
    draft_id: str = Field("", description="draft_id from prepare_booking or prepare_change")


class PatientDetailsArgs(IdentityArgs):
    code: str = Field("", description="Security code, if the caller gives one")


class CallbackArgs(Args):
    first_name: str = Field("", description="Caller's first name. Leave empty if there is caller ID.")
    phone: str = Field("", description="Number to call back. " + OWN_PHONE_HELP)
    reason: str = Field("", description="What they need, in one short sentence")
    topic: str = Field("", description="One or two words, for example billing")


class SuggestClinicArgs(Args):
    need: str = Field("", description="What the caller is looking for")


class SwitchLineArgs(Args):
    clinic_name: str = Field("", description="Name of the clinic the caller asked for")


# --- helpers -----------------------------------------------------------------


def _result(status: str, say: str, **extra) -> dict:
    return {"status": status, "say": say, **extra}


def _when(start_at: str) -> str:
    moment = datetime.strptime(start_at, START_FORMAT)
    hour = moment.strftime("%I").lstrip("0")
    return f"{moment.strftime('%A')}, {moment.strftime('%B')} {moment.day} at {hour}:{moment.strftime('%M %p')}"


def _spoken_date(value: str) -> str:
    day = date.fromisoformat(value)
    return f"{day.strftime('%B')} {day.day}, {day.year}"


def _doctor_name(config: ClinicConfig, doctor_id: str) -> str:
    doctor = config.doctor(doctor_id)
    return doctor.name if doctor else "the doctor"


def _slot_item(slot) -> dict:
    return {"slot_id": slot.slot_id, "doctor": slot.doctor_name, "when": _when(slot.start_at)}


def _listed(items) -> str:
    return "; ".join(f"{i['when']} with {i['doctor']}" for i in items)


def _unavailable() -> dict:
    return _result(
        "calendar_unavailable",
        "I can't check the calendar right now. I can take your name and number so the front desk calls you back.",
    )


def _emergency(message: str) -> dict:
    return _result("emergency", message)


_SPELLED = {" ": "space", "-": "hyphen", "'": "apostrophe", "\u2019": "apostrophe", ".": "period"}


def _spelled(name: str) -> str:
    return ", ".join(_SPELLED.get(c, c.upper()) for c in name)


def _grouped(phone: str) -> str:
    """"2 1 2, 5 5 5, 0 1 7 7", so a voice says single digits."""
    return ", ".join(" ".join(group) for group in (phone[:3], phone[3:6], phone[6:]))


def _dob(value: str) -> Optional[str]:
    parsed = normalize_dob(value or "")
    return parsed if parsed and validate_dob(parsed, today=clock.utcnow().date()) else None


def _age_on(dob: str, day: date) -> int:
    born = date.fromisoformat(dob)
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


def _drop_unconfirmed_drafts(store: ClinicStore, line: Line) -> None:
    """A read-back the caller has moved on from can no longer be confirmed.

    Confirmed drafts hold their result and stay, so a repeated confirm answers the same.
    """
    store.execute("DELETE FROM drafts WHERE line_id = ? AND json_extract(payload_json, '$.result') IS NULL", (line.id,))


def _new_draft(store: ClinicStore, line: Line, action: str, payload: dict, review_reason: Optional[str]) -> str:
    _drop_unconfirmed_drafts(store, line)
    draft_id = secrets.token_urlsafe(12)
    store.execute(
        "INSERT INTO drafts (id, line_id, action, payload_json, batch_id, review_reason, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            draft_id,
            line.id,
            action,
            json.dumps(payload),
            line.batch_id,
            review_reason,
            clock.stamp(clock.utcnow() + DRAFT_TTL),
        ),
    )
    return draft_id


def _file_review(store: ClinicStore, line: Line, kind: str, reason_code: str, payload: dict, phone: str) -> str:
    review_id = secrets.token_urlsafe(12)
    store.execute(
        "INSERT INTO reviews (id, line_id, visitor_id, kind, reason_code, payload_json, callback_phone, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            review_id,
            line.id,
            line.visitor_id,
            kind,
            reason_code,
            json.dumps(payload),
            phone,
            clock.stamp(clock.utcnow()),
        ),
    )
    return review_id


def _other_slots(schedule, doctor_id: str) -> list:
    return [_slot_item(s) for s in schedule.open_slots(doctor_id=doctor_id)[:MAX_SLOTS]]


def _patient_name(line: Line, args):
    """(first, last, came from caller ID), or None when the model did not say who
    the patient is on a line where that decides whose name is used.

    For "caller" the caller ID wins over whatever name the model sends.
    """
    patient = args.patient.strip().lower()
    has_caller_id = bool(line.caller_first_name)
    if patient not in ("caller", "someone_else") and (patient or has_caller_id):
        return None
    if patient == "caller" and has_caller_id:
        return line.caller_first_name, line.caller_last_name, True
    return clean_name(args.first_name), clean_name(args.last_name), False


def _ask_who() -> dict:
    return _result("invalid", "Is this visit for you or for someone else?", fields=["patient"])


# Words that say someone wants a visit, or which one, but not what is wrong.
_NO_MEDICAL_CONTENT = DAY_AND_MONTH_WORDS | set(
    """a an and another appointment appointments as at be before book booked booking can cancel change changing
    could current date day different dr doctor earlier existing follow followup for from get got have her his i
    id im instead is it its just later like me move moved moving my need new next of on one or other our please
    previous reschedule rescheduled rescheduling same schedule see slot that the their this time to today
    tomorrow up upcoming visit want we week with would morning afternoon evening""".split()
)


def _has_medical_content(config: ClinicConfig, reason: str) -> bool:
    names = {w for d in config.doctors for w in words(d.name)}
    return any(
        w not in _NO_MEDICAL_CONTENT and w not in names and not re.fullmatch(r"\d+(st|nd|rd|th)?", w)
        for w in words(reason)
    )


def _doctors_of_upcoming_visit(schedule, config: ClinicConfig, line: Line):
    """(doctors, None), or (None, the answer to give) when the line does not say which visit."""
    ask = _result("invalid", "What is the visit for?", fields=["reason"])
    if not line.verified_patient_id:
        return None, ask
    visits = schedule.find(line.verified_patient_id)
    if len(visits) > 1:
        listed = [{"doctor": _doctor_name(config, v["doctor_id"]), "when": _when(v["start_at"])} for v in visits]
        return None, _result("which_visit", f"You have {_listed(listed)}. Which visit do you mean?", visits=listed)
    doctor = config.doctor(visits[0]["doctor_id"]) if visits else None
    return ([doctor], None) if doctor else (None, ask)


def _day_asked_for(day_filter, today: date) -> date:
    """The first date the caller's words allow, or today for a day already past."""
    ahead = (today + timedelta(days=n) for n in range(366))
    return next((d for d in ahead if day_filter(d)), today)


# --- tools -------------------------------------------------------------------


def find_slots(store: ClinicStore, line: Line, args: FindSlotsArgs) -> dict:
    # Looking for times again means the last read-back is no longer what the caller wants.
    _drop_unconfirmed_drafts(store, line)
    urgent = emergency_message(args.reason)
    if urgent:
        return _emergency(urgent)
    config = get_clinic(store.clinic_id)
    schedule = schedule_for(store, config, line.visitor_id)

    reason = args.reason.strip()
    # Once a visit is verified, "reschedule my appointment" names no complaint.
    if line.verified_patient_id and not _has_medical_content(config, reason):
        reason = ""
    if args.doctor:
        doctors = doctor_by_name(config, args.doctor)
    elif reason:
        doctors = doctors_for_reason(config, reason)
    else:
        try:
            doctors, answer = _doctors_of_upcoming_visit(schedule, config, line)
        except CalendarUnavailable:
            return _unavailable()
        if answer:
            return answer
    if not doctors and not reason:
        return _result("invalid", "I don't have a doctor by that name here. Which doctor did you mean?", fields=["doctor"])
    if not doctors:
        treats = sorted({t for d in config.doctors for t in d.treats})
        return _result(
            "not_treated_here",
            f"I don't see that among what {config.name} treats: {', '.join(treats)}.",
        )

    today = clock.local_today(config.timezone)
    understood, day_filter = parse_day(args.day, today)
    if not understood:
        return _result("none", "I didn't catch which day you meant. Which day would you like?")

    def right_part(slot):
        return part_of_day_matches(args.part_of_day, slot.start.hour)

    try:
        theirs = [s for s in schedule.open_slots(include_short_notice=True) if s.doctor_id in {d.id for d in doctors}]
    except CalendarUnavailable:
        return _unavailable()

    every = [s for s in theirs if (day_filter is None or day_filter(s.start.date())) and right_part(s)]
    full = day_filter is not None and not every
    if full:
        # The nearest other openings, keeping the part of day if anything has it.
        target = _day_asked_for(day_filter, today)
        pool = [s for s in theirs if right_part(s)] or theirs
        pool = [s for s in pool if not s.short_notice] or pool
        nearest = sorted(pool, key=lambda s: (abs((s.start.date() - target).days), s.start))[:MAX_SLOTS]
        every = sorted(nearest, key=lambda s: s.start)

    lead = "I don't have anything open then. The nearest I have are" if full else "I have"
    extra = {"requested_day_full": True} if full else {}
    normal = [_slot_item(s) for s in every if not s.short_notice][:MAX_SLOTS]
    if normal:
        return _result("ok", f"{lead} {_listed(normal)}.", slots=normal, **extra)
    short = [_slot_item(s) for s in every if s.short_notice][:MAX_SLOTS]
    if short:
        return _result(
            "review_only",
            f"{lead} {_listed(short)}, but that is short notice, so the front desk has to approve it first.",
            slots=short,
            **extra,
        )
    return _result("none", "I don't have anything matching that. Would another day or time work?")


def prepare_booking(store: ClinicStore, line: Line, args: PrepareBookingArgs) -> dict:
    urgent = emergency_message(args.reason)
    if urgent:
        return _emergency(urgent)
    config = get_clinic(store.clinic_id)
    # "already_booked" below says a patient exists. Once lookups are locked, refuse
    # everyone alike, so this can't be used to keep probing.
    if line.failed_lookups >= MAX_FAILED_LOOKUPS:
        return _result("invalid", f"I can't take a booking on this call. {config.handoff}")
    schedule = schedule_for(store, config, line.visitor_id)

    who = _patient_name(line, args)
    if who is None:
        return _ask_who()
    first, last, named_by_caller_id = who
    dob = _dob(args.dob)
    # A full number the caller gave replaces the one they are calling from.
    phone = normalize_us_phone(spoken_phone(args.phone)) or line.caller_phone
    missing = [
        label
        for label, value in (("first name", first), ("last name", last), ("date of birth", dob), ("phone number", phone))
        if not value
    ]
    if missing:
        say = f"I need a valid {', '.join(missing)}."
        heard = len(re.sub(r"\D", "", spoken_phone(args.phone)))
        if not phone and 0 < heard < 10:
            say += f" I only heard {heard} digits of the phone number, so please say the whole number again."
        return _result("invalid", say, fields=missing)

    try:
        slot = schedule.slot(args.slot_id)
        if slot is None:
            return _result("invalid", "That isn't an open time. Let me look up the times again.")
        if not schedule.is_free(slot):
            return _result("slot_taken", "That time has just been taken.", slots=_other_slots(schedule, slot.doctor_id))

        review_reason = "short_notice" if slot.short_notice else None
        age = _age_on(dob, slot.start.date())
        limits = config.booking.patient_age
        if not limits.min <= age <= limits.max:
            margin = config.review.age_margin_years
            if not limits.min - margin <= age <= limits.max + margin:
                return _result(
                    "age_not_accepted",
                    f"I'm sorry, {config.name} sees patients aged {limits.min} to {limits.max}.",
                )
            review_reason = "age_margin"

        patient = store.find_patient(first, last, dob)
        if patient and any(a["doctor_id"] == slot.doctor_id for a in schedule.find(patient["id"])):
            # This confirms the patient exists, so it counts toward the lookup limit.
            lines.record_failed_lookup(line)
            return _result(
                "already_booked",
                f"There is already an upcoming visit with {slot.doctor_name}. I can reschedule it instead.",
            )
    except CalendarUnavailable:
        return _unavailable()

    draft_id = _new_draft(
        store,
        line,
        "book",
        {
            "first_name": first,
            "last_name": last,
            "dob": dob,
            "phone": phone,
            "doctor_id": slot.doctor_id,
            "start_at": slot.start_at,
            "reason": args.reason[:MAX_TEXT],
        },
        review_reason,
    )
    approval = " The front desk has to approve this one." if review_reason else ""
    # Only what was heard is spelled out: caller ID was never misheard.
    spelled = "" if named_by_caller_id else (
        f" First name spelled {_spelled(first)}. Last name spelled {_spelled(last)}."
    )
    if phone == line.caller_phone:
        number = f"the number you're calling from, ending {phone[-4:]}"
    else:
        number = f"phone number {_grouped(phone)}"
    return _result(
        "read_back",
        f"Let me read that back: {first} {last}.{spelled} Born {_spoken_date(dob)}, {slot.doctor_name} on "
        f"{_when(slot.start_at)}, {number}.{approval} Is that right?",
        draft_id=draft_id,
        needs_review=bool(review_reason),
    )


def _no_match(line: Line, config: ClinicConfig, named_by_caller_id: bool) -> dict:
    # One wording for every miss, so it never says which detail was wrong.
    again = "Could you spell your last name for me?"
    if named_by_caller_id:
        again = "If the visit is under a different name, tell me that name and spell it."
    follow_up = again if line.failed_lookups == 1 else config.handoff
    return _result("no_match", f"I couldn't find an upcoming visit under those details. {follow_up}")


def find_my_appointment(store: ClinicStore, line: Line, args: FindAppointmentArgs) -> dict:
    config = get_clinic(store.clinic_id)
    if line.failed_lookups >= MAX_FAILED_LOOKUPS:
        return _result("locked", f"I can't look up any more visits on this call. {config.handoff}")
    who = _patient_name(line, args)
    if who is None:
        return _ask_who()
    first, last, named_by_caller_id = who
    dob = _dob(args.dob)
    # Asked for before anything is searched, so the answer is the same whether or not the patient exists.
    missing = [
        (field, label)
        for field, label, value in (
            ("first_name", "first name", first), ("last_name", "last name", last), ("dob", "date of birth", dob)
        )
        if not value
    ]
    if missing:
        return _result(
            "invalid",
            f"I need the {', '.join(label for _, label in missing)} to find the visit.",
            fields=[field for field, _ in missing],
        )
    schedule = schedule_for(store, config, line.visitor_id)
    try:
        patient = store.find_patient(first, last, dob)
        # Asked even without a patient, so an outage looks the same for everyone.
        visits = schedule.find(patient["id"] if patient else 0)
    except CalendarUnavailable:
        return _unavailable()
    if not visits:
        lines.record_failed_lookup(line)
        return _no_match(line, config, named_by_caller_id)

    lines.set_verified_patient(line, patient["id"])
    items = [{"doctor": _doctor_name(config, v["doctor_id"]), "when": _when(v["start_at"])} for v in visits]
    return _result("ok", f"I found {_listed(items)}.", visits=items)


def prepare_change(store: ClinicStore, line: Line, args: PrepareChangeArgs) -> dict:
    config = get_clinic(store.clinic_id)
    not_verified = _result("not_verified", "First I need your name and date of birth to find the visit.")
    if not line.verified_patient_id:
        return not_verified
    action = args.action.strip().lower()
    if action not in ("reschedule", "cancel"):
        return _result("invalid", "Would you like to reschedule or cancel?")
    schedule = schedule_for(store, config, line.visitor_id)

    try:
        visits = schedule.find(line.verified_patient_id)
        if not visits:
            return not_verified
        slot = None
        if action == "reschedule":
            slot = schedule.slot(args.slot_id)
            if slot is None:
                return _result("invalid", "I need a new time first. Which day would you like?")
            if not schedule.is_free(slot):
                return _result("slot_taken", "That time is taken.", slots=_other_slots(schedule, slot.doctor_id))
        if args.doctor:
            ids = {d.id for d in doctor_by_name(config, args.doctor)}
            visits = [v for v in visits if v["doctor_id"] in ids]
        elif slot is not None and any(v["doctor_id"] == slot.doctor_id for v in visits):
            visits = [v for v in visits if v["doctor_id"] == slot.doctor_id]
    except CalendarUnavailable:
        return _unavailable()

    if len(visits) != 1:
        return _result("which_visit", "Which visit do you mean? Tell me the doctor's name.")
    visit = visits[0]
    current = f"your visit with {_doctor_name(config, visit['doctor_id'])} on {_when(visit['start_at'])}"
    payload = {
        "appointment_id": visit["id"],
        "patient_id": line.verified_patient_id,
        "old_start_at": visit["start_at"],
        "doctor_id": slot.doctor_id if slot else visit["doctor_id"],
        "start_at": slot.start_at if slot else visit["start_at"],
    }
    review_reason = "short_notice" if slot is not None and slot.short_notice else None
    draft_id = _new_draft(store, line, action, payload, review_reason)
    if slot is None:
        say = f"Just to check: cancel {current}?"
    else:
        say = f"Just to check: move {current} to {_when(slot.start_at)} with {slot.doctor_name}?"
    if review_reason:
        say += " The front desk has to approve this one."
    return _result("read_back", say, draft_id=draft_id, needs_review=bool(review_reason))


SENT_SAY = "The front desk will review this and call you back at the number you gave."


def _review_for_draft(store, line, action: str, payload: dict, reason_code: str) -> dict:
    data = {"action": action, **payload}
    phone = payload.get("phone")
    if action != "book":
        patient = store.one("SELECT * FROM patients WHERE id = ?", (payload["patient_id"],))
        phone = patient["phone"]
        data.update(first_name=patient["first_name"], last_name=patient["last_name"], dob=patient["dob"])
    if action == "book":
        data = {
            "action": action,
            "doctor_id": payload["doctor_id"],
            "start_at": payload["start_at"],
            "reason": payload["reason"],
            "patient": {k: payload[k] for k in ("first_name", "last_name", "dob", "phone")},
        }
    _file_review(store, line, "booking", reason_code, data, phone)
    return _result("sent_for_review", SENT_SAY)


def _write_draft(store, line, config, schedule, draft) -> dict:
    """Carry out a confirmed draft. Raises the schedule's errors."""
    action, payload = draft["action"], json.loads(draft["payload_json"])
    review_reason = draft["review_reason"]

    if action == "cancel":
        # Reading first means an outage is reported before anything is attempted.
        if not any(v["id"] == payload["appointment_id"] for v in schedule.find(payload["patient_id"])):
            return _result("expired", "That visit is no longer on the calendar.")
        schedule.cancel(payload["appointment_id"])
        return _result("done", "That visit is cancelled.")

    slot = schedule.slot(f"{payload['doctor_id']}@{payload['start_at']}")
    if slot is None or not schedule.is_free(slot):
        return _result(
            "slot_taken",
            "I'm sorry, that time is no longer open.",
            slots=_other_slots(schedule, payload["doctor_id"]),
        )
    # The slot may have moved inside the notice window since it was read back.
    if slot.short_notice:
        review_reason = review_reason or "short_notice"
    if review_reason:
        return _review_for_draft(store, line, action, payload, review_reason)

    with store.transaction():
        if action == "reschedule":
            schedule.move(payload["appointment_id"], slot.doctor_id, slot.start_at)
        else:
            patient = store.find_patient(payload["first_name"], payload["last_name"], payload["dob"])
            patient_id = (
                patient["id"]
                if patient
                else store.add_patient(payload["first_name"], payload["last_name"], payload["dob"], payload["phone"])
            )
            schedule.book(patient_id, slot.doctor_id, slot.start_at, payload["reason"])
    verb = "moved" if action == "reschedule" else "booked"
    return _result("done", f"You're {verb} for {_when(slot.start_at)} with {slot.doctor_name}.")


def confirm(store: ClinicStore, line: Line, args: ConfirmArgs) -> dict:
    config = get_clinic(store.clinic_id)
    draft = store.one("SELECT * FROM drafts WHERE id = ? AND line_id = ?", (args.draft_id, line.id))
    expired = _result("expired", "I need to set that up again. Let me check the details once more.")
    if draft is None:
        return expired
    payload = json.loads(draft["payload_json"])
    if "result" in payload:  # confirmed twice: same answer, no second write
        return payload["result"]
    if draft["expires_at"] <= clock.stamp(clock.utcnow()):
        return expired
    if draft["batch_id"] and draft["batch_id"] == line.batch_id:
        return _result("too_soon", "Please read the details back and wait for a yes before confirming.")
    if draft["action"] != "book" and line.verified_patient_id != payload["patient_id"]:
        return expired

    schedule = schedule_for(store, config, line.visitor_id)
    try:
        result = _write_draft(store, line, config, schedule, draft)
    except CalendarUnavailable:
        return _unavailable()
    except SlotTaken:
        return _result("slot_taken", "I'm sorry, that time has just been taken.")
    except AlreadyBooked:
        return _result("already_booked", "There is already an upcoming visit with that doctor. I can reschedule it.")
    except LookupError:
        return expired
    except WriteOutcomeUnknown:
        result = _review_for_draft(store, line, draft["action"], payload, "outcome_unknown")

    if result["status"] in ("done", "sent_for_review"):
        store.execute(
            "UPDATE drafts SET payload_json = ? WHERE id = ?",
            (json.dumps({**payload, "result": result}), draft["id"]),
        )
    return result


def get_patient_details(store: ClinicStore, line: Line, args: PatientDetailsArgs) -> dict:
    # Until the security code ships (section 10, extra A) nothing is looked up.
    return _result(
        "code_required",
        "I can only share that with a security code, and I can't check codes on this line yet.",
    )


def request_callback(store: ClinicStore, line: Line, args: CallbackArgs) -> dict:
    urgent = emergency_message(args.reason, args.topic)
    if urgent:
        return _emergency(urgent)
    first = clean_name(args.first_name) or line.caller_first_name
    phone = normalize_us_phone(spoken_phone(args.phone)) or line.caller_phone
    if not first or not phone:
        return _result("invalid", "I need your first name and a 10-digit phone number.")
    reason_code = "calendar_offline" if calendar_is_offline(line.visitor_id, store.clinic_id) else "callback_requested"
    payload = {"first_name": first, "reason": args.reason[:MAX_TEXT], "topic": args.topic[:60]}
    if line.caller_first_name and first.casefold() == line.caller_first_name.casefold():
        payload["last_name"] = line.caller_last_name
    _file_review(store, line, "callback", reason_code, payload, phone)
    number = "on the number you're calling from" if phone == line.caller_phone else "at the number you gave"
    return _result("sent_for_review", f"I've asked the front desk to call you back {number}.")


_STOP = {
    "a", "an", "and", "the", "for", "of", "to", "is", "there", "clinic", "practice", "doctor", "dr", "me", "my",
    "i", "need", "want", "someone", "who", "can", "see", "any", "all", "ages", "care", "visits", "visit", "up",
    "with", "that", "do", "you", "have", "one", "find", "looking", "place",
}
_CHILD_WORDS = {"child", "children", "childrens", "kid", "kids", "pediatric", "pediatrics", "pediatrician", "baby"}


def _need_score(config: ClinicConfig, need: str) -> int:
    said = {w for w in words(need) if w not in _STOP}
    score = 3 * len(doctors_for_reason(config, need))
    about = set(words(f"{config.name} {config.summary}")) | {
        w for d in config.doctors for w in words(d.specialty)
    }
    score += len(said & about - _STOP)
    if said & _CHILD_WORDS and config.booking.patient_age.max <= 17:
        score += 5
    return score


def suggest_clinic(store: ClinicStore, line: Line, args: SuggestClinicArgs) -> dict:
    """Reads the public part of each config only."""
    scored = [
        (_need_score(config, args.need), config)
        for config in load_clinics().values()
        if config.id != line.clinic_id
    ]
    best = [c for score, c in sorted(scored, key=lambda item: -item[0]) if score > 0][:2]
    if not best:
        return _result("none", "I don't know of another clinic on this network for that.")
    found = [{"name": c.name, "summary": c.summary} for c in best]
    say = " Or ".join(f"{c['name']}: {c['summary']}." for c in found)
    return _result("ok", f"{say} I can switch you there.", clinics=found)


def _match_clinic(requested: str) -> list:
    said = [w for w in words(requested) if w not in {"the", "clinic", "practice", "to", "please"}]
    if not said:
        return []
    clinics = load_clinics().values()
    exact = [c for c in clinics if words(c.name) == words(requested) or c.id == requested.strip().lower()]
    return exact or [c for c in clinics if set(said) <= set(words(c.name))]


def switch_line(store: ClinicStore, line: Line, args: SwitchLineArgs) -> dict:
    matches = _match_clinic(args.clinic_name)
    if len(matches) != 1:
        return _result("unknown_clinic", "I don't have a clinic by that name on this network. Which clinic did you mean?")
    target = matches[0]
    if target.id == line.clinic_id:
        return _result("already_here", f"You're already talking to {target.name}.")
    # Section 3: a switch is a hang-up and a new line, never a change of this one.
    lines.end_line(line.id, outcome="switched")
    line.status = "ended"
    return _result("switching", f"One moment, connecting you to {target.name}.", to=target.id)


TOOLS = {
    "find_slots": (find_slots, "Look up open appointment times. To move a visit, leave reason empty."),
    "prepare_booking": (
        prepare_booking,
        "Call as soon as a time is chosen and you have the details. Returns the sentence to read back. Writes nothing.",
    ),
    "find_my_appointment": (
        find_my_appointment,
        "Find the caller's own upcoming visit by name and date of birth. Use this first when they ask what you have on file.",
    ),
    "prepare_change": (
        prepare_change,
        "Set up a reschedule or cancel after find_my_appointment. Writes nothing.",
    ),
    "confirm": (confirm, "Carry out a prepared draft, only after the caller said yes to the read-back."),
    "get_patient_details": (
        get_patient_details,
        "Records beyond the upcoming visit, such as past visits or notes. Not for visit times.",
    ),
    "request_callback": (
        request_callback,
        "Ask the front desk to call back: upset caller, wants a person, calendar down, or nothing else fits.",
    ),
    "suggest_clinic": (
        suggest_clinic,
        "Find another clinic, only for a need missing from what this clinic treats. Call it without asking the caller first.",
    ),
    "switch_line": (switch_line, "Move the caller to another clinic, only after they agree."),
}
