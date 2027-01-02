"""Milestone 3, backend side, with mocked VAPI payloads. No network."""

import importlib.util
import json
import logging
import re
from pathlib import Path

import httpx
import pytest

from app.agent import payload_keys
from app.clinics.store import PlatformStore
from app.core.config import settings
from app.lines.metrics import extract_metrics

BACKEND = Path(__file__).resolve().parents[2]
SECRET = {"X-Vapi-Secret": "s3cret"}

# Imported for its request builder and HTTP function. The script itself is never run.
_spec = importlib.util.spec_from_file_location("sync_assistant", BACKEND / "scripts" / "sync_assistant.py")
sync_assistant = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync_assistant)


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "vapi_webhook_secret", "s3cret")
    monkeypatch.setattr(settings, "public_backend_base_url", "https://backend.example")
    payload_keys._logged.clear()


def test_assistant_settings_match_section_8():
    body = sync_assistant.build_assistant("cred-1")
    assert body["maxDurationSeconds"] == 240
    assert body["serverMessages"] == ["tool-calls", "end-of-call-report"]
    assert body["server"] == {"url": "https://backend.example/api/v1/lines/webhook", "credentialId": "cred-1"}
    assert body["artifactPlan"] == {"recordingEnabled": False}
    assert (body["model"]["provider"], body["model"]["model"]) == ("google", "gemini-3.1-flash-lite")
    assert len(body["model"]["tools"]) == 10  # nine of ours and VAPI's endCall
    assert all("server" not in tool for tool in body["model"]["tools"])
    text = json.dumps(body)
    for variable in ("{{clinic_name}}", "{{greeting}}", "{{clinic_brief}}", "{{today}}"):
        assert variable in text
    assert "s3cret" not in text


def test_assemblyai_is_the_default_transcriber():
    assert sync_assistant.build_assistant("cred-1")["transcriber"]["provider"] == "assembly-ai"


def test_deepgram_with_keyterms():
    transcriber = sync_assistant.build_assistant("cred-1", "deepgram")["transcriber"]
    terms = transcriber.pop("keyterm")
    assert transcriber == {"provider": "deepgram", "model": "nova-3", "language": "en", "endpointing": 300,
                           "numerals": True}
    assert 0 < len(terms) <= 100 and len(terms) == len({t.casefold() for t in terms})
    for term in ("Hudson Orthopedics", "Dr. Sarah Chen", "Maria Lopez", "Dermatology", "shoulder"):
        assert term in terms
    order = [terms.index(t) for t in ("Hudson Orthopedics", "Dr. Sarah Chen", "Maria Lopez", "Dermatology", "shoulder")]
    assert order == sorted(order)


def test_assemblyai_gets_the_same_terms_in_its_own_field():
    transcriber = sync_assistant.build_assistant("cred-1", "assemblyai")["transcriber"]
    assert {k: v for k, v in transcriber.items() if k != "keytermsPrompt"} == {
        "provider": "assembly-ai", "speechModel": "assemblyai-stt-3-7-realtime-agent", "mode": "balanced",
        "minEndOfTurnSilenceWhenConfident": 128, "maxTurnSilence": 1280, "vadAssistedEndpointingEnabled": False,
    }
    assert transcriber["keytermsPrompt"] == sync_assistant.keyterms()
    assert "keyterm" not in transcriber and all(len(t) <= 50 for t in transcriber["keytermsPrompt"])


def test_keyterms_stop_at_100(monkeypatch):
    people = [{"first_name": "Pat", "last_name": f"Number{i}"} for i in range(200)]
    monkeypatch.setattr(sync_assistant, "load_seed", lambda clinic_id: {"patients": people})
    assert len(sync_assistant.keyterms()) == 100


def test_assemblyai_ends_turns_itself():
    assert sync_assistant.build_assistant("cred-1")["startSpeakingPlan"] == {"waitSeconds": 0.4}


def _speaking_rules():
    plan = sync_assistant.build_assistant("cred-1", "deepgram")["startSpeakingPlan"]
    assert (plan["waitSeconds"], plan["smartEndpointingPlan"]) == (0.6, {"provider": "livekit"})
    return plan["customEndpointingRules"]


def test_the_read_back_rule_comes_before_the_detail_rule():
    rules = _speaking_rules()
    assert [(r["type"], r["timeoutSeconds"]) for r in rules] == [("assistant", 0.8), ("assistant", 2)]
    for rule in rules:
        assert rule["regexOptions"] == [{"type": "ignore-case", "enabled": True}]
        assert "(?" not in rule["regex"]  # RE2 rejects lookarounds


def test_read_backs_and_detail_questions_match_the_right_rule():
    read_back, detail = (re.compile(r["regex"], re.IGNORECASE) for r in _speaking_rules())
    for said in ("Let me read that back: Jane Rowe, born March 4, phone number 2 1 2. Is that right?",
                 "Your name is Jane Rowe. Is that correct?",
                 "Just to check: cancel your visit with Dr. Sarah Chen?"):
        assert read_back.search(said), said
    for question in ("May I have your first name?", "How do you spell that?", "What is your date of birth?",
                     "And your phone number?"):
        assert detail.search(question) and not read_back.search(question), question
    assert not read_back.search("Which day would you like?") and not detail.search("Which day would you like?")


@pytest.mark.parametrize("name", ["deepgram", "assemblyai"])
def test_dry_run_names_the_transcriber_and_sends_nothing(name, capsys, monkeypatch):
    monkeypatch.setattr(sync_assistant, "sync", lambda *a, **k: pytest.fail("sent"))
    assert sync_assistant.main(["--dry-run", "--transcriber", name]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["transcriber"]["provider"] == name.replace("assemblyai", "assembly-ai")
    assert out.err.strip() == f"transcriber: {name}"


def _client(seen, status=201, body=None):
    """An httpx client whose requests never leave the process."""

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body or {"id": "asst-1"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_sync_creates_then_updates():
    seen = []
    saved = ("asst-1", "assemblyai-stt-3-7-realtime-agent")
    assert sync_assistant.sync("k", "cred-1", client=_client(seen)) == saved
    assert sync_assistant.sync("k", "cred-1", "asst-1", client=_client(seen)) == saved
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/assistant"), ("PATCH", "/assistant/asst-1")]
    assert seen[0].headers["authorization"] == "Bearer k"


def test_sync_reports_the_vapi_message_and_no_secret():
    with pytest.raises(RuntimeError) as error:
        sync_assistant.sync("PRIVATE-API-KEY", "cred-1", client=_client([], 400, {"message": ["bad model"]}))
    assert str(error.value) == "VAPI returned 400: bad model"


def _answers(seen, *answers):
    """A client that gives one canned (status, body) per request, in order."""
    queue = list(answers)

    def handler(request):
        seen.append(request)
        status, body = queue.pop(0)
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _sent_models(seen):
    return [json.loads(r.content)["transcriber"]["speechModel"] for r in seen]


REFUSED = (400, {"message": ["transcriber.speechModel must be one of the following values: universal-3-6-pro"]})


@pytest.mark.parametrize("assistant_id", [None, "asst-1"])
def test_a_refused_speech_model_is_retried_once_with_the_older_one(assistant_id):
    seen = []
    client = _answers(seen, REFUSED, (200, {"id": "asst-1"}))
    assert sync_assistant.sync("k", "cred-1", assistant_id, client=client) == ("asst-1", "universal-3-6-pro")
    assert _sent_models(seen) == ["assemblyai-stt-3-7-realtime-agent", "universal-3-6-pro"]
    assert seen[0].method == seen[1].method


def test_a_second_refusal_is_reported():
    seen = []
    with pytest.raises(RuntimeError, match="speechModel"):
        sync_assistant.sync("k", "cred-1", client=_answers(seen, REFUSED, REFUSED))
    assert len(seen) == 2


@pytest.mark.parametrize("status, message", [(400, "model.model must be a string"), (401, "speechModel")])
def test_other_errors_are_not_retried(status, message):
    seen = []
    with pytest.raises(RuntimeError):
        sync_assistant.sync("k", "cred-1", client=_answers(seen, (status, {"message": message})))
    assert len(seen) == 1


def test_main_prints_the_saved_model(capsys, monkeypatch):
    monkeypatch.setattr(settings, "vapi_api_key", "k")
    monkeypatch.setattr(settings, "vapi_credential_id", "cred-1")
    monkeypatch.setattr(sync_assistant, "sync", lambda *a, **k: ("asst-1", "universal-3-6-pro"))
    monkeypatch.setattr(sync_assistant, "backend_reachable", lambda: True)
    assert sync_assistant.main([]) == 0
    assert "transcriber model: universal-3-6-pro" in capsys.readouterr().out


REPORT = {
    "type": "end-of-call-report",
    "endedReason": "customer-ended-call",
    "startedAt": "2027-01-05T15:00:00.000Z",
    "endedAt": "2027-01-05T15:01:30.500Z",
    "cost": 0.1234,
    "artifact": {"performanceMetrics": {"turnLatencyAverage": 900,
                                        "turnLatencies": [{"turnLatency": v} for v in (700, 1100, 900)]}},
    "transcript": "PRIVATE-TRANSCRIPT",
}


def test_metrics_from_a_report():
    numbers = extract_metrics(REPORT)
    assert {k: v for k, v in numbers.items() if v is not None} == {
        "turn_latency_p50_ms": 900, "turn_latency_p95_ms": 1100, "turn_latency_average_ms": 900,
        "turns": 3, "seconds": 90.5, "cost": 0.1234,
    }


@pytest.mark.parametrize(
    "message",
    [{}, {"artifact": None}, {"artifact": {"performanceMetrics": {"turnLatencies": "x"}}},
     {"cost": "free", "startedAt": 5, "endedAt": None}],
)
def test_missing_numbers_are_null(message):
    assert set(extract_metrics(message).values()) == {None}


def test_report_is_stored_and_the_line_closed(client):
    line_id = client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho"}).json()["line_id"]
    message = {**REPORT, "call": {"assistantOverrides": {"metadata": {"line_id": line_id}}}}
    assert client.post("/api/v1/lines/webhook", json={"message": message}, headers=SECRET).status_code == 200
    with PlatformStore() as platform:
        row = dict(platform.one("SELECT * FROM call_metrics WHERE line_id = ?", (line_id,)))
        dumped = json.dumps([dict(r) for r in platform.all("SELECT * FROM lines")])
    assert (row["cost"], row["seconds"], row["turns"]) == (0.1234, 90.5, 3)
    assert "PRIVATE" not in dumped


def test_first_payload_keys_are_logged_once_without_values(client, caplog):
    line_id = client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho"}).json()["line_id"]
    body = {"message": {"type": "tool-calls", "call": {"assistantOverrides": {"metadata": {"line_id": line_id}}},
                        "toolCallList": [{"id": "SECRETID", "function": {"name": "find_slots",
                                                                        "arguments": {"reason": "PRIVATE knee"}}}]}}
    with caplog.at_level(logging.WARNING, logger="elara.agent"):
        client.post("/api/v1/lines/webhook", json=body, headers=SECRET)
        client.post("/api/v1/lines/webhook", json=body, headers=SECRET)
    lines = [r.getMessage() for r in caplog.records if "payload keys" in r.getMessage()]
    assert len(lines) == 1
    assert "message.call.assistantOverrides.metadata.line_id" in lines[0]
    for value in (line_id, "SECRETID", "PRIVATE", "reason"):
        assert value not in lines[0]
