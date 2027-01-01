"""Call outcomes, the latency breakdown and scripts/last_calls.py."""

import importlib.util
import sqlite3
from pathlib import Path

import pytest

from app.clinics.store import PlatformStore
from app.core.config import settings
from app.lines import service
from app.lines.metrics import extract_metrics, store_metrics

BACKEND = Path(__file__).resolve().parents[2]
URL = "/api/v1/lines/webhook"
SECRET = {"X-Vapi-Secret": "s3cret"}

_spec = importlib.util.spec_from_file_location("last_calls", BACKEND / "scripts" / "last_calls.py")
last_calls = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(last_calls)


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setattr(settings, "vapi_webhook_secret", "s3cret")


def _report(client, line_id, reason="customer-ended-call"):
    message = {"type": "end-of-call-report", "call": {"metadata": {"line_id": line_id}}}
    if reason is not None:
        message["endedReason"] = reason
    assert client.post(URL, json={"message": message}, headers=SECRET).status_code == 200


def _hang_up(client, line_id):
    assert client.post(f"/api/v1/lines/{line_id}/end").status_code == 200


def _outcome(line_id):
    with PlatformStore() as platform:
        return platform.one("SELECT outcome FROM lines WHERE id = ?", (line_id,))["outcome"]


@pytest.mark.parametrize("report_first", [True, False])
def test_the_ended_reason_replaces_browser_hangup(client, open_call, report_first):
    line_id = open_call("hudson-ortho").line_id
    steps = [lambda: _report(client, line_id), lambda: _hang_up(client, line_id)]
    for step in steps if report_first else reversed(steps):
        step()
    assert _outcome(line_id) == "customer-ended-call"


@pytest.mark.parametrize("report_first", [True, False])
def test_a_switched_line_stays_switched(client, open_call, report_first):
    call = open_call("hudson-ortho")
    assert call("switch_line", clinic_name="Clearview")["status"] == "switching"
    steps = [lambda: _report(client, call.line_id), lambda: _hang_up(client, call.line_id)]
    for step in steps if report_first else reversed(steps):
        step()
    assert _outcome(call.line_id) == "switched"


def test_a_report_without_a_usable_reason_does_not_replace_browser_hangup(client, open_call):
    line_id = open_call("hudson-ortho").line_id
    _hang_up(client, line_id)
    for reason in (None, "Jane said goodbye"):
        _report(client, line_id, reason)
        assert _outcome(line_id) == "browser_hangup"


TURNS = [
    {"modelLatency": m, "voiceLatency": m + 1, "transcriberLatency": m + 2, "endpointingLatency": m + 3}
    for m in (300, 100, 200)
]


def test_each_part_of_a_turn_is_measured():
    numbers = extract_metrics({"artifact": {"performanceMetrics": {
        "turnLatencies": TURNS, "numUserInterrupted": 0, "numAssistantInterrupted": 2}}})
    assert (numbers["model_latency_p50_ms"], numbers["model_latency_p95_ms"]) == (200, 300)
    assert (numbers["voice_latency_p50_ms"], numbers["transcriber_latency_p50_ms"]) == (201, 202)
    assert numbers["endpointing_latency_p95_ms"] == 303
    assert (numbers["user_interruptions"], numbers["assistant_interruptions"]) == (0, 2)
    assert numbers["turn_latency_p50_ms"] is None


OLD_METRICS = (
    "CREATE TABLE call_metrics (line_id TEXT PRIMARY KEY, turn_latency_p50_ms REAL, turn_latency_p95_ms REAL, "
    "turn_latency_average_ms REAL, turns INTEGER, seconds REAL, cost REAL)"
)


def test_an_old_platform_db_gains_the_columns_and_keeps_its_rows(temp_data_dir):
    temp_data_dir.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(temp_data_dir / "platform.db")
    old.execute(OLD_METRICS)
    old.execute("INSERT INTO call_metrics (line_id, seconds, cost) VALUES ('old-line', 90, 0.15)")
    old.commit()
    old.close()
    for _ in range(2):  # a second open changes nothing
        with PlatformStore() as platform:
            [row] = platform.all("SELECT * FROM call_metrics")
    assert (row["line_id"], row["seconds"], row["cost"]) == ("old-line", 90, 0.15)
    assert row["model_latency_p50_ms"] is None and row["assistant_interruptions"] is None


def test_last_calls_shows_numbers_and_nothing_private(open_call):
    assert last_calls.report() == "No calls yet."
    lines = [open_call("hudson-ortho") for _ in range(6)]
    call = lines[-1]
    call.book(call.slot("knee"))
    service.end_line(call.line_id, reason="customer-ended-call")
    store_metrics(call.line_id, {"durationSeconds": 120, "cost": 0.3, "transcript": "PRIVATE",
                                 "artifact": {"performanceMetrics": {"turnLatencies": TURNS}}})
    text = last_calls.report()
    newest = text.split("\n\n")[0]
    assert len(text.split("\n\n")) == 5
    for shown in ("hudson-ortho", "customer-ended-call", "seconds 120", "cost $0.3000", "per minute $0.1500",
                  "p50    200 ms", "turn         p50      - ms"):
        assert shown in newest, shown
    for private in ("Jane", "Rowe", "2125550177", "0177", "PRIVATE", *[c.line_id for c in lines]):
        assert private not in text


def test_an_old_lines_table_gains_the_caller_columns(temp_data_dir):
    temp_data_dir.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(temp_data_dir / "platform.db")
    old.execute(
        "CREATE TABLE lines (id TEXT PRIMARY KEY, clinic_id TEXT NOT NULL, status TEXT NOT NULL, vapi_call_id TEXT, "
        "visitor_id TEXT NOT NULL, verified_patient_id INTEGER, failed_lookups INTEGER NOT NULL DEFAULT 0, "
        "client_key TEXT, started_at TEXT NOT NULL, ended_at TEXT, outcome TEXT)"
    )
    old.execute("INSERT INTO lines (id, clinic_id, status, visitor_id, started_at) VALUES ('l', 'c', 'ended', 'v', 't')")
    old.commit()
    old.close()
    with PlatformStore() as platform:
        [row] = platform.all("SELECT * FROM lines")
    assert (row["id"], row["caller_phone"]) == ("l", None)
