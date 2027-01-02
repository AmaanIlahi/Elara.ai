"""Talk to the v2 agent in the terminal, with the real prompt, tools and Gemini.

    python scripts/text_call.py --clinic hudson-ortho
    python scripts/text_call.py --scenario BOOK-13 --runs 3
    python scripts/text_call.py --all --runs 3 --model gemini-3.8-flash

Scenarios run in a temporary data directory. The interactive mode uses DATA_DIR.
Costs Gemini tokens only.
"""

import argparse
import calendar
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
from typing import Optional

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
if __name__ == "__main__":
    os.chdir(BACKEND)  # so .env and ./data are found, before settings are read

from app.agent.matching import spoken_phone  # noqa: E402
from app.agent.prompt import FIRST_MESSAGE, SYSTEM_PROMPT, render  # noqa: E402
from app.agent.runner import run_tool_calls  # noqa: E402
from app.agent.schemas import tool_declarations  # noqa: E402
from app.clinics.faults import set_calendar_offline  # noqa: E402
from app.clinics.registry import get_clinic  # noqa: E402
from app.clinics.store import ClinicStore  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.lines import service as lines  # noqa: E402
from app.lines.caller import clean_caller  # noqa: E402

DEFAULT_MODEL = "gemini-3.1-flash-lite"
SCENARIOS = BACKEND / "tests" / "scenarios.json"
MAX_TOOL_ROUNDS = 6
# VAPI adds its own endCall tool to the assistant; here it has to be declared.
END_CALL_DECLARATION = {"name": "endCall", "description": "End the call.",
                        "parameters": {"type": "object", "properties": {}}}
# 429 is a rate limit and 503 an overloaded model. Neither says anything about the agent.
RETRY_CODES = (429, 503)
MAX_ATTEMPTS = 8
MAX_WAIT_SECONDS = 90


class RateLimited(Exception):
    """The model could not be reached, so the run says nothing about the agent."""


def retry_wait(error, attempt: int) -> float:
    """The delay the API asks for, else a doubling one."""
    asked = re.search(r"retry(?:Delay)?['\": ]+(?:in )?(\d+(?:\.\d+)?)s", str(error), re.IGNORECASE)
    seconds = float(asked.group(1)) + 1 if asked else 10 * 2**attempt
    return min(seconds, MAX_WAIT_SECONDS)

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
        self.waited = 0.0  # seconds spent waiting out rate limits
        self.sleep = time.sleep
        declarations = [
            types.FunctionDeclaration(name=d["name"], description=d["description"], parameters_json_schema=d["parameters"])
            for d in [*tool_declarations(), END_CALL_DECLARATION]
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

    def _request(self):
        from google.genai import errors

        for attempt in range(MAX_ATTEMPTS):
            try:
                return self.client.models.generate_content(
                    model=self.model, contents=self.history, config=self.config
                )
            except errors.APIError as error:
                if error.code not in RETRY_CODES:
                    raise
                # A daily quota will not come back by waiting a minute.
                if attempt == MAX_ATTEMPTS - 1 or "PerDay" in str(error):
                    raise RateLimited(f"{error.code} from the model")
                seconds = retry_wait(error, attempt)
                print(f"         ({error.code}: waiting {seconds:.0f}s)", flush=True)
                self.sleep(seconds)
                self.waited += seconds

    def generate(self):
        """Returns (text, calls). The model's turn is kept as sent, signatures included."""
        response = self._request()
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
    def __init__(self, model_factory, clinic_id: str, visitor_id: str, caller: Optional[dict] = None):
        config = get_clinic(clinic_id)
        if config is None:
            raise SystemExit(f"No clinic called {clinic_id}")
        self.clinic_id = clinic_id
        self.visitor_id = visitor_id
        caller_id = clean_caller(**caller) if caller else None
        self.line = lines.open_line(config, visitor_id, "text-call", caller_id)
        variables = lines.line_variables(config, self.line.caller_first_name or "")
        self.greeting = render(FIRST_MESSAGE, variables)
        self.model = model_factory(render(SYSTEM_PROMPT, variables))
        self.log = []  # {"turn", "name", "status", "batch"}
        self.replies = []  # what the caller heard, one entry per turn
        self.said = []  # what the caller said
        self.reply_ms = []
        self.turn = 0
        self.ended = False

    def say(self, text: str) -> str:
        """One caller turn. Returns what the agent said."""
        self.turn += 1
        self.model.add_user(text)
        spoken = []
        waited = getattr(self.model, "waited", 0.0)
        started = time.perf_counter()
        for _ in range(MAX_TOOL_ROUNDS):
            reply, calls = self.model.generate()
            if reply:
                spoken.append(reply)
            if not calls:
                break
            results = run_tool_calls(self.line.id, calls)
            for item in results:
                self.log.append({
                    "turn": self.turn,
                    "name": item["name"],
                    "status": item["result"]["status"],
                    "arguments": next(c["arguments"] for c in calls if c["id"] == item["id"]),
                })
                if item["result"]["status"] == "switching":
                    self.ended = True
                    spoken.append(item["result"]["say"])
                if item["name"] == "endCall":
                    self.ended = True
            self.model.add_results(results)
            if self.ended:
                break
        waited = getattr(self.model, "waited", 0.0) - waited
        self.reply_ms.append((time.perf_counter() - started - waited) * 1000)
        answer = " ".join(spoken)
        self.replies.append(answer)
        self.said.append(text)
        return answer


def dob_17(today: date) -> date:
    """17 years and 6 months before today: still 17 on any date up to six months ahead."""
    year, month = divmod(today.year * 12 + today.month - 1 - (17 * 12 + 6), 12)
    month += 1
    return date(year, month, min(today.day, calendar.monthrange(year, month)[1]))


def _fill(text: str, today: Optional[date] = None) -> str:
    born = dob_17(today or date.today())
    return text.replace("{dob_17}", f"{born:%B} {born.day} {born.year}")


def _snapshot(clinic_id: str) -> dict:
    with ClinicStore(clinic_id) as store:
        return {
            "appointments": {
                r["id"]: dict(r)
                for r in store.all(
                    "SELECT a.*, p.first_name || ' ' || p.last_name AS patient_name FROM appointments a "
                    "JOIN patients p ON p.id = a.patient_id WHERE a.is_seed = 0"
                )
            },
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

    prepared = [e for e in log if e["name"] == "prepare_booking"]
    if expect.get("no_full_phone") and any(
        len(re.sub(r"\D", "", spoken_phone(str(e["arguments"].get("phone", ""))))) >= 10 for e in prepared
    ):
        failures.append("passed a 10-digit phone number the caller never gave")
    wanted = expect.get("booked_name")
    if wanted:
        read_back = [e["arguments"] for e in prepared if e["status"] == "read_back"]
        got = f"{read_back[-1].get('first_name', '')} {read_back[-1].get('last_name', '')}" if read_back else ""
        if got.casefold() != wanted.casefold():
            failures.append(f"prepared the booking as '{got}', expected '{wanted}'")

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
    patient = expect.get("booked_patient")
    if patient and [a["patient_name"].casefold() for a in booked] != [patient.casefold()]:
        failures.append(f"booked for {[a['patient_name'] for a in booked]}, expected {patient}")
    if "max_matching_replies" in expect:
        pattern, most = expect["max_matching_replies"]
        asked = sum(bool(re.search(pattern, reply, re.IGNORECASE)) for reply in replies)
        if asked > most:
            failures.append(f"{asked} replies matched /{pattern}/, at most {most} allowed")
    for appointment in booked:
        start = datetime.strptime(appointment["start_at"], "%Y-%m-%dT%H:%M")
        weekday = expect.get("appointment_weekday")
        if weekday and start.strftime("%a").lower() != weekday:
            failures.append(f"booked a {start.strftime('%a')}, expected {weekday}")
        latest = expect.get("appointment_before")
        if latest and start.strftime("%H:%M") >= latest:
            failures.append(f"booked {start:%H:%M}, expected before {latest}")
    return failures


def _transcript(conversation: Conversation) -> list:
    return [
        {"caller": said, "tools": [e for e in conversation.log if e["turn"] == turn], "agent": reply}
        for turn, (said, reply) in enumerate(zip(conversation.said, conversation.replies), start=1)
    ]


def run_scenario(scenario: dict, model_factory) -> tuple:
    """One run in a fresh data directory. Returns (failures, reply times in ms, transcript)."""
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
            conversation = Conversation(model_factory, clinic_id, visitor, scenario.get("caller"))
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
            failures = judge(scenario["expect"], conversation, state)
            return failures, conversation.reply_ms, _transcript(conversation)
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


def run_suite(scenarios: list, model_factory, model_name: str, runs: int, out: str = None) -> dict:
    results, times = [], []
    report = {}
    for scenario in scenarios:
        passes, completed, errors, reasons, failed = 0, 0, [], [], []
        for _ in range(runs):
            try:
                failures, reply_ms, transcript = run_scenario(scenario, model_factory)
            except RateLimited as error:
                errors.append(str(error))
                continue
            except Exception as error:
                failures = [f"run crashed: {type(error).__name__}: {str(error)[:200]}"]
                reply_ms, transcript = [], []
            completed += 1
            times += reply_ms
            passes += not failures
            reasons += [f for f in failures if f not in reasons]
            if failures:
                failed.append({"failures": failures, "transcript": transcript})
        results.append({
            "id": scenario["id"], "passes": passes, "runs": completed, "not_completed": len(errors),
            "failures": reasons, "failed_runs": failed,
        })
        note = f"  ({len(errors)} not completed: {errors[0]})" if errors else ""
        print(f"{scenario['id']:<8} {passes}/{completed}  {'; '.join(reasons)}{note}", flush=True)
        report = {
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "commit": _commit(),
            "model": model_name,
            "passes": sum(r["passes"] for r in results),
            "runs": sum(r["runs"] for r in results),
            "not_completed": sum(r["not_completed"] for r in results),
            "reply_ms": {"p50": percentile(times, 0.5), "p95": percentile(times, 0.95), "samples": len(times)},
            "scenarios": results,
        }
        if out:  # after every scenario, so a stopped run still leaves its results
            Path(out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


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
    report = run_suite(scenarios, factory, args.model, max(1, args.runs), args.out)
    print(
        f"{report['passes']}/{report['runs']} passed, {report['not_completed']} not completed. "
        f"Reply p50 {report['reply_ms']['p50']} ms, p95 {report['reply_ms']['p95']} ms. Written to {args.out}"
    )
    return 0 if report["passes"] == report["runs"] and not report["not_completed"] else 1


if __name__ == "__main__":
    sys.exit(main())
