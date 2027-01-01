"""TEST_CASES.md, "Misheard speech" (unit cases)."""

from datetime import date

import pytest

from app.agent.matching import spoken_phone
from app.services.intake_service import normalize_dob
from app.services.spoken_dates import parse_spoken_dob
from tests.v2.conftest import JANE


def test_stt_01_spoken_month():
    assert normalize_dob("march fourth nineteen ninety") == "1990-03-04"


def test_stt_02_three_numbers():
    assert normalize_dob("3 4 90") == "1990-03-04"


def test_stt_03_all_spoken_digits():
    assert normalize_dob("oh three oh four nineteen ninety") == "1990-03-04"


def test_stt_04_impossible_date(open_call):
    assert normalize_dob("february thirtieth nineteen ninety") is None
    call = open_call("hudson-ortho")
    result = call.prepare(call.slot("knee"), {**JANE, "dob": "february thirtieth nineteen ninety"})
    assert result["status"] == "invalid" and "date of birth" in result["say"]


def test_stt_05_no_fuzzy_names(open_call):
    smith = {"first_name": "John", "last_name": "Smith", "dob": "1990-03-04"}
    call = open_call("hudson-ortho")
    miss = call("find_my_appointment", **{**smith, "last_name": "Smyth"})
    assert miss["status"] == "no_match"
    assert "smith" not in miss["say"].lower() and "close" not in miss["say"].lower()
    assert "spell" in miss["say"]
    assert call("find_my_appointment", **{**smith, "first_name": " JOHN ", "last_name": "smíth"})["status"] == "ok"


def test_stt_06_nine_digit_phone(open_call):
    call = open_call("hudson-ortho")
    assert call.prepare(call.slot("knee"), {**JANE, "phone": "212555017"})["status"] == "invalid"


@pytest.mark.parametrize(
    "spoken,expected",
    [
        ("3/4/90", "1990-03-04"),
        ("the twenty first of may two thousand and five", "2005-05-21"),
        ("january first nineteen oh five", "1905-01-01"),
        ("june 3 two thousand twelve", "2012-06-03"),
        ("03041990", "1990-03-04"),
        ("march fourth", None),
        ("march fourth banana ninety", None),
    ],
)
def test_more_spoken_dates(spoken, expected):
    assert normalize_dob(spoken) == expected


def test_a_two_digit_year_is_never_in_the_future():
    today = date(2027, 1, 5)
    assert parse_spoken_dob("1 5 27", today) == "2027-01-05"
    assert parse_spoken_dob("1 6 27", today) == "1927-01-06"
    assert parse_spoken_dob("3 4 30", today) == "1930-03-04"


def test_spoken_phone():
    assert spoken_phone("two one two, five five five, oh one seven seven") == "2125550177"
    assert spoken_phone("two one two triple five oh one double seven") == "2125550177"
    assert spoken_phone("+1 (212) 555-0177") == "2125550177"
