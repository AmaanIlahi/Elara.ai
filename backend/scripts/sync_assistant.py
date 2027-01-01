"""Create or update the one saved VAPI assistant that serves every clinic.

    python scripts/sync_assistant.py --dry-run   # print the request body, send nothing
    python scripts/sync_assistant.py             # create, or update VAPI_ASSISTANT_ID

Reads VAPI_API_KEY, VAPI_CREDENTIAL_ID, VAPI_ASSISTANT_ID and
PUBLIC_BACKEND_BASE_URL from the environment or backend/.env. Prints the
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
from app.core.config import settings  # noqa: E402

API = "https://api.vapi.ai/assistant"
ASSISTANT_NAME = "Elara v2 Clinic Agent"
MODEL = "gemini-3.1-flash-lite"
MAX_CALL_SECONDS = 180


def webhook_url() -> str:
    return f"{settings.public_backend_base_url.rstrip('/')}{settings.api_v1_prefix}/lines/webhook"


def build_assistant(credential_id: str) -> dict:
    return {
        "name": ASSISTANT_NAME,
        "firstMessage": FIRST_MESSAGE,
        "model": {
            "provider": "google",
            "model": MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}],
            # No per-tool server: the assistant's server below receives every call.
            "tools": [{"type": "function", "async": False, "function": d} for d in tool_declarations()],
        },
        "voice": {"provider": "vapi", "voiceId": "Clara"},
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


def sync(api_key: str, credential_id: str, assistant_id: str = None, client=None) -> str:
    """Returns the assistant id. Raises RuntimeError with VAPI's message only."""
    body = build_assistant(credential_id)
    headers = {"Authorization": f"Bearer {api_key}"}
    owned = client is None
    client = client or httpx.Client(timeout=30.0)
    try:
        if assistant_id:
            response = client.patch(f"{API}/{assistant_id}", headers=headers, json=body)
        else:
            response = client.post(API, headers=headers, json=body)
    except httpx.HTTPError as error:
        raise RuntimeError(f"could not reach VAPI ({type(error).__name__})")
    finally:
        if owned:
            client.close()
    if response.status_code >= 400:
        raise RuntimeError(f"VAPI returned {response.status_code}: {_error_message(response)}")
    return response.json()["id"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the request body and stop")
    args = parser.parse_args(argv)

    if args.dry_run:
        print(json.dumps(build_assistant(settings.vapi_credential_id or "<VAPI_CREDENTIAL_ID>"), indent=2))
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
    try:
        assistant_id = sync(settings.vapi_api_key, settings.vapi_credential_id, settings.vapi_assistant_id)
    except RuntimeError as error:
        print(error)
        return 1
    print(f"assistant id: {assistant_id}")
    if not settings.vapi_assistant_id:
        print("Put this in VAPI_ASSISTANT_ID and NEXT_PUBLIC_VAPI_ASSISTANT_ID so the next run updates it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
