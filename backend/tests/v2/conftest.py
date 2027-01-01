import copy
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.clinics import clock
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
