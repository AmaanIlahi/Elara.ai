"""Public clinic list and line open/close (ARCHITECTURE_V2.md section 9).

Every endpoint needs its own slowapi decorator; see app/core/limiter.py.
"""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.clinics.registry import get_clinic, load_clinics
from app.core.limiter import client_key, default_limit, limiter
from app.lines import service
from app.lines.visitor import issue_visitor_id

router = APIRouter(tags=["lines"])


class OpenLineRequest(BaseModel):
    clinic_id: str = Field(max_length=40)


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
    visitor_id = issue_visitor_id(request)
    try:
        line = service.open_line(config, visitor_id, client_key(request))
    except service.LineCapReached:
        raise HTTPException(status_code=429, detail="The demo has reached today's call limit. Please try again tomorrow.")
    return {
        "line_id": line.id,
        "visitor_id": visitor_id,
        "clinic": {"id": config.id, "name": config.name},
        "variables": service.line_variables(config),
    }


@router.post("/lines/{line_id}/end")
@default_limit
def end_line(line_id: str, request: Request):
    # No visitor header here: navigator.sendBeacon cannot set one, and the
    # unguessable line_id is what authorizes the hang-up.
    if not service.end_line(line_id, outcome="browser_hangup"):
        raise HTTPException(status_code=404, detail="No such line.")
    return {"ok": True}
