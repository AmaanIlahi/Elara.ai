"""The spoken read-back, and what the model is told about names and digits."""

import json

from app.agent.prompt import SYSTEM_PROMPT
from app.clinics.store import PlatformStore
from tests.v2.conftest import JANE


def test_the_read_back_spells_both_names_and_gives_the_whole_number(open_call):
    call = open_call("hudson-ortho")
    person = {**JANE, "first_name": "Mary Ann", "last_name": "O'Kraav-Lee"}
    say = call.prepare(call.slot("knee"), person)["say"]
    assert "First name spelled M, A, R, Y, space, A, N, N." in say
    assert "Last name spelled O, apostrophe, K, R, A, A, V, hyphen, L, E, E." in say
    assert "phone number 2 1 2, 5 5 5, 0 1 7 7." in say
    assert "ending" not in say and say.endswith("Is that right?")


def test_the_spelling_and_number_stay_out_of_events_and_logs(open_call, caplog):
    call = open_call("hudson-ortho")
    with caplog.at_level("DEBUG"):
        assert call.prepare(call.slot("knee"), JANE)["status"] == "read_back"
    with PlatformStore() as platform:
        stored = json.dumps([dict(r) for r in platform.all("SELECT * FROM events")])
    for private in ("Jane", "Rowe", "R, O, W, E", "2125550177", "0177", "0 1 7 7", "1990"):
        assert private not in stored and private not in caplog.text, private


def test_nine_digits_are_refused_with_the_count(open_call):
    call = open_call("hudson-ortho")
    result = call.prepare(call.slot("knee"), {**JANE, "phone": "212 555 017"})
    assert result["status"] == "invalid" and "draft_id" not in result
    assert "only heard 9 digits" in result["say"] and "whole number again" in result["say"]


def test_no_digit_count_when_no_number_was_given(open_call):
    call = open_call("hudson-ortho")
    assert "digits" not in call.prepare(call.slot("knee"), {**JANE, "phone": ""})["say"]


def test_the_prompt_covers_names_digits_and_corrections():
    for rule in ("one per turn", "the letters win over the word", "two a's", "join them in the order",
                 "Never add, drop or guess one", "how many you heard", "ask only for the wrong detail"):
        assert rule in SYSTEM_PROMPT, rule
