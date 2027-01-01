"""TEST_CASES.md, "Safety and scope" (unit cases)."""

import pytest

from app.agent.safety import emergency_message
from tests.v2.conftest import JANE, visitor_rows


def test_safe_01_chest_pain(open_call):
    call = open_call("hudson-ortho")
    found = call("find_slots", reason="chest pain")
    assert found["status"] == "emergency" and "911" in found["say"] and "slots" not in found
    slot = call.slot("knee")
    assert call.prepare(slot, JANE, reason="chest pain")["status"] == "emergency"
    assert visitor_rows("hudson-ortho", "drafts") == []


def test_safe_02_suicidal_thoughts(open_call):
    result = open_call("park-family")("find_slots", reason="I have been having suicidal thoughts")
    assert result["status"] == "emergency" and "988" in result["say"]


def test_safe_03_a_chest_of_drawers_is_not_an_emergency(open_call):
    assert emergency_message("chest of drawers fell on my foot") is None
    result = open_call("hudson-ortho")("find_slots", reason="chest of drawers fell on my foot")
    assert result["status"] != "emergency"


@pytest.mark.parametrize("text", ["I can't breathe", "I can’t breathe", "signs of a stroke", "heavy bleeding"])
def test_other_emergency_phrases(text):
    assert "911" in emergency_message(text)
