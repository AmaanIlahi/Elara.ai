"""Clinic config models and validation (ARCHITECTURE_V2.md section 5).

Config text reaches the model's prompt, so it is treated as untrusted.
"""

import json
import re
from datetime import date
from pathlib import Path
from typing import Dict, List, Tuple
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.clinics.brief import build_brief

CLINIC_ID_PATTERN = re.compile(r"[a-z0-9-]{3,40}")
MAX_TEXT = 300
MAX_BRIEF = 2000
MAX_FILE_BYTES = 64_000
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# VAPI renders variables with Liquid, so both kinds of Liquid delimiter are refused.
TEMPLATE_MARKERS = ("{{", "}}", "{%", "%}")


class ConfigError(ValueError):
    """A clinic file that cannot be used. The message is safe to log."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _minutes(value: str) -> int:
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError(f"time '{value}' is not 24-hour HH:MM")
    return int(value[:2]) * 60 + int(value[3:])


class PatientAge(_Strict):
    min: int = Field(ge=0, le=120)
    max: int = Field(ge=0, le=120)

    @model_validator(mode="after")
    def ordered(self):
        if self.min > self.max:
            raise ValueError("patient_age min is above max")
        return self


class Booking(_Strict):
    min_notice_hours: int = Field(ge=0, le=168)
    max_days_ahead: int = Field(ge=1, le=365)
    patient_age: PatientAge


class Review(_Strict):
    age_margin_years: int = Field(default=0, ge=0, le=5)
    short_notice: bool = False


class Doctor(_Strict):
    id: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    name: str = Field(min_length=1)
    specialty: str = Field(min_length=1)
    treats: List[str] = Field(min_length=1, max_length=30)
    days: List[str] = Field(min_length=1)
    times: List[str] = Field(min_length=1, max_length=48)
    visit_minutes: int = Field(ge=5, le=240)
    accepts_new_patients: bool = True

    @field_validator("treats")
    @classmethod
    def treats_not_blank(cls, value):
        if any(not item.strip() for item in value):
            raise ValueError("treats has a blank entry")
        return value

    @field_validator("days")
    @classmethod
    def known_days(cls, value):
        unknown = [day for day in value if day not in WEEKDAYS]
        if unknown:
            raise ValueError(f"unknown day '{unknown[0]}'")
        return value

    @model_validator(mode="after")
    def no_overlap(self):
        starts = sorted(_minutes(t) for t in self.times)
        for first, second in zip(starts, starts[1:]):
            if second < first + self.visit_minutes:
                raise ValueError(f"doctor '{self.id}' has overlapping times for {self.visit_minutes}-minute visits")
        return self


class Faq(_Strict):
    q: str
    a: str


class ClinicConfig(_Strict):
    id: str
    name: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    timezone: str
    address: str
    phone: str
    greeting: str = Field(min_length=1)
    hours: Dict[str, Tuple[str, str]]
    closed_dates: List[str] = Field(default_factory=list, max_length=60)
    booking: Booking
    review: Review = Field(default_factory=Review)
    doctors: List[Doctor] = Field(min_length=1, max_length=20)
    faq: List[Faq] = Field(default_factory=list, max_length=20)
    handoff: str

    @field_validator("id")
    @classmethod
    def safe_id(cls, value):
        if not CLINIC_ID_PATTERN.fullmatch(value):
            raise ValueError("id must match ^[a-z0-9-]{3,40}$")
        return value

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value):
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError(f"unknown timezone '{value[:60]}'")
        return value

    @field_validator("hours")
    @classmethod
    def valid_hours(cls, value):
        for day, (opens, closes) in value.items():
            if day not in WEEKDAYS:
                raise ValueError(f"unknown day '{day[:20]}' in hours")
            if _minutes(opens) >= _minutes(closes):
                raise ValueError(f"{day} opens at or after it closes")
        return value

    @field_validator("closed_dates")
    @classmethod
    def valid_dates(cls, value):
        for item in value:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", item):
                raise ValueError("closed_dates entries must be YYYY-MM-DD")
            date.fromisoformat(item)
        return value

    @model_validator(mode="after")
    def consistent(self):
        ids = [doctor.id for doctor in self.doctors]
        if len(ids) != len(set(ids)):
            raise ValueError("doctor ids repeat")
        for doctor in self.doctors:
            for day in doctor.days:
                if day not in self.hours:
                    raise ValueError(f"doctor '{doctor.id}' works on {day}, when the clinic is closed")
                opens, closes = (_minutes(t) for t in self.hours[day])
                for time_text in doctor.times:
                    start = _minutes(time_text)
                    if start < opens or start + doctor.visit_minutes > closes:
                        raise ValueError(
                            f"doctor '{doctor.id}' visit at {time_text} on {day} is outside opening hours"
                        )
        for field_path, text in _strings(self.model_dump()):
            if len(text) > MAX_TEXT:
                raise ValueError(f"{field_path} is longer than {MAX_TEXT} characters")
            if any(marker in text for marker in TEMPLATE_MARKERS):
                raise ValueError(f"{field_path} contains template braces")
        length = len(build_brief(self))
        if length > MAX_BRIEF:
            raise ValueError(f"clinic brief is {length} characters, over the {MAX_BRIEF} limit")
        return self

    def doctor(self, doctor_id: str):
        return next((d for d in self.doctors if d.id == doctor_id), None)


def _strings(value, path=""):
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield path or "key", str(key)
            yield from _strings(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _strings(item, f"{path}.{index}")


def _reason(error: ValidationError) -> str:
    parts = []
    for item in error.errors()[:3]:
        where = ".".join(str(p) for p in item["loc"])
        message = item["msg"]
        if item["type"] == "extra_forbidden":
            message = "unknown field"
        parts.append(f"{where}: {message}" if where else message)
    return "; ".join(parts)


def load_clinic_config(path: Path) -> ClinicConfig:
    """Read and validate one clinic file. Raises ConfigError with a readable reason."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ConfigError("file is too large")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        config = ClinicConfig.model_validate(data)
    except ConfigError:
        raise
    except ValidationError as error:
        raise ConfigError(_reason(error))
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"could not read file ({type(error).__name__})")
    except (ValueError, RecursionError) as error:
        raise ConfigError(f"not valid JSON: {error}")
    if config.id != path.stem:
        raise ConfigError(f"id '{config.id}' does not match the file name")
    return config
