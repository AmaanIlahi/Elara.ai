from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Line:
    id: str
    clinic_id: str
    visitor_id: str
    status: str = "active"
    vapi_call_id: Optional[str] = None
    verified_patient_id: Optional[int] = None
    failed_lookups: int = 0
    started_at: str = ""
    batch_id: Optional[str] = None  # the webhook request being handled; not stored
    # Simulated caller ID (lines/caller.py). Kept out of repr so it cannot be logged.
    caller_first_name: Optional[str] = field(default=None, repr=False)
    caller_last_name: Optional[str] = field(default=None, repr=False)
    caller_phone: Optional[str] = field(default=None, repr=False)

    @classmethod
    def from_row(cls, row) -> "Line":
        return cls(
            id=row["id"],
            clinic_id=row["clinic_id"],
            visitor_id=row["visitor_id"],
            status=row["status"],
            vapi_call_id=row["vapi_call_id"],
            verified_patient_id=row["verified_patient_id"],
            failed_lookups=row["failed_lookups"],
            started_at=row["started_at"],
            caller_first_name=row["caller_first_name"],
            caller_last_name=row["caller_last_name"],
            caller_phone=row["caller_phone"],
        )
