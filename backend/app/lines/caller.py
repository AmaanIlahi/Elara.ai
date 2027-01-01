"""Simulated caller ID: what a real phone line would tell us about who is calling.

It proves nothing. It saves the caller from spelling their name and number, and
every lookup still needs the date of birth. It is kept on the line only, erased
when the line ends, and never logged or put in events.
"""

from dataclasses import dataclass, field
from typing import Optional

from app.agent.matching import clean_name
from app.services.intake_service import normalize_us_phone


@dataclass
class CallerId:
    first_name: str = field(repr=False)
    last_name: str = field(repr=False)
    phone: str = field(repr=False)


def clean_caller(first_name: str, last_name: str, phone: str) -> Optional[CallerId]:
    """None if any part is unusable: a half caller ID is not worth having."""
    first, last = clean_name(first_name), clean_name(last_name)
    number = normalize_us_phone(phone or "") if len(phone or "") <= 60 else None
    if not (first and last and number):
        return None
    return CallerId(first, last, number)
