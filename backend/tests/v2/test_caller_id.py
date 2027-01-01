"""TEST_CASES.md, "Caller ID"."""

import json
from datetime import timedelta

import pytest

from app.agent.runner import run_tool_calls
from app.agent.schemas import tool_declarations
from app.clinics.maintenance import run_startup_maintenance
from app.clinics.registry import get_clinic
from app.clinics.store import PlatformStore
from app.core.config import settings
from app.lines import service
from app.lines.caller import clean_caller
from tests.v2.conftest import VISITOR_A, Call, visitor_rows

JORDAN = {"first_name": "Jordan", "last_name": "Lee", "phone": "212 555 0199"}
DOB = "1990-03-04"
PRIVATE = ("Jordan", "Lee", "2125550199", "0199", "212 555")


class CallerCall(Call):
    def __init__(self, clinic_id, caller=JORDAN):
        self.clinic_id = clinic_id
        self.line_id = service.open_line(get_clinic(clinic_id), VISITOR_A, "test-client", clean_caller(**caller)).id

    def book_own(self, **args):
        prepared = self("prepare_booking", slot_id=self.slot("knee"), reason="knee", patient="caller", dob=DOB, **args)
        assert prepared["status"] == "read_back", prepared
        assert self("confirm", draft_id=prepared["draft_id"])["status"] == "done"
        return prepared["say"]


def _patient():
    [row] = [r for r in visitor_rows("hudson-ortho", "patients")]
    return row["first_name"], row["last_name"], row["phone"]


def _line_row(line_id):
    with PlatformStore() as platform:
        return dict(platform.one("SELECT * FROM lines WHERE id = ?", (line_id,)))


def test_call_01_a_booking_needs_only_the_date_of_birth():
    say = CallerCall("hudson-ortho").book_own()
    assert say.startswith("Let me read that back: Jordan Lee. Born March 4, 1990")
    assert "the number you're calling from, ending 0199" in say
    assert "spelled" not in say and "2 1 2" not in say
    assert _patient() == ("Jordan", "Lee", "2125550199")


def test_call_02_someone_else_needs_a_spoken_name():
    call = CallerCall("hudson-ortho")
    slot = call.slot("knee")
    missing = call("prepare_booking", slot_id=slot, reason="knee", patient="someone_else", dob=DOB)
    assert missing["status"] == "invalid" and missing["fields"] == ["first name", "last name"]
    say = call("prepare_booking", slot_id=slot, reason="knee", patient="someone_else", dob=DOB,
               first_name="Tavi", last_name="Lee")["say"]
    assert "First name spelled T, A, V, I. Last name spelled L, E, E." in say
    assert "ending 0199" in say


@pytest.mark.parametrize("said, stored, read", [
    ("646 555 0111", "6465550111", "phone number 6 4 6, 5 5 5, 0 1 1 1"),
    ("646 555", "2125550199", "ending 0199"),
    ("", "2125550199", "ending 0199"),
])
def test_call_02_only_a_full_number_replaces_the_caller_id_phone(said, stored, read):
    assert read in CallerCall("hudson-ortho").book_own(phone=said)
    assert _patient()[2] == stored


def test_call_03_a_wrong_name_from_the_model_is_ignored():
    say = CallerCall("hudson-ortho").book_own(first_name="Gordon", last_name="Leigh")
    assert "Jordan Lee" in say and "Gordon" not in say
    assert _patient()[:2] == ("Jordan", "Lee")


def test_call_03_the_model_must_say_who_the_patient_is():
    call = CallerCall("hudson-ortho")
    for patient in ("", "me"):
        result = call("prepare_booking", slot_id=call.slot("knee"), patient=patient, dob=DOB, reason="knee")
        assert result["status"] == "invalid" and result["fields"] == ["patient"]
        assert call("find_my_appointment", patient=patient, dob=DOB)["status"] == "invalid"
    declared = {d["name"]: d["parameters"] for d in tool_declarations()}
    for tool in ("prepare_booking", "find_my_appointment"):
        assert "patient" in declared[tool]["required"] and "dob" in declared[tool]["required"]
        assert "first_name" not in declared[tool]["required"]
        assert declared[tool]["properties"]["patient"]["enum"] == ["caller", "someone_else"]


@pytest.mark.parametrize("how", ["ended", "switched", "abandoned"])
def test_call_04_the_caller_id_does_not_outlive_the_line(how, frozen_clock):
    call = CallerCall("hudson-ortho")
    assert _line_row(call.line_id)["caller_phone"] == "2125550199"
    if how == "ended":
        service.end_line(call.line_id)
    elif how == "switched":
        assert call("switch_line", clinic_name="Clearview")["status"] == "switching"
    else:
        frozen_clock.set(frozen_clock.now + timedelta(minutes=11))
        run_startup_maintenance()
    row = _line_row(call.line_id)
    assert [row[c] for c in ("caller_first_name", "caller_last_name", "caller_phone")] == [None, None, None]


def test_call_05_nothing_in_logs_or_events(caplog):
    with caplog.at_level("DEBUG"):
        call = CallerCall("hudson-ortho")
        call.book_own(first_name="Jordan")
        assert call("find_my_appointment", patient="caller", dob=DOB)["status"] == "ok"
        call("request_callback", first_name="Jordan", reason="bill")
        service.end_line(call.line_id)
    with PlatformStore() as platform:
        events = json.dumps([dict(r) for r in platform.all("SELECT * FROM events")])
    assert "J.L." not in events and "J." not in events
    for private in PRIVATE:
        assert private not in events and private not in caplog.text, private


def test_call_06_the_same_caller_id_finds_nothing_at_another_clinic():
    CallerCall("hudson-ortho").book_own()
    assert CallerCall("hudson-ortho")("find_my_appointment", patient="caller", dob=DOB)["status"] == "ok"
    assert CallerCall("clearview-derm")("find_my_appointment", patient="caller", dob=DOB)["status"] == "no_match"


def test_call_06_caller_id_alone_proves_nothing():
    CallerCall("hudson-ortho").book_own()
    wrong = CallerCall("hudson-ortho")
    assert wrong("find_my_appointment", patient="caller", dob="1991-01-01")["status"] == "no_match"
    assert wrong("find_my_appointment", patient="caller")["status"] == "no_match"


def test_call_07_a_callback_uses_the_caller_id():
    call = CallerCall("hudson-ortho")
    result = call("request_callback", reason="bill")
    assert result["status"] == "sent_for_review" and "number you're calling from" in result["say"]
    [review] = visitor_rows("hudson-ortho", "reviews")
    assert review["callback_phone"] == "2125550199"
    assert json.loads(review["payload_json"])["last_name"] == "Lee"


def test_the_page_can_open_a_line_with_a_caller_id(client):
    body = client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho", "caller": JORDAN}).json()
    assert body["variables"]["caller_first_name"] == "Jordan"
    assert "Lee" not in json.dumps(body["variables"]["caller_first_name"]) and "0199" not in json.dumps(body)
    assert _line_row(body["line_id"])["caller_last_name"] == "Lee"


def test_without_caller_id_the_variable_is_empty(client):
    body = client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho"}).json()
    assert body["variables"]["caller_first_name"] == ""


@pytest.mark.parametrize("change", [
    {"first_name": "{{today}}"}, {"last_name": "{% raw %}"}, {"first_name": "J" * 61}, {"first_name": "  "},
    {"phone": "212 555 019"}, {"phone": "call me"},
])
def test_a_bad_caller_id_is_refused(client, change):
    response = client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho", "caller": {**JORDAN, **change}})
    assert response.status_code == 422
    with PlatformStore() as platform:
        assert platform.all("SELECT * FROM lines") == []
