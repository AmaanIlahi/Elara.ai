"""Create or update the one saved VAPI assistant that serves every clinic.

    python scripts/sync_assistant.py --dry-run   # print the request body, send nothing
    python scripts/sync_assistant.py             # create, or update VAPI_ASSISTANT_ID
    python scripts/sync_assistant.py --transcriber deepgram    # the default is assemblyai

Reads VAPI_API_KEY, VAPI_CREDENTIAL_ID, VAPI_ASSISTANT_ID and
PUBLIC_BACKEND_BASE_URL from the environment or backend/.env. Nothing is sent
unless that address answers its health check. Prints the
assistant id and never a secret. The webhook secret is not sent at all: VAPI
holds it in the custom credential.
"""

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
if __name__ == "__main__":
    os.chdir(BACKEND)  # so .env is found, before settings are read

from app.agent.prompt import FIRST_MESSAGE, SYSTEM_PROMPT  # noqa: E402
from app.agent.schemas import tool_declarations  # noqa: E402
from app.clinics.registry import load_clinics  # noqa: E402
from app.clinics.seed import load_seed  # noqa: E402
from app.core.config import settings  # noqa: E402

API = "https://api.vapi.ai/assistant"
ASSISTANT_NAME = "Elara v2 Clinic Agent"
MODEL = "gemini-3.1-flash-lite"
MAX_CALL_SECONDS = 240
TRANSCRIBERS = ("deepgram", "assemblyai")
# From AssemblyAI's guide (assemblyai.com/docs/voice-agents/vapi). The model is newer
# than the SDK types, so VAPI may refuse it; the fallback is the newest they list.
ASSEMBLYAI_MODEL = "assemblyai-stt-3-7-realtime-agent"
ASSEMBLYAI_FALLBACK_MODEL = "universal-3-6-pro"
MAX_KEYTERMS = 100
HEALTH_TIMEOUT_SECONDS = 10
MAX_KEYTERM_CHARS = 50  # AssemblyAI's limit

# Deepgram only: AssemblyAI ends turns itself. A longer pause is allowed after the assistant asks for something that is said
# in pieces. A read-back names the same things and VAPI uses the first rule that
# matches, so the read-back rule comes first: "yes" should not be slow. VAPI
# requires RE2, which has no lookahead.
READ_BACK = r"is that (right|correct)|read that back|just to check"
READ_BACK_WAIT_SECONDS = 0.8
DETAIL_QUESTION = r"\b(name|spell|spelled|spelling|date of birth|birth ?date|birthday|born|phone|digits|whole number)\b"
DETAIL_WAIT_SECONDS = 2


def webhook_url() -> str:
    return f"{settings.public_backend_base_url.rstrip('/')}{settings.api_v1_prefix}/lines/webhook"


def health_url() -> str:
    return f"{settings.public_backend_base_url.rstrip('/')}{settings.api_v1_prefix}/health"


def backend_reachable(client=None) -> bool:
    """A dead tunnel would leave every tool call on a live line unanswered."""
    owned = client is None
    client = client or httpx.Client(timeout=HEALTH_TIMEOUT_SECONDS)
    try:
        response = client.get(health_url())
        return response.status_code == 200 and response.json().get("status") == "ok"
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError):
        return False
    finally:
        if owned:
            client.close()


def keyterms() -> list:
    """Words the transcriber should expect: names first, then what clinics treat."""
    clinics = list(load_clinics().values())
    doctors = [d for c in clinics for d in c.doctors]
    patients = [p for c in clinics for p in (load_seed(c.id) or {}).get("patients", [])]
    candidates = (
        [c.name for c in clinics]
        + [d.name for d in doctors]
        + [f"{p['first_name']} {p['last_name']}" for p in patients]
        + [d.specialty for d in doctors]
        + [t for d in doctors for t in d.treats]
    )
    terms, seen = [], set()
    for term in candidates:
        term = " ".join(term.split())
        if term and len(term) <= MAX_KEYTERM_CHARS and term.casefold() not in seen:
            seen.add(term.casefold())
            terms.append(term)
    return terms[:MAX_KEYTERMS]


def _endpointing_rule(regex: str, seconds: float) -> dict:
    return {"type": "assistant", "regex": regex, "regexOptions": [{"type": "ignore-case", "enabled": True}],
            "timeoutSeconds": seconds}


def build_transcriber(name: str) -> dict:
    if name == "assemblyai":
        # The guide's "balanced" timing. No `language`: it is for the older streaming models.
        # No fallbackPlan: the SDK types have no automatic-fallback switch, and the
        # guide says VAPI turns it on when the plan is absent.
        return {"provider": "assembly-ai", "speechModel": ASSEMBLYAI_MODEL, "mode": "balanced",
                "minEndOfTurnSilenceWhenConfident": 128, "maxTurnSilence": 1280,
                "vadAssistedEndpointingEnabled": False, "keytermsPrompt": keyterms()}
    if name == "deepgram":
        return {"provider": "deepgram", "model": "nova-3", "language": "en", "endpointing": 300,
                "numerals": True, "keyterm": keyterms()}
    raise ValueError(f"unknown transcriber '{name}'")


def build_start_speaking_plan(transcriber: str) -> dict:
    if transcriber == "assemblyai":
        # A smartEndpointingPlan would override AssemblyAI's end-of-turn signal.
        return {"waitSeconds": 0.4}
    return {
        "waitSeconds": 0.6,
        "smartEndpointingPlan": {"provider": "livekit"},
        "customEndpointingRules": [
            _endpointing_rule(READ_BACK, READ_BACK_WAIT_SECONDS),
            _endpointing_rule(DETAIL_QUESTION, DETAIL_WAIT_SECONDS),
        ],
    }


def build_assistant(credential_id: str, transcriber: str = "assemblyai") -> dict:
    return {
        "name": ASSISTANT_NAME,
        "firstMessage": FIRST_MESSAGE,
        "model": {
            "provider": "google",
            "model": MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}],
            # No per-tool server: the assistant's server below receives every call.
            # endCall is VAPI's own tool: it hangs up, and needs nothing from us.
            "tools": [{"type": "function", "async": False, "function": d} for d in tool_declarations()]
            + [{"type": "endCall"}],
        },
        "transcriber": build_transcriber(transcriber),
        "voice": {"provider": "vapi", "voiceId": "Clara"},
        "startSpeakingPlan": build_start_speaking_plan(transcriber),
        "server": {"url": webhook_url(), "credentialId": credential_id},
        "serverMessages": ["tool-calls", "end-of-call-report"],
        "clientMessages": ["transcript", "status-update"],
        "maxDurationSeconds": MAX_CALL_SECONDS,
        "artifactPlan": {"recordingEnabled": False},
    }


def _error_message(response) -> str:
    try:
        message = response.json().get("message")
    except (ValueError, AttributeError):
        message = None
    if isinstance(message, list):
        message = "; ".join(str(m) for m in message)
    return " ".join(str(message or "(no message)").split())[:500]


def _refused_speech_model(response) -> bool:
    # Not just "model": the body also has the language model's `model.model`.
    message = _error_message(response).casefold()
    return response.status_code == 400 and any(
        hint in message for hint in ("speechmodel", "speech model", ASSEMBLYAI_MODEL))


def sync(api_key: str, credential_id: str, assistant_id: str = None, client=None,
         transcriber: str = "assemblyai") -> tuple:
    """Returns (assistant id, saved transcriber model). Raises RuntimeError with VAPI's message only."""
    body = build_assistant(credential_id, transcriber)
    headers = {"Authorization": f"Bearer {api_key}"}
    owned = client is None
    client = client or httpx.Client(timeout=30.0)

    def send():
        if assistant_id:
            return client.patch(f"{API}/{assistant_id}", headers=headers, json=body)
        return client.post(API, headers=headers, json=body)

    try:
        response = send()
        if transcriber == "assemblyai" and _refused_speech_model(response):
            body["transcriber"]["speechModel"] = ASSEMBLYAI_FALLBACK_MODEL
            response = send()
    except httpx.HTTPError as error:
        raise RuntimeError(f"could not reach VAPI ({type(error).__name__})")
    finally:
        if owned:
            client.close()
    if response.status_code >= 400:
        raise RuntimeError(f"VAPI returned {response.status_code}: {_error_message(response)}")
    saved = response.json()
    field = "speechModel" if transcriber == "assemblyai" else "model"
    return saved["id"], (saved.get("transcriber") or {}).get(field) or body["transcriber"][field]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the request body and stop")
    parser.add_argument("--transcriber", choices=TRANSCRIBERS, default="assemblyai")
    args = parser.parse_args(argv)

    if args.dry_run:
        body = build_assistant(settings.vapi_credential_id or "<VAPI_CREDENTIAL_ID>", args.transcriber)
        print(json.dumps(body, indent=2))
        print(f"transcriber: {args.transcriber}", file=sys.stderr)  # stdout stays valid JSON
        return 0

    missing = [
        name
        for name, value in (("VAPI_API_KEY", settings.vapi_api_key), ("VAPI_CREDENTIAL_ID", settings.vapi_credential_id))
        if not value
    ]
    if missing:
        print(f"Set {' and '.join(missing)} first. Nothing was sent.")
        return 2
    if not webhook_url().startswith("https://") or "localhost" in webhook_url():
        print("PUBLIC_BACKEND_BASE_URL must be a public https URL (a deploy or a tunnel). Nothing was sent.")
        return 2
    address = settings.public_backend_base_url
    if not backend_reachable():
        print(f"{address}: backend not reachable, nothing was sent")
        return 1
    print(f"backend reachable: {address}")
    try:
        assistant_id, model = sync(settings.vapi_api_key, settings.vapi_credential_id, settings.vapi_assistant_id,
                            transcriber=args.transcriber)
    except RuntimeError as error:
        print(error)
        return 1
    print(f"assistant id: {assistant_id}")
    print(f"transcriber: {args.transcriber}")
    print(f"transcriber model: {model}")
    if not settings.vapi_assistant_id:
        print("Put this in VAPI_ASSISTANT_ID and NEXT_PUBLIC_VAPI_ASSISTANT_ID so the next run updates it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
