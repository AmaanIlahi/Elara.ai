"""TEST_CASES.md, "Webhook and limits". HOOK-06 is in test_lines.py."""

import json

import pytest
from fastapi.testclient import TestClient

from app.agent.prompt import FIRST_MESSAGE, SYSTEM_PROMPT
from app.agent.tools import TOOLS, FindSlotsArgs
from app.agent.webhook import find_line_id
from app.clinics.store import PlatformStore
from app.core.config import settings
from app.core.limiter import limiter
from app.lines import stream
from app.main import app
from tests.v2.conftest import JANE, visitor_rows

URL = "/api/v1/lines/webhook"
SECRET = {"X-Vapi-Secret": "s3cret"}


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setattr(settings, "vapi_webhook_secret", "s3cret")


def _line(client, clinic_id="hudson-ortho"):
    return client.post("/api/v1/lines", json={"clinic_id": clinic_id}).json()["line_id"]


def _body(line_id, *calls):
    return {
        "message": {
            "type": "tool-calls",
            "call": {"id": "call-1", "assistantOverrides": {"metadata": {"line_id": line_id}}},
            "toolCallList": list(calls),
        }
    }


def _function(name, arguments, call_id="t1"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def _results(response):
    assert response.status_code == 200, response.text
    return [{**r, "result": json.loads(r["result"])} for r in response.json()["results"]]


@pytest.mark.parametrize("headers", [{}, {"X-Vapi-Secret": "wrong"}])
def test_hook_01_bad_secret(client, monkeypatch, headers):
    line_id = _line(client)
    ran = []
    monkeypatch.setitem(TOOLS, "find_slots", (lambda *a: ran.append(1), "x"))
    response = client.post(URL, json=_body(line_id, _function("find_slots", {})), headers=headers)
    assert response.status_code == 401 and ran == []


def test_hook_01_no_secret_configured_fails_closed(client, monkeypatch):
    monkeypatch.setattr(settings, "vapi_webhook_secret", None)
    assert client.post(URL, json=_body("x"), headers=SECRET).status_code == 401


def test_hook_02_arguments_as_an_object(client):
    body = _body(_line(client), _function("find_slots", {"reason": "knee"}))
    [result] = _results(client.post(URL, json=body, headers=SECRET))
    assert (result["name"], result["toolCallId"], result["result"]["status"]) == ("find_slots", "t1", "ok")


def test_hook_03_arguments_as_a_json_string(client):
    body = _body(_line(client), _function("find_slots", json.dumps({"reason": "knee"})))
    assert _results(client.post(URL, json=body, headers=SECRET))[0]["result"]["status"] == "ok"


def test_hook_02_v1_shape_and_call_metadata(client):
    line_id = _line(client)
    body = {
        "message": {
            "type": "tool-calls",
            "call": {"metadata": {"line_id": line_id}},
            "toolCallList": [{"id": "t1", "name": "find_slots", "parameters": {"reason": "knee"}}],
        }
    }
    assert _results(client.post(URL, json=body, headers=SECRET))[0]["result"]["status"] == "ok"


def _message_with(place, line_id):
    values = {"line_id": line_id}
    return {
        "call.assistantOverrides.variableValues": {"call": {"assistantOverrides": {"variableValues": values}}},
        "call.artifact.variableValues": {"call": {"artifact": {"variableValues": values}}},
        "message.artifact.variableValues": {"artifact": {"variableValues": values}},
    }[place]


@pytest.mark.parametrize(
    "place",
    ["call.assistantOverrides.variableValues", "call.artifact.variableValues", "message.artifact.variableValues"],
)
def test_the_line_is_found_in_variable_values(client, place):
    message = {**_message_with(place, _line(client)), "type": "tool-calls",
               "toolCallList": [_function("find_slots", {"reason": "knee"})]}
    assert _results(client.post(URL, json={"message": message}, headers=SECRET))[0]["result"]["status"] == "ok"


def test_metadata_is_used_when_variable_values_has_no_line_id():
    other = {"variableValues": {"clinic_name": "Hudson"}}
    message = {"call": {"assistantOverrides": {**other, "metadata": {"line_id": "from-metadata"}}, "artifact": other},
               "artifact": other}
    assert find_line_id(message, {}) == "from-metadata"


def test_the_line_id_is_never_part_of_what_the_model_reads():
    assert "line_id" not in SYSTEM_PROMPT and "line_id" not in FIRST_MESSAGE


def test_hook_04_unknown_tool(client):
    body = _body(_line(client), _function("drop_tables", {}, "abc"))
    [result] = _results(client.post(URL, json=body, headers=SECRET))
    assert result["toolCallId"] == "abc" and result["result"]["status"] == "error"


def test_hook_05_one_failing_tool_does_not_stop_the_others(client, monkeypatch):
    def broken(store, line, args: FindSlotsArgs):
        raise RuntimeError("PRIVATE details in a traceback")

    monkeypatch.setitem(TOOLS, "find_slots", (broken, "x"))
    body = _body(
        _line(client),
        _function("find_slots", {"reason": "knee"}, "a"),
        _function("suggest_clinic", {"need": "rash"}, "b"),
        _function("find_slots", "{not json", "c"),
    )
    response = client.post(URL, json=body, headers=SECRET)
    assert [r["result"]["status"] for r in _results(response)] == ["error", "ok", "error"]
    assert "PRIVATE" not in response.text and "Traceback" not in response.text


def test_hook_08_report_without_latency_numbers(client):
    line_id = _line(client)
    report = {"message": {"type": "end-of-call-report", "endedReason": "customer-ended-call",
                          "call": {"metadata": {"line_id": line_id}}}}
    assert client.post(URL, json=report, headers=SECRET).status_code == 200
    with PlatformStore() as platform:
        line = platform.one("SELECT * FROM lines WHERE id = ?", (line_id,))
        metrics = platform.all("SELECT * FROM call_metrics")
    assert (line["status"], line["outcome"]) == ("ended", "customer-ended-call")
    for row in metrics:
        assert row["turn_latency_p50_ms"] is None and row["cost"] is None


def test_hook_09_ending_a_line_keeps_bookings_and_reviews(client, open_call):
    call = open_call("hudson-ortho")
    slots = call("find_slots", reason="knee")["slots"]
    call.book(slots[0]["slot_id"])
    call.verify()
    call("request_callback", first_name="Jane", phone=JANE["phone"], reason="bill")
    assert call("prepare_change", action="cancel")["status"] == "read_back"
    report = {"message": {"type": "end-of-call-report", "call": {"metadata": {"line_id": call.line_id}}}}
    client.post(URL, json=report, headers=SECRET)
    with PlatformStore() as platform:
        line = platform.one("SELECT * FROM lines WHERE id = ?", (call.line_id,))
    assert line["status"] == "ended" and line["verified_patient_id"] is None
    assert visitor_rows("hudson-ortho", "drafts") == []
    assert len(visitor_rows("hudson-ortho", "appointments")) == 1
    assert len(visitor_rows("hudson-ortho", "reviews")) == 1


def test_hook_07_a_booking_survives_a_restart(open_call):
    call = open_call("hudson-ortho")
    call.book(call.slot("knee"))
    limiter.reset()
    with TestClient(app):  # runs the startup maintenance, as a fresh process would
        pass
    assert open_call("hudson-ortho").verify()["status"] == "ok"


def test_sse_replays_the_events_then_ends(client, open_call, monkeypatch):
    monkeypatch.setattr(stream, "POLL_SECONDS", 0.01)
    call = open_call("hudson-ortho")
    call("find_slots", reason="knee")
    call("switch_line", clinic_name="Clearview")
    response = client.get(f"/api/v1/lines/{call.line_id}/events")
    assert response.headers["content-type"].startswith("text/event-stream")
    data = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert [d["kind"] for d in data] == ["tool", "tool", "switch", "end"]
    assert data[0]["tool"] == "find_slots" and isinstance(data[0]["ms"], int)
    resumed = client.get(f"/api/v1/lines/{call.line_id}/events", headers={"Last-Event-ID": str(data[1]["id"])})
    assert resumed.text.count("data: ") == 2
    assert client.get("/api/v1/lines/nope/events").status_code == 404


def test_every_v2_route_has_a_limit_or_is_exempt():
    from app.agent.webhook import router as webhook_router
    from app.lines.routes import router as lines_router
    from app.reviews.routes import router as reviews_router

    covered = set(limiter._route_limits) | set(limiter._exempt_routes)
    for router in (webhook_router, lines_router, reviews_router):
        for route in router.routes:
            assert f"{route.endpoint.__module__}.{route.endpoint.__name__}" in covered, route.path
