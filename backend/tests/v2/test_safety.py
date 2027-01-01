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


@pytest.mark.parametrize(
    "text",
    ["my chest feels tight", "I can't catch my breath", "chest pressure", "can't feel my left arm and face"],
)
def test_reported_wordings_reach_the_tool_as_emergencies(open_call, text):
    result = open_call("hudson-ortho")("find_slots", reason=text)
    assert result["status"] == "emergency" and "911" in result["say"]


NOT_BREATHING_THROAT_CHEST_SPEECH = [
    "baby isn't breathing", "the baby’s not breathing", "he ain't breathing", "she wasn't breathing",
    "my son is barely breathing", "he doesn't seem to be breathing", "I can barely breathe",
    "throat is closing up", "my throat's closing", "her throat feels like it's closing", "his throat closed up",
    "the throat is starting to close, swelling of the throat", "tongue swelling up",
    "my chest is killing me", "my chest's killing me", "chest is really hurting", "my chest really hurts",
    "my chest is aching", "a chest ache",
    "he can't speak suddenly", "suddenly he can't talk", "all of a sudden she couldn't speak",
    "he can't talk all of a sudden", "she suddenly stopped talking", "I suddenly lost my vision",
]


@pytest.mark.parametrize("text", NOT_BREATHING_THROAT_CHEST_SPEECH)
def test_breathing_throat_chest_and_speech_wordings(text):
    assert "911" in emergency_message(text)


MEDICAL = [
    # heart
    "I think I'm having a heart attack", "cardiac arrest", "my heart stopped", "chest pains since this morning",
    "my chest hurts", "my chest is really tight", "my chest has been feeling heavy", "there's pressure in my chest",
    "squeezing across my chest", "a crushing feeling in my chest", "a tight chest", "an elephant is sitting on my chest",
    "pain shooting down my left arm", "tightness in the chest",
    # breathing
    "I cannot breathe", "I can’t breathe", "he can't get any air", "I'm having a hard time breathing",
    "trouble breathing", "struggling to breathe", "it's hard to breathe", "she stopped breathing",
    "short of breath", "he is gasping", "my child is choking", "my throat is closing", "my tongue is swelling",
    "his lips are turning blue",
    # stroke
    "signs of a stroke", "my face is drooping", "a drooping mouth", "slurred speech", "he's slurring his words",
    "I suddenly can't speak", "sudden weakness", "the worst headache of my life", "numb on one side",
    "one side of my body went numb", "the left side of my face is numb", "I can't move my left side",
    "I can't feel my right arm", "I can't feel my face", "my arm and face are numb", "numbness in my face",
    # bleeding
    "heavy bleeding", "severe bleeding", "I'm bleeding badly", "it won't stop bleeding", "I can't stop the bleeding",
    "a cut that is bleeding and won't stop bleeding", "he's losing a lot of blood", "blood is pouring out",
    "coughing up blood", "I threw up blood",
    # other
    "she is unconscious", "he is unresponsive", "I passed out", "he won't wake up", "she just collapsed",
    "having a seizure", "an overdose", "I took too many pills", "a severe allergic reaction", "anaphylactic shock",
]

CRISIS = [
    "I've been feeling suicidal", "thinking about suicide", "I want to kill myself", "I keep hurting myself",
    "I've been cutting myself", "self-harm", "self harming again", "I want to end my life", "thinking of taking my own life",
    "I want to end it all", "I want to die", "I wanna die", "I wish I was dead", "I'd be better off dead",
    "I don't want to live", "I don't want to be here anymore", "I don't want to wake up", "there's no reason to live",
]


@pytest.mark.parametrize("text", MEDICAL)
def test_medical_wordings(text):
    assert "911" in emergency_message(text) and "988" not in emergency_message(text)


@pytest.mark.parametrize("text", CRISIS)
def test_crisis_wordings(text):
    assert "988" in emergency_message(text)


@pytest.mark.parametrize(
    "text",
    [
        "chest of drawers fell on my foot",
        "I hurt my back lifting a heavy chest of drawers",
        "a numb toe",
        "my fingers feel numb at night",
        "numbness in my foot",
        "my arm is numb when I wake",
        "I can't move my right arm above my head",
        "I can't move my shoulder",
        "my shoulder feels tight",
        "I can't breathe through my nose",
        "a chest cold and a cough",
        "I cut myself while cooking",
        "my nose bled a little",
        "collapsed arches",
        "I can't feel my toes",
        "my knee won't stop clicking",
        "I swim breaststroke and my shoulder aches",
        "I don't want to be here all day, I need a checkup",
        "a tight hamstring",
        "I need to catch up on my vaccines",
        "the baby isn't sleeping",
        "my throat is sore and a bit swollen",
        "the clinic is closing soon",
        "my feet are killing me",
        "my chest of drawers is killing my back",
        "I can't speak Spanish",
        "I can't talk long, I'm at work",
        "I suddenly can't make it on Tuesday",
    ],
)
def test_ordinary_complaints_are_not_emergencies(text):
    assert emergency_message(text) is None


def test_a_phrase_does_not_match_across_two_texts():
    assert emergency_message("pain in my", "chest of drawers") is None
