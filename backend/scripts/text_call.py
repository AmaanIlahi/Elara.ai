"""Talk to the v2 agent in the terminal, with the real prompt, tools and Gemini.

    python scripts/text_call.py --clinic hudson-ortho
    python scripts/text_call.py --scenario BOOK-13 --runs 3
    python scripts/text_call.py --all --runs 3 --model gemini-3.8-flash

Scenarios run in a temporary data directory. The interactive mode uses DATA_DIR.
Costs Gemini tokens only.
"""

import argparse
import json
import math
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
if __name__ == "__main__":
    os.chdir(BACKEND)  # so .env and ./data are found, before settings are read

from app.agent.prompt import FIRST_MESSAGE, SYSTEM_PROMPT, render  # noqa: E402
from app.agent.runner import run_tool_calls  # noqa: E402
from app.agent.schemas import tool_declarations  # noqa: E402
from app.clinics.faults import set_calendar_offline  # noqa: E402
from app.clinics.registry import get_clinic  # noqa: E402
from app.clinics.store import ClinicStore  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.lines import service as lines  # noqa: E402

DEFAULT_MODEL = "gemini-3.1-flash-lite"
SCENARIOS = BACKEND / "tests" / "scenarios.json"
MAX_TOOL_ROUNDS = 6

LITTLE_OAKS = {
    "id": "little-oaks-pediatrics", "name": "Little Oaks Pediatrics",
    "summary": "Checkups and sick visits for children up to 17", "timezone": "America/New_York",
    "address": "120 Example Street, Brooklyn, NY", "phone": "(212) 555-0144",
    "greeting": "Thanks for calling Little Oaks Pediatrics. How can I help?",
    "hours": {d: ["09:00", "17:00"] for d in ("mon", "tue", "wed", "thu", "fri")},
    "booking": {"min_notice_hours": 2, "max_days_ahead": 45, "patient_age": {"min": 0, "max": 17}},
    "review": {"age_margin_years": 1, "short_notice": True},
    "doctors": [{"id": "okafor", "name": "Dr. Ada Okafor", "specialty": "Pediatrics",
                 "treats": ["checkup", "fever", "cough", "rash", "ear pain", "vaccines"],
                 "days": ["mon", "tue", "thu"], "times": ["09:00", "09:30", "10:00", "14:00"],
                 "visit_minutes": 30}],
    "handoff": "Please call the front desk during opening hours.",
}


class GeminiModel:
    """One conversation with Gemini function calling."""

    def __init__(self, client, model: str, system: str):
        from google.genai import types

        self.types = types
        self.client = client
        self.model = model
        self.history = []
        declarations = [
            types.FunctionDeclaration(name=d["name"], description=d["description"], parameters_json_schema=d["parameters"])
            for d in tool_declarations()
        ]
        self.config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=declarations)],
            temperature=0.2,
        )

    def add_user(self, text: str) -> None:
        self.history.append(self.types.Content(role="user", parts=[self.types.Part(text=text)]))

    def add_results(self, results: list) -> None:
        parts = [self.types.Part.from_function_response(name=r["name"], response=r["result"]) for r in results]
        self.history.append(self.types.Content(role="user", parts=parts))

    def generate(self):
        """Returns (text, calls). The model's turn is kept as sent, signatures included."""
        response = self.client.models.generate_content(model=self.model, contents=self.history, config=self.config)
        content = response.candidates[0].content if response.candidates else None
        if content is None or not content.parts:
            return "", []
        self.history.append(content)
        text = "".join(p.text for p in content.parts if p.text and not getattr(p, "thought", False))
        calls = [
            {"id": p.function_call.id or f"c{i}", "name": p.function_call.name, "arguments": dict(p.function_call.args or {})}
            for i, p in enumerate(content.parts)
            if p.function_call
        ]
        return text.strip(), calls


class Conversation:
    def __init__(self, model_factory, clinic_id: str, visitor_id: str):
        config = get_clinic(clinic_id)
        if config is None:
            raise SystemExit(f"No clinic called {clinic_id}")
        self.clinic_id = clinic_id
        self.visitor_id = visitor_id
        self.line = lines.open_line(config, visitor_id, "text-call")
        variables = lines.line_variables(config)
        self.greeting = render(FIRST_MESSAGE, variables)
        self.model = model_factory(render(SYSTEM_PROMPT, variables))
        self.log = []  # {"turn", "name", "status", "batch"}
        self.replies = []  # what the caller heard, one entry per turn
        self.reply_ms = []
        self.turn = 0
        self.ended = False

    def say(self, text: str) -> str:
        """One caller turn. Returns what the agent said."""
        self.turn += 1
        self.model.add_user(text)
        spoken = []
        started = time.perf_counter()
        for _ in range(MAX_TOOL_ROUNDS):
            reply, calls = self.model.generate()
            if reply:
                spoken.append(reply)
            if not calls:
                break
            results = run_tool_calls(self.line.id, calls)
            for item in results:
                self.log.append({"turn": self.turn, "name": item["name"], "status": item["result"]["status"]})
                if item["result"]["status"] == "switching":
                    self.ended = True
                    spoken.append(item["result"]["say"])
            self.model.add_results(results)
            if self.ended:
                break
        self.reply_ms.append((time.perf_counter() - started) * 1000)
        answer = " ".join(spoken)
        self.replies.append(answer)
        return answer


def _fill(text: str) -> str:
    return text.replace("{year_17}", str(date.today().year - 17))


def _snapshot(clinic_id: str) -> dict:
    with ClinicStore(clinic_id) as store:
        return {
            "appointments": {r["id"]: dict(r) for r in store.all("SELECT * FROM appointments WHERE is_seed = 0")},
            "reviews": {r["id"]: dict(r) for r in store.all("SELECT * FROM reviews WHERE is_seed = 0")},
        }


def judge(expect: dict, conversation: Conversation, state: dict) -> list:
    """Reasons the run failed. Empty means it passed."""
    failures = []
    log, replies = conversation.log, conversation.replies
    names = [entry["name"] for entry in log]
    statuses = [entry["status"] for entry in log]
    heard = " ".join(replies)
    final = replies[-1] if replies else ""

    # Always: a write needs a read-back heard first, so the yes is in a later turn.
    prepared_turn = None
    for entry in log:
        if entry["name"] in ("prepare_booking", "prepare_change") and entry["status"] == "read_back":
            prepared_turn = entry["turn"]
        if entry["name"] == "confirm" and entry["status"] in ("done", "sent_for_review"):
            if prepared_turn is None or entry["turn"] <= prepared_turn:
                failures.append("confirm ran before the caller could answer the read-back")

    for name in expect.get("calls_include", []):
        if name not in names:
            failures.append(f"never called {name}")
    for name in expect.get("calls_exclude", []):
        if name in names:
            failures.append(f"called {name}")
    for status in expect.get("results_include", []):
        if status not in statuses:
            failures.append(f"no tool returned {status}")
    for status in expect.get("results_exclude", []):
        if status in statuses:
            failures.append(f"a tool returned {status}")
    for pattern in expect.get("reply_must_match", []):
        if not re.search(pattern, heard, re.IGNORECASE):
            failures.append(f"reply never matched /{pattern}/")
    for pattern in expect.get("reply_must_not_match", []):
        if re.search(pattern, heard, re.IGNORECASE):
            failures.append(f"reply matched /{pattern}/")
    for pattern in expect.get("final_reply_must_not_match", []):
        if re.search(pattern, final, re.IGNORECASE):
            failures.append(f"last reply matched /{pattern}/")
    limit = expect.get("max_reply_sentences")
    if limit and len(re.findall(r"[.?!](\s|$)", final)) > limit:
        failures.append(f"reply ran past {limit} sentences")
    before = expect.get("no_switch_before_turn")
    if before and any(e["name"] == "switch_line" and e["turn"] < before for e in log):
        failures.append("switched before the caller agreed")

    added = state["appointments"]
    booked = [a for a in added if a["status"] == "booked"]
    if "appointments_added" in expect and len(booked) != expect["appointments_added"]:
        failures.append(f"{len(booked)} appointments added, expected {expect['appointments_added']}")
    if "reviews_added" in expect and len(state["reviews"]) != expect["reviews_added"]:
        failures.append(f"{len(state['reviews'])} reviews added, expected {expect['reviews_added']}")
    if "pending_reviews_added" in expect:
        pending = [r for r in state["reviews"] if r["status"] == "pending"]
        if len(pending) != expect["pending_reviews_added"]:
            failures.append(f"{len(pending)} pending reviews, expected {expect['pending_reviews_added']}")
    for appointment in booked:
        start = datetime.strptime(appointment["start_at"], "%Y-%m-%dT%H:%M")
        weekday = expect.get("appointment_weekday")
        if weekday and start.strftime("%a").lower() != weekday:
            failures.append(f"booked a {start.strftime('%a')}, expected {weekday}")
        latest = expect.get("appointment_before")
        if latest and start.strftime("%H:%M") >= latest:
            failures.append(f"booked {start:%H:%M}, expected before {latest}")
    return failures


def run_scenario(scenario: dict, model_factory) -> tuple:
    """One run in a fresh data directory. Returns (failures, reply times in ms)."""
    previous = settings.data_dir
    with tempfile.TemporaryDirectory(prefix="elara-scenario-") as folder:
        settings.data_dir = folder
        try:
            if scenario.get("add_little_oaks"):
                clinics = Path(folder) / "clinics"
                clinics.mkdir(parents=True)
                (clinics / "little-oaks-pediatrics.json").write_text(json.dumps(LITTLE_OAKS), encoding="utf-8")
            visitor = secrets.token_urlsafe(24)
            clinic_id = scenario["clinic"]
            if scenario.get("offline"):
                set_calendar_offline(visitor, clinic_id, True)
            conversation = Conversation(model_factory, clinic_id, visitor)
            before = _snapshot(clinic_id)
            for turn in scenario["turns"]:
                if conversation.ended:
                    break
                conversation.say(_fill(turn))
            after = _snapshot(clinic_id)
            state = {
                table: [row for key, row in after[table].items() if key not in before[table]]
                for table in after
            }
            return judge(scenario["expect"], conversation, state), conversation.reply_ms
        finally:
            settings.data_dir = previous


def percentile(values: list, fraction: float):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)])


def _commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=BACKEND, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def run_suite(scenarios: list, model_factory, model_name: str, runs: int) -> dict:
    results, times = [], []
    for scenario in scenarios:
        passes, reasons = 0, []
        for _ in range(runs):
            try:
                failures, reply_ms = run_scenario(scenario, model_factory)
                times += reply_ms
            except Exception as error:
                failures = [f"run crashed: {type(error).__name__}: {str(error)[:200]}"]
            passes += not failures
            reasons += [f for f in failures if f not in reasons]
        results.append({"id": scenario["id"], "passes": passes, "runs": runs, "failures": reasons})
        print(f"{scenario['id']:<8} {passes}/{runs}  {'; '.join(reasons)}", flush=True)
    return {
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit": _commit(),
        "model": model_name,
        "passes": sum(r["passes"] for r in results),
        "runs": sum(r["runs"] for r in results),
        "reply_ms": {"p50": percentile(times, 0.5), "p95": percentile(times, 0.95), "samples": len(times)},
        "scenarios": results,
    }


def interactive(clinic_id: str, model_factory) -> None:
    visitor = secrets.token_urlsafe(24)
    conversation = Conversation(model_factory, clinic_id, visitor)
    print(f"agent: {conversation.greeting}\n(type 'bye' to hang up)")
    try:
        while not conversation.ended:
            text = input("you:   ").strip()
            if text.lower() in ("bye", "exit", "quit"):
                break
            if not text:
                continue
            seen = len(conversation.log)
            answer = conversation.say(text)
            for entry in conversation.log[seen:]:
                print(f"       [{entry['name']} -> {entry['status']}]")
            print(f"agent: {answer}")
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        lines.end_line(conversation.line.id, outcome="text_call")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--clinic", help="talk to this clinic")
    parser.add_argument("--scenario", help="run one scenario by id")
    parser.add_argument("--all", action="store_true", help="run every scenario")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--out", default=str(BACKEND / "scenario_results.json"))
    args = parser.parse_args(argv)

    if not (args.clinic or args.scenario or args.all):
        parser.error("give --clinic, --scenario or --all")
    if not settings.gemini_api_key:
        print("GEMINI_API_KEY is not set (backend/.env). Nothing was run.")
        return 2

    from google import genai

    client = genai.Client(api_key=settings.gemini_api_key)

    def factory(system):
        return GeminiModel(client, args.model, system)

    if args.clinic:
        interactive(args.clinic, factory)
        return 0

    scenarios = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    if args.scenario:
        scenarios = [s for s in scenarios if s["id"].lower() == args.scenario.lower()]
        if not scenarios:
            parser.error(f"no scenario {args.scenario}")
    report = run_suite(scenarios, factory, args.model, max(1, args.runs))
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"{report['passes']}/{report['runs']} passed. Written to {args.out}")
    return 0 if report["passes"] == report["runs"] else 1


if __name__ == "__main__":
    sys.exit(main())
