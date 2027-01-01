"""Public clinic list and line open/close (ARCHITECTURE_V2.md section 9).

Every endpoint needs its own slowapi decorator; see app/core/limiter.py.
"""

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.clinics.faults import set_calendar_offline
from app.clinics.registry import get_clinic, load_clinics
from app.clinics.store import PlatformStore
from app.core.limiter import client_key, default_limit, limiter
from app.lines import service
from app.lines.caller import clean_caller
from app.lines.stream import event_stream
from app.lines.visitor import issue_visitor_id, read_visitor_id

router = APIRouter(tags=["lines"])


class CallerRequest(BaseModel):
    first_name: str
    last_name: str
    phone: str


class OpenLineRequest(BaseModel):
    clinic_id: str = Field(max_length=40)
    caller: Optional[CallerRequest] = None  # simulated caller ID


class FaultRequest(BaseModel):
    calendar_offline: bool


@router.get("/clinics")
@default_limit
def list_clinics(request: Request):
    clinics = [
        {
            "id": c.id,
            "name": c.name,
            "summary": c.summary,
            "specialties": sorted({d.specialty for d in c.doctors}),
        }
        for c in load_clinics().values()
    ]
    return {"clinics": clinics, "visitor_id": issue_visitor_id(request)}


@router.post("/lines")
@limiter.limit("12/hour")
@limiter.limit("60/day", key_func=lambda: "all-clients")
def open_line(body: OpenLineRequest, request: Request):
    config = get_clinic(body.clinic_id)
    if config is None:
        raise HTTPException(status_code=404, detail="That clinic is not on this network.")
    caller = None
    if body.caller:
        caller = clean_caller(body.caller.first_name, body.caller.last_name, body.caller.phone)
        if caller is None:
            raise HTTPException(status_code=422, detail="Enter a first name, last name and 10-digit US phone number.")
    visitor_id = issue_visitor_id(request)
    try:
        line = service.open_line(config, visitor_id, client_key(request), caller)
    except service.LineCapReached:
        raise HTTPException(status_code=429, detail="The demo has reached today's call limit. Please try again tomorrow.")
    return {
        "line_id": line.id,
        "visitor_id": visitor_id,
        "clinic": {"id": config.id, "name": config.name},
        "variables": service.line_variables(config, line.caller_first_name or ""),
    }


@router.post("/lines/{line_id}/end")
@default_limit
def end_line(line_id: str, request: Request):
    # No visitor header here: navigator.sendBeacon cannot set one, and the
    # unguessable line_id is what authorizes the hang-up.
    if not service.end_line(line_id, outcome="browser_hangup"):
        raise HTTPException(status_code=404, detail="No such line.")
    return {"ok": True}


@router.get("/lines/{line_id}/events")
@limiter.exempt
def line_events(line_id: str, request: Request):
    with PlatformStore() as platform:
        if service.get_line(platform, line_id) is None:
            raise HTTPException(status_code=404, detail="No such line.")
    last = request.headers.get("last-event-id", "")
    return StreamingResponse(
        event_stream(line_id, request, int(last) if last.isdigit() else 0),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/clinics/{clinic_id}/faults")
@limiter.limit("30/minute")
def set_fault(clinic_id: str, body: FaultRequest, request: Request):
    """The simulated outage switch: one visitor, one clinic."""
    if get_clinic(clinic_id) is None:
        raise HTTPException(status_code=404, detail="That clinic is not on this network.")
    visitor_id = read_visitor_id(request)
    if visitor_id is None:
        raise HTTPException(status_code=400, detail="Missing visitor id. Reload the page.")
    set_calendar_offline(visitor_id, clinic_id, body.calendar_offline)
    return {"clinic_id": clinic_id, "calendar_offline": body.calendar_offline}
