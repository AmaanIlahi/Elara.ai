"""The harness itself, driven by a scripted model. No network, no tokens."""

import importlib.util
import json
from pathlib import Path

from app.agent.schemas import tool_declarations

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
    failures, _ = text_call.run_scenario(scenario, Scripted)
    assert "never called confirm" in failures and any("0 appointments" in f for f in failures)


def test_declarations_build_as_gemini_types():
    model = text_call.GeminiModel(client=None, model="m", system="s")
    names = [d.name for d in model.config.tools[0].function_declarations]
    assert names == [d["name"] for d in tool_declarations()]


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
