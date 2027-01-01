"""VAPI's webhook for v2 lines: tool calls and the end-of-call report."""

import hmac
import json
import re
import secrets
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.agent.payload_keys import log_first
from app.agent.runner import run_tool_calls
from app.clinics.store import PlatformStore
from app.core.config import settings
from app.core.limiter import limiter
from app.lines import service as lines
from app.lines.metrics import store_metrics

router = APIRouter(tags=["lines"])

SECRET_HEADER = "x-vapi-secret"


def _secret_valid(request: Request) -> bool:
    expected = settings.vapi_webhook_secret
    provided = request.headers.get(SECRET_HEADER)
    if not expected or not provided:
        return False  # fail closed
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def find_line_id(message: dict, payload: dict) -> Optional[str]:
    call = _dict(message.get("call")) or _dict(payload.get("call"))
    overrides = _dict(call.get("assistantOverrides"))
    for source in (
        overrides.get("variableValues"),
        _dict(call.get("artifact")).get("variableValues"),
        _dict(message.get("artifact")).get("variableValues"),
        overrides.get("metadata"),
        call.get("metadata"),
    ):
        line_id = _dict(source).get("line_id")
        if isinstance(line_id, str) and line_id:
            return line_id
    return None


def parse_tool_call(tool_call: dict) -> dict:
    """Both shapes: {function: {name, arguments}} and {name, parameters}."""
    function = _dict(tool_call.get("function"))
    name = function.get("name") or tool_call.get("name")
    arguments = None
    for source, key in ((function, "arguments"), (function, "parameters"), (tool_call, "arguments"), (tool_call, "parameters")):
        if source.get(key) is not None:
            arguments = source[key]
            break
    return {"id": tool_call.get("id"), "name": name if isinstance(name, str) else "", "arguments": arguments}


def _remember_call_id(line_id: Optional[str], message: dict) -> None:
    call_id = _dict(message.get("call")).get("id")
    if line_id and isinstance(call_id, str):
        with PlatformStore() as platform:
            platform.execute("UPDATE lines SET vapi_call_id = COALESCE(vapi_call_id, ?) WHERE id = ?", (call_id, line_id))


def _handle_tool_calls(message: dict, payload: dict) -> list:
    line_id = find_line_id(message, payload)
    _remember_call_id(line_id, message)
    raw = message.get("toolCallList") or message.get("toolCalls") or []
    calls = [parse_tool_call(c) for c in raw if isinstance(c, dict)]
    # One webhook request is one batch: a confirm cannot ride along with its prepare.
    results = run_tool_calls(line_id, calls, batch_id=secrets.token_urlsafe(8))
    return [{"name": r["name"], "toolCallId": r["id"], "result": json.dumps(r["result"])} for r in results]


def _handle_end_of_call(message: dict, payload: dict) -> None:
    line_id = find_line_id(message, payload)
    if not line_id:
        return
    # Only a short machine-readable reason is kept: no transcript, summary or audio.
    reason = message.get("endedReason")
    if not (isinstance(reason, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", reason)):
        reason = None
    if lines.end_line(line_id, outcome="ended", reason=reason):
        store_metrics(line_id, message)


@router.post("/lines/webhook")
@limiter.exempt
async def lines_webhook(request: Request):
    if not _secret_valid(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        payload = _dict(await request.json())
    except ValueError:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    message = _dict(payload.get("message"))
    kind = message.get("type")
    if kind in ("tool-calls", "end-of-call-report"):
        log_first(kind, payload)  # TEMPORARY, see payload_keys.py
    if kind == "tool-calls":
        return {"results": await run_in_threadpool(_handle_tool_calls, message, payload)}
    if kind == "end-of-call-report":
        await run_in_threadpool(_handle_end_of_call, message, payload)
    return {"ok": True}
