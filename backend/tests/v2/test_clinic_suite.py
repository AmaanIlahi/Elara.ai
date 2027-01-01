"""ARCHITECTURE_V2.md section 15: one set of rule tests run against every file in
clinics/. Adding a clinic adds its tests."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.clinics import clock
from app.clinics.config import WEEKDAYS, load_clinic_config
from app.clinics.faults import set_calendar_offline
from app.clinics.registry import SEED_CLINICS_DIR
from app.clinics.schedule import AlreadyBooked, SlotTaken, SqliteSchedule
from app.clinics.store import ClinicStore
from tests.v2.conftest import VISITOR_A, Call

CLINIC_FILES = sorted(SEED_CLINICS_DIR.glob("*.json"))


@pytest.fixture(params=CLINIC_FILES, ids=lambda p: p.stem)
def config(request):
    return load_clinic_config(request.param)


@pytest.fixture
def store(config):
    with ClinicStore(config.id) as opened:
        yield opened


@pytest.fixture
def schedule(store, config):
    return SqliteSchedule(store, config)


def _patient(store, first="Test"):
    return store.add_patient(first, "Caller", "1990-01-01", "2125550199")


def test_no_slot_on_closed_days(config, schedule):
    for slot in schedule.open_slots(include_short_notice=True):
        assert WEEKDAYS[slot.start.weekday()] in config.hours
        assert slot.start.date().isoformat() not in config.closed_dates


def test_slots_respect_notice_and_booking_window(config, schedule):
    now = clock.utcnow()
    today = now.astimezone(ZoneInfo(config.timezone)).date()
    slots = schedule.open_slots()
    assert slots
    for slot in slots:
        assert slot.start - now >= timedelta(hours=config.booking.min_notice_hours)
        assert slot.start.date() <= today + timedelta(days=config.booking.max_days_ahead)


def test_a_slot_is_booked_once(config, store, schedule):
    slot = schedule.open_slots()[0]
    schedule.book(_patient(store, "First"), slot.doctor_id, slot.start_at, "visit")
    assert slot.slot_id not in {s.slot_id for s in schedule.open_slots()}
    with pytest.raises(SlotTaken):
        schedule.book(_patient(store, "Second"), slot.doctor_id, slot.start_at, "visit")


def test_one_upcoming_visit_per_patient_and_doctor(store, schedule):
    first = schedule.open_slots()[0]
    second = schedule.open_slots(doctor_id=first.doctor_id)[1]
    patient = _patient(store)
    schedule.book(patient, first.doctor_id, first.start_at, "visit")
    with pytest.raises(AlreadyBooked):
        schedule.book(patient, second.doctor_id, second.start_at, "visit")


def test_a_past_visit_does_not_block_a_new_one(store, schedule, frozen_clock):
    first = schedule.open_slots()[0]
    patient = _patient(store)
    schedule.book(patient, first.doctor_id, first.start_at, "visit")
    frozen_clock.set(first.start.astimezone(ZoneInfo("UTC")) + timedelta(days=1))
    later = schedule.open_slots(doctor_id=first.doctor_id)[0]
    schedule.book(patient, later.doctor_id, later.start_at, "visit")
    statuses = [r["status"] for r in store.all("SELECT status FROM appointments ORDER BY id")]
    assert statuses == ["done", "booked"]
    assert store.one("SELECT visited FROM patients WHERE id = ?", (patient,))["visited"] == 1


def test_bookings_stay_in_this_clinics_file(config, store, schedule, temp_data_dir):
    slot = schedule.open_slots()[0]
    schedule.book(_patient(store), slot.doctor_id, slot.start_at, "visit")
    assert sorted(p.name for p in (temp_data_dir / "clinics").glob("*.db")) == [f"{config.id}.db"]
    for other in CLINIC_FILES:
        if other.stem != config.id:
            with ClinicStore(other.stem) as elsewhere:
                assert elsewhere.all("SELECT * FROM patients") == []


# --- review triggers and calendar failure, through the tools ------------------


def _call(config):
    return Call(config.id)


def _born(day, age):
    return f"{day.year - age}-01-01"


def _prepare(call, slot, dob):
    return call("prepare_booking", slot_id=slot.slot_id, reason="visit",
                first_name="Test", last_name="Caller", dob=dob, phone="2125550199")


def test_age_limits_refuse_or_review(config, schedule):
    call = _call(config)
    slot = schedule.open_slots()[-1]
    limits, margin = config.booking.patient_age, config.review.age_margin_years
    for edge, step in ((limits.min, -1), (limits.max, 1)):
        outside = edge + step
        if not 0 <= outside <= 110:
            continue
        just = _prepare(call, slot, _born(slot.start, outside))
        if margin >= 1:
            assert just["status"] == "read_back" and just["needs_review"] is True
        else:
            assert just["status"] == "age_not_accepted"
        far = edge + step * (margin + 2)
        if 0 <= far <= 110:
            assert _prepare(call, slot, _born(slot.start, far))["status"] == "age_not_accepted"


def test_short_notice_needs_review(config, schedule, frozen_clock):
    doctor = config.doctors[0]
    # A visit that starts at least an hour after opening, seen one hour before.
    slot = next(
        s for s in schedule.open_slots(doctor_id=doctor.id)
        if s.start.hour * 60 + s.start.minute - 60 >= int(config.hours[WEEKDAYS[s.start.weekday()]][0][:2]) * 60 + 30
    )
    frozen_clock.set((slot.start - timedelta(hours=1)).astimezone(ZoneInfo("UTC")))
    call = _call(config)
    result = _prepare(call, slot, "1990-01-01")
    if config.review.short_notice and config.booking.min_notice_hours > 1:
        assert result["needs_review"] is True
        assert call("confirm", draft_id=result["draft_id"])["status"] == "sent_for_review"
    elif config.booking.min_notice_hours > 1:
        assert result["status"] == "invalid"


def test_calendar_offline_offers_and_books_nothing(config, schedule, store):
    call = _call(config)
    slot = schedule.open_slots()[-1]
    draft = _prepare(call, slot, "1990-01-01" if config.booking.patient_age.max >= 40 else "2020-01-01")["draft_id"]
    set_calendar_offline(VISITOR_A, config.id, True)
    # confirm first: looking for times again would delete the draft.
    assert call("confirm", draft_id=draft)["status"] == "calendar_unavailable"
    found = call("find_slots", reason=config.doctors[0].treats[0])
    assert found["status"] == "calendar_unavailable" and "slots" not in found
    assert store.all("SELECT * FROM appointments WHERE is_seed = 0") == []
