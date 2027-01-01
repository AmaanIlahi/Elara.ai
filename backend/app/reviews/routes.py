"""The staff inbox. The demo has no login: each visitor plays staff for their own
requests, plus the seed ones (ARCHITECTURE_V2.md sections 9 and 12)."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.clinics.maintenance import refresh_clinic
from app.clinics.registry import get_clinic
from app.clinics.store import ClinicStore
from app.core.limiter import default_limit, limiter
from app.lines.visitor import read_visitor_id
from app.reviews import service

router = APIRouter(tags=["reviews"])


class Decision(BaseModel):
    decision: Literal["approve", "decline"]


def _config(clinic_id: str):
    config = get_clinic(clinic_id)
    if config is None:
        raise HTTPException(status_code=404, detail="That clinic is not on this network.")
    return config


@router.get("/clinics/{clinic_id}/reviews")
@default_limit
def list_reviews(clinic_id: str, request: Request):
    config = _config(clinic_id)
    with ClinicStore(config.id) as store:
        refresh_clinic(store, config)
        return {"reviews": service.list_reviews(store, config, read_visitor_id(request))}


@router.post("/clinics/{clinic_id}/reviews/{review_id}")
@limiter.limit("30/minute")
def decide_review(clinic_id: str, review_id: str, body: Decision, request: Request):
    config = _config(clinic_id)
    with ClinicStore(config.id) as store:
        try:
            return service.decide(store, config, review_id, read_visitor_id(request), body.decision)
        except service.ReviewNotFound:
            raise HTTPException(status_code=404, detail="No such request.")
        except service.ReviewConflict as conflict:
            raise HTTPException(status_code=409, detail=f"This request was already {conflict}.")
