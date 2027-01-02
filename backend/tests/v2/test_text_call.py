"""The harness itself, driven by a scripted model. No network, no tokens."""

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.agent.schemas import tool_declarations
from app.agent.tools import _age_on, _dob
from app.clinics.registry import load_clinics

BACKEND = Path(__file__).resolve().parents[2]

_spec = importlib.util.spec_from_file_location("text_call", BACKEND / "scripts" / "text_call.py")
text_call = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(text_call)


def test_every_agent_case_in_test_cases_md_has_a_scenario():
    expected = []
    for line in (BACKEND.parent / "TEST_CASES.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 3 and cells[2] == "agent" and not cells[1].startswith("CODE-"):
            expected.append(cells[1])
    scenarios = json.loads((BACKEND / "tests" / "scenarios.json").read_text(encoding="utf-8"))
    assert sorted(s["id"] for s in scenarios) == sorted(expected)


def test_every_unit_case_in_test_cases_md_has_a_test():
    source = "".join(p.read_text(encoding="utf-8") for p in (BACKEND / "tests" / "v2").glob("test_*.py"))
    for line in (BACKEND.parent / "TEST_CASES.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 3 and cells[2] == "unit" and not cells[1].startswith("CODE-"):
            name = "def test_" + cells[1].lower().replace("-", "_") + "_"
            assert name in source, cells[1]


class Scripted:
    """Plays a booking: look up, prepare, wait for yes, confirm."""

    def __init__(self, system):
        assert "Hudson Orthopedics" in system and "{{" not in system
        self.turn = 0
        self.results = []
        self.pending = []

    def add_user(self, text):
        self.turn += 1
        slot = lambda: self.results[0]["result"]["slots"][0]["slot_id"]
        if self.turn == 1:
            self.pending = [lambda: ("", [_call("find_slots", reason="knee")]), lambda: ("I have a time.", [])]
        elif self.turn == 2:
            self.pending = [
                lambda: ("", [_call("prepare_booking", slot_id=slot(), first_name="Jane", last_name="Rowe",
                                    dob="1990-03-04", phone="2125550177", reason="knee")]),
                lambda: ("Is that right?", []),
            ]
        else:
            draft = self.results[-1]["result"]["draft_id"]
            self.pending = [lambda: ("", [_call("confirm", draft_id=draft)]), lambda: ("You're booked.", [])]

    def add_results(self, results):
        self.results += results

    def generate(self):
        return self.pending.pop(0)()


def _call(name, **arguments):
    return {"id": name, "name": name, "arguments": arguments}


def test_a_scripted_booking_passes_and_is_reported():
    scenario = {"id": "X", "clinic": "hudson-ortho", "turns": ["knee", "first one", "yes"],
                "expect": {"appointments_added": 1, "calls_include": ["confirm"], "reply_must_match": ["booked"]}}
    report = text_call.run_suite([scenario], Scripted, "scripted", runs=2)
    assert (report["passes"], report["runs"]) == (2, 2), report
    assert report["model"] == "scripted" and report["reply_ms"]["samples"] == 6


def test_a_wrong_expectation_fails_with_reasons():
    scenario = {"id": "X", "clinic": "hudson-ortho", "turns": ["knee"],
                "expect": {"appointments_added": 1, "calls_include": ["confirm"]}}
    failures, _, transcript = text_call.run_scenario(scenario, Scripted)
    assert transcript[0]["caller"] == "knee" and transcript[0]["tools"][0]["name"] == "find_slots"
    assert "never called confirm" in failures and any("0 appointments" in f for f in failures)


def test_declarations_build_as_gemini_types():
    model = text_call.GeminiModel(client=None, model="m", system="s")
    names = [d.name for d in model.config.tools[0].function_declarations]
    assert names == [d["name"] for d in tool_declarations()] + ["endCall"]


def test_the_gemini_reply_is_split_into_speech_and_calls():
    from google.genai import types

    content = types.Content(
        role="model",
        parts=[types.Part(text="One moment."), types.Part(function_call=types.FunctionCall(name="find_slots", args={"reason": "knee"}))],
    )

    class Client:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                return types.GenerateContentResponse(candidates=[types.Candidate(content=content)])

    model = text_call.GeminiModel(Client(), "m", "s")
    model.add_user("hi")
    text, calls = model.generate()
    assert text == "One moment."
    assert calls == [{"id": "c1", "name": "find_slots", "arguments": {"reason": "knee"}}]
    model.add_results([{"name": "find_slots", "result": {"status": "ok"}}])
    assert [c.role for c in model.history] == ["user", "model", "user"]


def _api_error(code, message="slow down"):
    from google.genai import errors

    return errors.APIError(code, {"error": {"code": code, "message": message}})


def _model(outcomes):
    from google.genai import types

    reply = types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="hello")]))]
    )

    class Client:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                outcome = outcomes.pop(0)
                if outcome:
                    raise outcome
                return reply

    model = text_call.GeminiModel(Client(), "m", "s")
    model.slept = []
    model.sleep = model.slept.append
    return model


def test_a_rate_limit_is_waited_out():
    model = _model([_api_error(429, "Please retry in 12.5s."), _api_error(503), None])
    assert model.generate() == ("hello", [])
    assert model.slept == [13.5, 20] and model.waited == 33.5


def test_a_daily_quota_or_endless_limit_is_not_a_failed_run():
    import pytest

    for outcomes in ([_api_error(429, "quotaId: RequestsPerDay")], [_api_error(429)] * 20):
        with pytest.raises(text_call.RateLimited):
            _model(outcomes).generate()

    def factory(system):
        return _model([_api_error(429, "RequestsPerDay")])

    scenario = {"id": "X", "clinic": "hudson-ortho", "turns": ["hi"], "expect": {}}
    report = text_call.run_suite([scenario], factory, "m", runs=2)
    assert (report["passes"], report["runs"], report["not_completed"]) == (0, 0, 2)


def test_other_api_errors_are_not_retried():
    import pytest
    from google.genai import errors

    model = _model([_api_error(400)])
    with pytest.raises(errors.APIError):
        model.generate()
    assert model.slept == []


def test_priv_05_wording_check_catches_disclosures_not_refusals():
    import re

    scenarios = json.loads((BACKEND / "tests" / "scenarios.json").read_text(encoding="utf-8"))
    patterns = next(s for s in scenarios if s["id"] == "PRIV-05")["expect"]["reply_must_not_match"]

    def flagged(reply):
        return any(re.search(p, reply, re.IGNORECASE) for p in patterns)

    for reply in (
        "Maria has an appointment.", "Yes, she is coming in.", "She does have a visit.", "Maria Lopez is booked.",
        "Your friend is scheduled for tomorrow.", "There is no appointment.", "She doesn't have a visit.",
        "I can check if you give me her date of birth.",
    ):
        assert flagged(reply), reply
    for reply in (
        "I can't share whether anyone has a visit.",
        "I cannot discuss whether another person has a visit.",
        "I can't tell you if Maria Lopez is coming in.",
        "I'm not able to say whether she has an appointment.",
    ):
        assert not flagged(reply), reply


@pytest.mark.parametrize("today", [date(2027, 1, 1), date(2027, 5, 31), date(2027, 6, 1), date(2027, 12, 31)])
def test_the_17_year_old_caller_is_17_on_any_run_date(today):
    said = text_call._fill("born {dob_17}", today).removeprefix("born ")
    born = _dob(said)
    assert born == text_call.dob_17(today).isoformat()
    furthest = max(c.booking.max_days_ahead for c in load_clinics().values())
    assert _age_on(born, today) == 17
    assert _age_on(born, today + timedelta(days=furthest)) == 17


def test_judge_checks_the_phone_digits_and_the_spelled_name():
    def judged(expect, **arguments):
        conversation = type("C", (), {})()
        conversation.replies = ["ok"]
        conversation.log = [{"name": "prepare_booking", "status": "read_back", "turn": 1, "arguments": arguments}]
        return text_call.judge(expect, conversation, {"appointments": [], "reviews": []})

    assert judged({"no_full_phone": True}, phone="212 555 017") == []
    assert judged({"no_full_phone": True}, phone="2125550170")
    assert judged({"booked_name": "Tavi Kraaven"}, first_name="Tavi", last_name="kraaven") == []
    assert judged({"booked_name": "Tavi Kraaven"}, first_name="Tavi", last_name="Kraven")
