"""ARCHITECTURE_V2.md section 15: one set of rule tests run against every file in
clinics/. Adding a clinic adds its tests."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.clinics import clock
from app.clinics.config import WEEKDAYS, load_clinic_config
from app.clinics.registry import SEED_CLINICS_DIR
from app.clinics.schedule import AlreadyBooked, SlotTaken, SqliteSchedule
from app.clinics.store import ClinicStore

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
