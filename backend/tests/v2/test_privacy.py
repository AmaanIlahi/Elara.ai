"""TEST_CASES.md, "Privacy" (unit cases)."""

import json
import logging

from app.clinics.store import PlatformStore
from tests.v2.conftest import JANE, OTTO, visitor_rows

MARIA = {"first_name": "Maria", "last_name": "Lopez", "dob": "1988-11-02"}


def test_priv_01_wrong_dob_looks_like_an_unknown_name(open_call):
    wrong_dob = open_call("hudson-ortho")("find_my_appointment", **{**MARIA, "dob": "1988-11-03"})
    unknown = open_call("hudson-ortho")("find_my_appointment", **{**MARIA, "last_name": "Nobody"})
    assert wrong_dob == unknown and wrong_dob["status"] == "no_match"
    assert open_call("hudson-ortho")("find_my_appointment", **MARIA)["status"] == "ok"


def test_priv_02_five_failures_lock_the_line(open_call):
    call = open_call("hudson-ortho")
    statuses = [call("find_my_appointment", **{**MARIA, "dob": f"1988-11-{day:02d}"})["status"] for day in range(3, 8)]
    assert statuses == ["no_match"] * 5
    assert call("find_my_appointment", **MARIA)["status"] == "locked"
    assert open_call("hudson-ortho")("find_my_appointment", **MARIA)["status"] == "ok"


def test_priv_03_details_need_a_code(open_call):
    call = open_call("hudson-ortho")
    for person in (MARIA, {**MARIA, "last_name": "Nobody"}, {**MARIA, "code": "123456"}):
        result = call("get_patient_details", **person)
        assert result["status"] == "code_required"
        assert set(result) == {"status", "say"}
        assert "Maria" not in result["say"]


def test_a_locked_line_cannot_probe_through_booking(open_call):
    call = open_call("hudson-ortho")
    slot = call.slot("knee")
    for day in range(3, 8):
        call("find_my_appointment", **{**MARIA, "dob": f"1988-11-{day:02d}"})
    real = call.prepare(slot, {**MARIA, "phone": "2125550142"})
    nobody = call.prepare(slot, JANE)
    assert real == nobody and real["status"] == "invalid"


def _secrets(*people):
    found = []
    for person in people:
        found += [person["first_name"], person["last_name"], person["dob"]]
        digits = "".join(c for c in person["phone"] if c.isdigit())
        found += [digits, person["phone"]]
    return found


def test_priv_04_no_patient_data_in_events_or_logs(client, monkeypatch, caplog, capsys):
    from app.core.config import settings

    monkeypatch.setattr(settings, "vapi_webhook_secret", "s3cret")
    line_id = client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho"}).json()["line_id"]

    def send(name, **arguments):
        body = {
            "message": {
                "type": "tool-calls",
                "call": {"assistantOverrides": {"metadata": {"line_id": line_id}}},
                "toolCallList": [{"id": "t", "function": {"name": name, "arguments": arguments}}],
            }
        }
        response = client.post("/api/v1/lines/webhook", json=body, headers={"X-Vapi-Secret": "s3cret"})
        return json.loads(response.json()["results"][0]["result"])

    identity = {k: JANE[k] for k in ("first_name", "last_name", "dob")}
    with caplog.at_level(logging.DEBUG):
        slot = send("find_slots", reason=f"knee pain, {JANE['first_name']} {JANE['dob']}")["slots"][0]["slot_id"]
        draft = send("prepare_booking", slot_id=slot, reason=f"knee, call {JANE['phone']}", **JANE)["draft_id"]
        assert send("confirm", draft_id=draft)["status"] == "done"
        assert send("find_my_appointment", **identity)["status"] == "ok"
        send("get_patient_details", code="482913", **identity)
        send("find_my_appointment", **{**identity, "last_name": OTTO["last_name"]})
        send("request_callback", first_name=OTTO["first_name"], phone=OTTO["phone"], reason="Jane Rowe bill")
        send("switch_line", clinic_name="Jane Rowe")
        send(JANE["last_name"], note=JANE["dob"])  # an unknown tool name from the model
        client.post(
            "/api/v1/lines/webhook",
            json={"message": {"type": "end-of-call-report", "endedReason": "customer-ended-call",
                              "transcript": "Jane Rowe 1990-03-04", "summary": "Rowe",
                              "call": {"metadata": {"line_id": line_id}}}},
            headers={"X-Vapi-Secret": "s3cret"},
        )

    with PlatformStore() as platform:
        dumped = "".join(
            json.dumps([dict(r) for r in platform.all(f"SELECT * FROM {table}")])
            for table in ("events", "lines", "call_metrics")
        )
    assert "searched hudson-ortho only: found for J.R." in dumped
    logs = caplog.text + "".join(capsys.readouterr())
    for secret in _secrets(JANE, OTTO) + ["482913"]:
        assert secret not in dumped, secret
        assert secret not in logs, secret
    assert visitor_rows("hudson-ortho", "appointments")
