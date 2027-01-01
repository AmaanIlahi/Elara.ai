"""TEST_CASES.md, "Calendar failure"."""

import pytest

from app.clinics.faults import set_calendar_offline
from app.clinics.schedule import SqliteSchedule
from tests.v2.conftest import JANE, OTTO, VISITOR_A, VISITOR_B, visitor_rows


def offline(clinic_id="hudson-ortho", visitor=VISITOR_A, value=True):
    set_calendar_offline(visitor, clinic_id, value)


def test_fail_01_offline_offers_no_slot(open_call):
    offline()
    result = open_call("hudson-ortho")("find_slots", reason="knee")
    assert result["status"] == "calendar_unavailable"
    assert "slots" not in result


def test_fail_02_other_clinics_keep_working(open_call):
    offline()
    call = open_call("clearview-derm")
    assert call.book(call.slot("rash"))["status"] == "done"


def test_fail_03_offline_between_prepare_and_confirm(open_call):
    call = open_call("hudson-ortho")
    draft = call.prepare(call.slot("knee"))["draft_id"]
    offline()
    assert call("confirm", draft_id=draft)["status"] == "calendar_unavailable"
    assert visitor_rows("hudson-ortho", "appointments") == []
    assert visitor_rows("hudson-ortho", "patients") == []


def _flaky(monkeypatch, name, failures):
    attempts = []
    real = getattr(SqliteSchedule, name)

    def wrapper(self, *args, **kwargs):
        attempts.append(1)
        if len(attempts) <= failures:
            raise TimeoutError()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(SqliteSchedule, name, wrapper)
    return attempts


def test_fail_04_a_read_is_retried_once(open_call, monkeypatch):
    call = open_call("hudson-ortho")
    attempts = _flaky(monkeypatch, "open_slots", 1)
    assert call("find_slots", reason="knee")["status"] == "ok"
    assert len(attempts) == 2


def test_fail_04_a_read_that_keeps_timing_out_is_unavailable(open_call, monkeypatch):
    call = open_call("hudson-ortho")
    attempts = _flaky(monkeypatch, "open_slots", 5)
    assert call("find_slots", reason="knee")["status"] == "calendar_unavailable"
    assert len(attempts) == 2


def test_fail_05_a_write_timeout_is_not_retried(open_call, monkeypatch):
    call = open_call("hudson-ortho")
    draft = call.prepare(call.slot("knee"))["draft_id"]
    attempts = _flaky(monkeypatch, "book", 5)
    assert call("confirm", draft_id=draft)["status"] == "sent_for_review"
    assert call("confirm", draft_id=draft)["status"] == "sent_for_review"
    assert len(attempts) == 1
    [review] = visitor_rows("hudson-ortho", "reviews")
    assert review["reason_code"] == "outcome_unknown"


def test_fail_06_the_switch_affects_one_visitor(open_call):
    offline()
    call = open_call("hudson-ortho", VISITOR_B)
    assert call.book(call.slot("knee"), OTTO)["status"] == "done"


def test_fail_07_routing_and_callbacks_work_while_offline(open_call):
    offline()
    call = open_call("hudson-ortho")
    assert call("suggest_clinic", need="a rash")["status"] == "ok"
    assert call("request_callback", first_name="Jane", phone=JANE["phone"], reason="book")["status"] == (
        "sent_for_review"
    )
    assert visitor_rows("hudson-ortho", "reviews")[0]["reason_code"] == "calendar_offline"
    assert call("switch_line", clinic_name="Clearview")["status"] == "switching"


def test_fail_08_back_online_without_a_restart(open_call):
    offline()
    call = open_call("hudson-ortho")
    assert call("find_slots", reason="knee")["status"] == "calendar_unavailable"
    offline(value=False)
    assert call("find_slots", reason="knee")["status"] == "ok"


def test_offline_lookups_answer_the_same_for_everyone(open_call):
    call = open_call("hudson-ortho")
    call("find_slots", reason="knee")
    offline()
    known = call("find_my_appointment", first_name="Maria", last_name="Lopez", dob="1988-11-02")
    unknown = call("find_my_appointment", first_name="No", last_name="Body", dob="1988-11-02")
    assert known == unknown and known["status"] == "calendar_unavailable"


def test_fault_route(client):
    url = "/api/v1/clinics/hudson-ortho/faults"
    assert client.post(url, json={"calendar_offline": True}).status_code == 400
    ok = client.post(url, json={"calendar_offline": True}, headers={"X-Visitor-Id": VISITOR_A})
    assert ok.json() == {"clinic_id": "hudson-ortho", "calendar_offline": True}
    # Opening a line afterwards must not clear the switch.
    line = client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho"}, headers={"X-Visitor-Id": VISITOR_A})
    from app.agent.runner import run_tool_calls

    [result] = run_tool_calls(line.json()["line_id"], [{"id": "1", "name": "find_slots", "arguments": {"reason": "knee"}}])
    assert result["result"]["status"] == "calendar_unavailable"
    missing = client.post("/api/v1/clinics/nope/faults", json={"calendar_offline": True})
    assert missing.status_code == 404
