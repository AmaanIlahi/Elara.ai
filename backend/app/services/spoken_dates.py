"""Dates of birth as speech-to-text writes them: "march fourth nineteen ninety",
"3 4 90", "oh three oh four nineteen ninety".

Used only when the typed formats in intake_service did not match. The whole
string has to make sense: one unknown word and nothing is returned.
"""

import re
from datetime import date
from typing import List, Optional

_MONTHS = {
    name: index
    for index, names in enumerate(
        [
            ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",),
            ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"),
            ("october", "oct"), ("november", "nov"), ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}

_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "ninth": 9,
}
_TEENS = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "tenth": 10, "eleventh": 11, "twelfth": 12,
    "thirteenth": 13, "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17,
    "eighteenth": 18, "nineteenth": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
    "ninety": 90, "twentieth": 20, "thirtieth": 30,
}
_ZEROS = {"oh", "o", "zero"}
_FILLERS = {"the", "of", "born", "on", "in"}


def _tokens(text: str) -> List[str]:
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text.lower())
    return [t for t in re.split(r"[\s,./\\-]+", text) if t and t not in _FILLERS]


def _parts(tokens: List[str]) -> Optional[list]:
    """Each token group becomes ("month", n) or ("number", n)."""
    parts = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        if token in _MONTHS:
            parts.append(("month", _MONTHS[token]))
        elif token.isdigit():
            if len(token) == 8 and len(tokens) == 1:  # 03041990
                return [("number", int(token[:2])), ("number", int(token[2:4])), ("number", int(token[4:]))]
            parts.append(("number", int(token)))
        elif token in _ZEROS and following in _UNITS:
            parts.append(("number", _UNITS[following]))
            index += 1
        elif token in _TENS:
            value = _TENS[token]
            if following in _UNITS:
                value += _UNITS[following]
                index += 1
            parts.append(("number", value))
        elif token in _UNITS and following == "thousand":
            value = _UNITS[token] * 1000
            index += 1
            rest = tokens[index + 1 :]
            if rest[:1] == ["and"]:
                rest = rest[1:]
                index += 1
            if rest:
                tail = _parts(rest)
                if tail is None or len(tail) != 1 or tail[0][0] != "number" or tail[0][1] > 99:
                    return None
                value += tail[0][1]
                index = len(tokens)
            parts.append(("number", value))
        elif token in _UNITS:
            parts.append(("number", _UNITS[token]))
        elif token in _TEENS:
            parts.append(("number", _TEENS[token]))
        else:
            return None
        index += 1
    return parts


def _year(numbers: List[int]) -> Optional[int]:
    if len(numbers) == 1:
        return numbers[0]
    if len(numbers) == 2 and numbers[0] in (18, 19, 20) and 0 <= numbers[1] <= 99:
        return numbers[0] * 100 + numbers[1]
    return None


def _date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_spoken_dob(text: str, today: Optional[date] = None) -> Optional[str]:
    today = today or date.today()
    parts = _parts(_tokens(text))
    if not parts or len(parts) < 3:
        return None
    months = [i for i, (kind, _) in enumerate(parts) if kind == "month"]
    if len(months) > 1:
        return None

    if months:
        position = months[0]
        month = parts[position][1]
        numbers = [value for kind, value in parts if kind == "number"]
        if position not in (0, 1) or len(numbers) < 2:
            return None
        day, year = numbers[0], _year(numbers[1:])
    else:
        numbers = [value for _, value in parts]
        month, day, year = numbers[0], numbers[1], _year(numbers[2:])
        if month > 12 and day <= 12:  # only readable day-first
            month, day = day, month
    if year is None:
        return None

    if year < 100:
        # A two-digit year means this century only if that is not in the future.
        recent = _date(2000 + year, month, day)
        result = recent if recent and recent <= today else _date(1900 + year, month, day)
    elif year < 1000:
        return None
    else:
        result = _date(year, month, day)
    return result.isoformat() if result else None
