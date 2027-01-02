"""Problems heard on real calls. Offline: no model, no VAPI, no network."""

import httpx
import pytest

from app.agent.runner import run_tool_calls
from app.clinics.registry import get_clinic
from app.core.config import settings
from app.lines import service
from app.lines.caller import clean_caller

from .test_voice import sync_assistant

MARIA = {"first_name": "Maria", "last_name": "Lopez", "dob": "1988-11-02"}  # one visit, with Dr. Chen (knee)
JOHN = {"first_name": "John", "last_name": "Smith", "dob": "1990-03-04"}  # one visit, with Dr. Patel


def _verified(open_call, person=MARIA):
    call = open_call("hudson-ortho")
    assert call("find_my_appointment", **person)["status"] == "ok"
    return call


# --- 1. rescheduling ---------------------------------------------------------


@pytest.mark.parametrize(
    "reason", ["", "my appointment", "reschedule", "I want to move my visit with Dr. Chen to Friday the 8th"]
)
def test_a_move_uses_the_doctor_of_the_upcoming_visit(open_call, reason):
    call = _verified(open_call)
    found = call("find_slots", reason=reason, day="friday")
    assert found["status"] == "ok", found
    assert {s["doctor"] for s in found["slots"]} == {"Dr. Sarah Chen"}
    assert all(s["when"].startswith("Friday") for s in found["slots"])
    assert "requested_day_full" not in found
    moved = call("prepare_change", action="reschedule", slot_id=found["slots"][0]["slot_id"])
    assert moved["status"] == "read_back"


def test_a_real_complaint_still_picks_its_own_doctor(open_call):
    found = _verified(open_call)("find_slots", reason="my shoulder")
    assert {s["doctor"] for s in found["slots"]} == {"Dr. Emily Patel"}


def test_with_several_visits_it_asks_which(open_call):
    call = _verified(open_call)
    booked = call.book(call.slot("shoulder"), person={**MARIA, "phone": "212-555-0142"})
    assert booked["status"] == "done", booked
    answer = call("find_slots", reason="")
    assert answer["status"] == "which_visit"
    assert {v["doctor"] for v in answer["visits"]} == {"Dr. Sarah Chen", "Dr. Emily Patel"}
    named = call("find_slots", reason="", doctor="Patel")
    assert {s["doctor"] for s in named["slots"]} == {"Dr. Emily Patel"}


def test_an_empty_reason_with_nobody_verified_asks_what_it_is_for(open_call):
    answer = open_call("hudson-ortho")("find_slots", reason="")
    assert (answer["status"], answer["fields"]) == ("invalid", ["reason"])


def test_an_unknown_doctor_with_no_reason_is_not_called_untreated(open_call):
    answer = open_call("hudson-ortho")("find_slots", reason="", doctor="Nobody")
    assert (answer["status"], answer["fields"]) == ("invalid", ["doctor"])


def test_a_full_day_offers_the_nearest_other_openings(open_call):
    # Tuesday 5 January. Dr. Patel works Monday, Tuesday and Thursday, never Friday.
    found = _verified(open_call, JOHN)("find_slots", reason="", day="friday")
    assert found["status"] == "ok" and found["requested_day_full"] is True
    assert found["say"].startswith("I don't have anything open then.")
    assert all(s["when"].startswith("Thursday, January 7") for s in found["slots"])


def test_a_full_day_keeps_the_part_of_day(open_call):
    found = _verified(open_call, JOHN)("find_slots", reason="", day="friday", part_of_day="afternoon")
    assert found["requested_day_full"] is True
    assert all(s["when"].endswith("PM") for s in found["slots"])


# --- 3. missing name or date of birth ----------------------------------------


@pytest.mark.parametrize("dob", ["", "sometime in spring", "not sure"])
def test_no_date_of_birth_is_asked_for_and_counts_nothing(open_call, dob):
    known, unknown = open_call("hudson-ortho"), open_call("hudson-ortho")
    answers = [
        known("find_my_appointment", **{**MARIA, "dob": dob}),
        unknown("find_my_appointment", **{**MARIA, "last_name": "Nobody", "dob": dob}),
    ]
    assert answers[0] == answers[1]
    assert (answers[0]["status"], answers[0]["fields"]) == ("invalid", ["dob"])
    for _ in range(8):
        assert known("find_my_appointment", **{**MARIA, "dob": dob})["status"] == "invalid"
    assert known("find_my_appointment", **MARIA)["status"] == "ok"


def test_a_missing_name_is_asked_for_without_caller_id(open_call):
    answer = open_call("hudson-ortho")("find_my_appointment", dob=MARIA["dob"])
    assert (answer["status"], answer["fields"]) == ("invalid", ["first_name", "last_name"])


def test_with_caller_id_no_name_is_needed():
    maria = clean_caller(first_name="Maria", last_name="Lopez", phone="212 555 0142")
    line = service.open_line(get_clinic("hudson-ortho"), "a" * 32, "test", maria)
    call = {"id": "c1", "name": "find_my_appointment", "arguments": {"patient": "caller", "dob": MARIA["dob"]}}
    assert run_tool_calls(line.id, [call])[0]["result"]["status"] == "ok"


def test_a_locked_line_stays_locked_even_without_a_date_of_birth(open_call):
    call = open_call("hudson-ortho")
    for day in range(3, 8):
        call("find_my_appointment", **{**MARIA, "dob": f"1988-11-{day:02d}"})
    assert call("find_my_appointment", first_name="Maria")["status"] == "locked"


# --- 5. hang up --------------------------------------------------------------


def test_the_assistant_has_the_end_call_tool():
    tools = sync_assistant.build_assistant("cred-1")["model"]["tools"]
    assert tools[-1] == {"type": "endCall"}


@pytest.mark.parametrize("line_id", ["open", "gone"])
def test_end_call_is_not_an_unknown_tool(open_call, line_id):
    line = open_call("hudson-ortho").line_id if line_id == "open" else "no-such-line"
    result = run_tool_calls(line, [{"id": "c1", "name": "endCall", "arguments": {}}])[0]["result"]
    assert result == {"status": "ok", "say": ""}


# --- 6. dead tunnel ----------------------------------------------------------


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(settings, "public_backend_base_url", "https://backend.example")
    monkeypatch.setattr(settings, "vapi_api_key", "k")
    monkeypatch.setattr(settings, "vapi_credential_id", "cred-1")
    sent = []
    monkeypatch.setattr(sync_assistant, "sync", lambda *a, **k: sent.append(a) or ("asst-1", "model"))
    return sent


def _health(monkeypatch, answer):
    """Every client the script makes talks to `answer` and never leaves the process."""
    seen = []
    real = httpx.Client

    def handler(request):
        seen.append(request)
        return answer(request)

    def client(**kwargs):
        seen.append(kwargs)
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(sync_assistant.httpx, "Client", client)
    return seen


def _refused(request):
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    "answer",
    [
        _refused,
        lambda r: httpx.Response(502, text="bad gateway"),
        lambda r: httpx.Response(200, text="<html>tunnel warning</html>"),
        lambda r: httpx.Response(200, json={"status": "starting"}),
        lambda r: httpx.Response(200, json=["ok"]),
    ],
)
def test_a_dead_backend_sends_nothing(ready, monkeypatch, capsys, answer):
    _health(monkeypatch, answer)
    assert sync_assistant.main([]) != 0
    assert "https://backend.example: backend not reachable, nothing was sent" in capsys.readouterr().out
    assert ready == []


def test_a_healthy_backend_is_named_and_sent_to(ready, monkeypatch, capsys):
    seen = _health(monkeypatch, lambda r: httpx.Response(200, json={"status": "ok"}))
    assert sync_assistant.main([]) == 0
    assert seen[0] == {"timeout": 10}
    assert str(seen[1].url) == "https://backend.example/api/v1/health"
    assert "backend reachable: https://backend.example" in capsys.readouterr().out
    assert len(ready) == 1


def test_a_dry_run_checks_nothing(ready, monkeypatch):
    monkeypatch.setattr(sync_assistant, "backend_reachable", lambda: pytest.fail("checked"))
    assert sync_assistant.main(["--dry-run"]) == 0
