"""Server-sent events for one line: replay what happened, then follow."""

import asyncio
import json

from fastapi import Request
from fastapi.concurrency import run_in_threadpool

from app.agent.events import events_after
from app.clinics.store import PlatformStore
from app.lines import service

POLL_SECONDS = 0.5
# A closed line is polled a few more times, because the last events (a switch,
# for one) are written just after it closes.
CLOSED_POLLS = 3
HEARTBEAT_POLLS = 30

# line_id -> the one stream allowed to follow it. A reconnect replaces the old one.
_current: dict = {}


def _is_live(line_id: str) -> bool:
    with PlatformStore() as platform:
        return service.is_live(service.get_line(platform, line_id))


async def event_stream(line_id: str, request: Request, last_id: int = 0):
    token = object()
    _current[line_id] = token
    idle = closed = 0
    try:
        while _current.get(line_id) is token and not await request.is_disconnected():
            live = await run_in_threadpool(_is_live, line_id)
            new = await run_in_threadpool(events_after, line_id, last_id)
            for event in new:
                last_id = event["id"]
                yield f"id: {last_id}\ndata: {json.dumps(event)}\n\n"
            if not live and not new:
                closed += 1
                if closed >= CLOSED_POLLS:
                    yield 'data: {"kind": "end"}\n\n'
                    return
            idle = 0 if new else idle + 1
            if idle >= HEARTBEAT_POLLS:
                idle = 0
                yield ": keep-alive\n\n"
            await asyncio.sleep(POLL_SECONDS)
    finally:
        if _current.get(line_id) is token:
            del _current[line_id]
