"""Turning spoken words into a doctor, a day, a clinic or a phone number."""

import re
from datetime import date, timedelta
from typing import Callable, List, Optional, Tuple

from app.clinics.config import WEEKDAYS, ClinicConfig

_DAY_WORDS = {
    "monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu", "friday": "fri",
    "saturday": "sat", "sunday": "sun",
}
_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december",
)
_DIGIT_WORDS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9",
}
DAY_AND_MONTH_WORDS = set(_DAY_WORDS) | set(_DAY_WORDS.values()) | set(_MONTHS)


def words(text: str) -> List[str]:
    text = (text or "").casefold().replace("\u2019", "'").replace("'s", "").replace("'", "")
    return re.findall(r"[a-z0-9]+", text)


def _singular(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _phrase_in(phrase: str, text_words: List[str]) -> bool:
    haystack = " " + " ".join(_singular(w) for w in text_words) + " "
    return " " + " ".join(_singular(w) for w in words(phrase)) + " " in haystack


def doctors_for_reason(config: ClinicConfig, reason: str) -> list:
    """Doctors whose treats list (or specialty) appears in the reason."""
    said = words(reason)
    by_treats = [d for d in config.doctors if any(_phrase_in(term, said) for term in d.treats)]
    if by_treats:
        # "skin check" should not also pull in everyone who treats "skin".
        longest = {
            d.id: max(len(words(t)) for t in d.treats if _phrase_in(t, said)) for d in by_treats
        }
        best = max(longest.values())
        return [d for d in by_treats if longest[d.id] == best]
    return [d for d in config.doctors if _phrase_in(d.specialty, said)]


def doctor_by_name(config: ClinicConfig, name: str) -> list:
    said = {w for w in words(name) if w not in {"dr", "doctor"}}
    if not said:
        return []
    return [d for d in config.doctors if d.id == name or said <= set(words(d.name))]


def clean_name(value: str) -> Optional[str]:
    """A name fit to store and speak, or None. Braces and digits never pass."""
    name = " ".join((value or "").split())
    if not name or len(name) > 60 or not all(c.isalpha() or c in " -'.\u2019" for c in name):
        return None
    return name


def parse_day(text: str, today: date) -> Tuple[bool, Optional[Callable[[date], bool]]]:
    """(understood, filter). An empty string is understood and filters nothing."""
    said = words(text)
    if not said or said in (["any"], ["anytime"], ["any", "day"]):
        return True, None
    iso = re.fullmatch(r"\s*(\d{4}-\d{2}-\d{2})\s*", text)
    if iso:
        try:
            wanted = date.fromisoformat(iso.group(1))
        except ValueError:
            return False, None
        return True, lambda d: d == wanted
    if "today" in said:
        return True, lambda d: d == today
    if "tomorrow" in said:
        return True, lambda d: d == today + timedelta(days=1)
    for index, month in enumerate(_MONTHS, start=1):
        if month in said:
            numbers = [re.sub(r"(st|nd|rd|th)$", "", w) for w in said]
            days = [int(n) for n in numbers if n.isdigit() and 1 <= int(n) <= 31]
            if days:
                return True, lambda d, m=index, n=days[0]: (d.month, d.day) == (m, n)
    for spoken, short in _DAY_WORDS.items():
        if spoken in said or short in said:
            weekday = WEEKDAYS.index(short)
            return True, lambda d: d.weekday() == weekday
    return False, None


def part_of_day_matches(part: str, hour: int) -> bool:
    said = words(part)
    if "morning" in said:
        return hour < 12
    if "afternoon" in said:
        return 12 <= hour < 17
    if "evening" in said:
        return hour >= 17
    return True


def spoken_phone(text: str) -> str:
    """Turns "two one two, five five five ..." into digits; leaves digits alone."""
    tokens = re.findall(r"[a-z]+|\d+|[^a-z\d]+", (text or "").casefold())
    if not any(t in _DIGIT_WORDS for t in tokens):
        value = text or ""
    else:
        pieces, repeat = [], 1
        for token in tokens:
            if token in ("double", "triple"):
                repeat = 2 if token == "double" else 3
            elif token in _DIGIT_WORDS or token.isdigit():
                pieces.append(_DIGIT_WORDS.get(token, token) * repeat)
                repeat = 1
            elif token.strip(" ,.-()"):
                return text  # an unknown word: let validation reject it
        value = "".join(pieces)
    digits = re.sub(r"[\s().-]", "", value)
    if re.fullmatch(r"\+?1\d{10}", digits):
        digits = digits[-10:]
    return digits
