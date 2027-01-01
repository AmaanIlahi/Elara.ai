"""TEST_CASES.md, "Isolation"."""

import inspect

from app.agent.schemas import args_model, tool_declarations
from app.agent.tools import TOOLS, SuggestClinicArgs, suggest_clinic
from app.clinics import store as store_module
from app.clinics.schedule import SqliteSchedule
from app.clinics.registry import get_clinic
from app.clinics.store import ClinicStore, PlatformStore
from app.lines import service
from tests.v2.conftest import JANE, visitor_rows


def test_iso_01_booking_at_one_clinic_is_unknown_at_another(open_call):
    hudson = open_call("hudson-ortho")
    assert hudson.book(hudson.slot("knee pain"))["status"] == "done"
    assert open_call("clearview-derm").verify(JANE)["status"] == "no_match"


def test_iso_02_same_doctor_id_and_time_at_two_clinics():
    for clinic_id in ("hudson-ortho", "clearview-derm"):
        with ClinicStore(clinic_id) as store:
            patient = store.add_patient("Jane", "Rowe", "1990-03-04", "2125550177")
            SqliteSchedule(store, get_clinic(clinic_id)).book(patient, "chen", "2027-01-08T09:00", "x")
    for clinic_id in ("hudson-ortho", "clearview-derm"):
        assert len(visitor_rows(clinic_id, "appointments")) == 1


def test_iso_03_a_clinic_id_argument_is_ignored(open_call, monkeypatch):
    call = open_call("clearview-derm")
    opened = []
    real = store_module.ClinicStore.__init__

    def spy(self, clinic_id):
        opened.append(clinic_id)
        real(self, clinic_id)

    monkeypatch.setattr(store_module.ClinicStore, "__init__", spy)
    result = call("find_slots", reason="rash", clinic_id="hudson-ortho", clinic="hudson-ortho")
    assert result["status"] == "ok"
    assert {s["doctor"] for s in result["slots"]} <= {"Dr. James Wilson", "Dr. Priya Nair"}
    assert opened == ["clearview-derm"]


def test_iso_04_only_switch_line_takes_a_clinic():
    assert len(TOOLS) == 9
    takes_clinic = set()
    for name, (function, _) in TOOLS.items():
        assert list(inspect.signature(function).parameters) == ["store", "line", "args"], name
        if any("clinic" in field for field in args_model(function).model_fields):
            takes_clinic.add(name)
    assert takes_clinic == {"switch_line"}
    assert {
        d["name"] for d in tool_declarations() if any("clinic" in p for p in d["parameters"]["properties"])
    } == {"switch_line"}


def test_iso_05_a_draft_from_another_line_and_clinic(open_call):
    hudson = open_call("hudson-ortho")
    draft = hudson.prepare(hudson.slot("knee pain"))["draft_id"]
    assert open_call("clearview-derm")("confirm", draft_id=draft)["status"] == "expired"
    assert open_call("hudson-ortho")("confirm", draft_id=draft)["status"] == "expired"
    for clinic_id in ("hudson-ortho", "clearview-derm"):
        assert visitor_rows(clinic_id, "appointments") == []


def test_iso_06_unknown_ended_or_missing_line(open_call, frozen_clock):
    ended = open_call("hudson-ortho")
    service.end_line(ended.line_id)
    assert ended("find_slots", reason="knee")["status"] == "line_closed"
    for line_id in ("nope", "", None):
        from app.agent.runner import run_tool_calls

        result = run_tool_calls(line_id, [{"id": "1", "name": "find_slots", "arguments": {}}])
        assert result[0]["result"]["status"] == "line_closed"
    from datetime import timedelta

    stale = open_call("hudson-ortho")
    frozen_clock.set(frozen_clock.now + timedelta(minutes=11))
    assert stale("find_slots", reason="knee")["status"] == "line_closed"


def test_iso_07_suggest_clinic_opens_no_clinic_database(open_call, monkeypatch):
    call = open_call("hudson-ortho")
    with PlatformStore() as platform:
        line = service.get_line(platform, call.line_id)
    with ClinicStore("hudson-ortho") as store:

        def forbidden(*args, **kwargs):
            raise AssertionError("suggest_clinic opened a database")

        monkeypatch.setattr(store_module.Database, "__init__", forbidden)
        result = suggest_clinic(store, line, SuggestClinicArgs(need="a weird mole"))
    assert result["status"] == "ok" and result["clinics"][0]["name"] == "Clearview Dermatology"
    assert set(result["clinics"][0]) == {"name", "summary"}


def test_iso_08_verification_does_not_follow_a_switch(open_call):
    hudson = open_call("hudson-ortho")
    assert hudson.book(hudson.slot("knee pain"))["status"] == "done"
    assert hudson.verify()["status"] == "ok"
    assert hudson("switch_line", clinic_name="Clearview")["status"] == "switching"
    clearview = open_call("clearview-derm")
    assert clearview("prepare_change", action="cancel")["status"] == "not_verified"
