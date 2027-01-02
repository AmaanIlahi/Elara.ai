"""Runs a batch of tool calls on one line. The webhook and the text harness both
come through here, so they behave the same."""

import json
import logging
import secrets
import time
from typing import List, Optional

from app.agent import events
from app.agent.schemas import args_model
from app.agent.tools import TOOLS
from app.clinics.registry import get_clinic
from app.clinics.store import ClinicStore, PlatformStore
from app.lines import service as lines

logger = logging.getLogger("elara.agent")

# VAPI's own tool. It ends the call itself; if it is also sent to us, it is not an error.
END_CALL = "endCall"

LINE_CLOSED = {"status": "line_closed", "say": "This line is closed. Please start a new call."}
ENDED = {"status": "ok", "say": ""}
FAILED = {"status": "error", "say": "Sorry, something went wrong on my side. Let me try another way."}


def _load_line(line_id: Optional[str]):
    with PlatformStore() as platform:
        line = lines.get_line(platform, line_id)
    return line if lines.is_live(line) and get_clinic(line.clinic_id) else None


def parse_arguments(raw) -> dict:
    """VAPI sends arguments as an object or as a JSON string."""
    if isinstance(raw, str):
        raw = json.loads(raw) if raw.strip() else {}
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("arguments are not an object")
    return raw


def run_tool_calls(line_id: Optional[str], calls: List[dict], batch_id: Optional[str] = None) -> List[dict]:
    """calls are {"id", "name", "arguments"}. Returns one result dict per call.

    One line opens one clinic file, and a failing tool never stops the others.
    """
    batch_id = batch_id or secrets.token_urlsafe(8)
    first = _load_line(line_id)
    if first is None:
        return [
            {"id": c["id"], "name": c["name"], "result": dict(ENDED if c["name"] == END_CALL else LINE_CLOSED)}
            for c in calls
        ]

    results = []
    with ClinicStore(first.clinic_id) as store:
        for call in calls:
            started = time.perf_counter()
            # Re-read each time: switch_line may have closed the line mid-batch.
            line = _load_line(line_id)
            name = call["name"]
            known = name in TOOLS or name == END_CALL
            args = None
            if name == END_CALL:
                result = dict(ENDED)
            elif line is None:
                result = dict(LINE_CLOSED)
            elif not known:
                result = {"status": "error", "say": "I can't do that."}
            else:
                line.batch_id = batch_id
                function = TOOLS[name][0]
                try:
                    args = args_model(function).model_validate(parse_arguments(call.get("arguments")))
                    result = function(store, line, args)
                except Exception as error:
                    # The type only: messages can carry what the caller said.
                    logger.error("[AGENT] tool %s failed: %s", name, type(error).__name__)
                    result = dict(FAILED)
            ms = round((time.perf_counter() - started) * 1000)
            tool = name if known else "unknown"
            caller = line.caller_first_name if line else None
            summary = events.summarize(tool, first.clinic_id, args, result, caller)
            events.record(line_id, first.clinic_id, "tool", tool, result["status"], summary, ms)
            if result["status"] == "switching":
                events.record(line_id, first.clinic_id, "switch", status="switching", summary=result["to"])
            results.append({"id": call["id"], "name": name, "result": result})
    return results
