import copy
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.agent.runner import run_tool_calls
from app.clinics import clock
from app.clinics.registry import get_clinic
from app.clinics.store import ClinicStore
from app.lines import service
from app.main import app

# Tuesday 5 January 2027, 10:00 in New York.
NOW = datetime(2027, 1, 5, 15, 0, tzinfo=timezone.utc)

# The example file from ARCHITECTURE_V2.md section 5: the clinic added at runtime.
LITTLE_OAKS = {
    "id": "little-oaks-pediatrics",
    "name": "Little Oaks Pediatrics",
    "summary": "Checkups and sick visits for children up to 17",
    "timezone": "America/New_York",
    "address": "120 Example Street, Brooklyn, NY",
    "phone": "(212) 555-0144",
    "greeting": "Thanks for calling Little Oaks Pediatrics. How can I help?",
    "hours": {
        "mon": ["09:00", "17:00"],
        "tue": ["09:00", "17:00"],
        "wed": ["09:00", "17:00"],
        "thu": ["09:00", "17:00"],
        "fri": ["09:00", "15:00"],
    },
    "closed_dates": ["2027-01-01", "2027-01-18"],
    "booking": {"min_notice_hours": 2, "max_days_ahead": 45, "patient_age": {"min": 0, "max": 17}},
    "review": {"age_margin_years": 1, "short_notice": True},
    "doctors": [
        {
            "id": "okafor",
            "name": "Dr. Ada Okafor",
            "specialty": "Pediatrics",
            "treats": ["checkup", "fever", "cough", "rash", "ear pain", "vaccines"],
            "days": ["mon", "tue", "thu"],
            "times": ["09:00", "09:30", "10:00", "14:00", "14:30"],
            "visit_minutes": 30,
            "accepts_new_patients": True,
        }
    ],
    "faq": [
        {"q": "parking", "a": "Street parking only."},
        {"q": "what to bring", "a": "Insurance card and vaccine record."},
    ],
    "handoff": "Please call the front desk during opening hours.",
}


class Clock:
    def __init__(self):
        self.now = NOW

    def set(self, moment):
        self.now = moment


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(clock, "utcnow", lambda: fake.now)
    return fake


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def little_oaks():
    return copy.deepcopy(LITTLE_OAKS)


@pytest.fixture
def add_clinic(temp_data_dir):
    """Drop a clinic file into DATA_DIR/clinics, as an operator would."""

    def add(data, name=None, raw=None):
        folder = temp_data_dir / "clinics"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name or data['id']}.json"
        path.write_text(raw if raw is not None else json.dumps(data), encoding="utf-8")
        return path

    return add


# --- helpers for driving tools on a line --------------------------------------

VISITOR_A = "a" * 32
VISITOR_B = "b" * 32

JANE = {"first_name": "Jane", "last_name": "Rowe", "dob": "1990-03-04", "phone": "212-555-0177"}
OTTO = {"first_name": "Otto", "last_name": "Vance", "dob": "1984-07-19", "phone": "212-555-0178"}


class Call:
    """One open line. call("tool", arg=...) returns that tool's result."""

    def __init__(self, clinic_id, visitor=VISITOR_A):
        self.clinic_id = clinic_id
        self.line_id = service.open_line(get_clinic(clinic_id), visitor, "test-client").id

    def __call__(self, tool, batch=None, **args):
        return run_tool_calls(self.line_id, [{"id": "c1", "name": tool, "arguments": args}], batch)[0]["result"]

    def slot(self, reason, **args):
        found = self("find_slots", reason=reason, **args)
        assert found["status"] == "ok", found
        return found["slots"][0]["slot_id"]

    def prepare(self, slot_id, person=JANE, reason="visit"):
        return self("prepare_booking", slot_id=slot_id, reason=reason, **person)

    def book(self, slot_id, person=JANE, reason="visit"):
        prepared = self.prepare(slot_id, person, reason)
        assert prepared["status"] == "read_back", prepared
        return self("confirm", draft_id=prepared["draft_id"])

    def verify(self, person=JANE):
        identity = {k: person[k] for k in ("first_name", "last_name", "dob")}
        return self("find_my_appointment", **identity)


@pytest.fixture
def open_call():
    return Call


def rows(clinic_id, sql, params=()):
    with ClinicStore(clinic_id) as store:
        return [dict(r) for r in store.all(sql, params)]


def visitor_rows(clinic_id, table):
    """Rows that are not seed data. Drafts only ever come from visitors."""
    where = "" if table == "drafts" else " WHERE is_seed = 0"
    return rows(clinic_id, f"SELECT * FROM {table}{where}")
