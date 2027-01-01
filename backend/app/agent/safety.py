"""Emergency phrases, matched as whole phrases.

It errs toward caution: "no chest pain" still matches. "chest of drawers" does not.
"""

import re
from typing import Optional

CRISIS_PHRASES = (
    "suicidal", "suicide", "kill myself", "killing myself", "end my life", "ending my life",
    "take my own life", "want to die", "hurt myself", "hurting myself", "harm myself", "self harm",
)

MEDICAL_PHRASES = (
    "chest pain", "chest pains", "pain in my chest", "pain in the chest", "chest hurts", "chest is hurting",
    "chest tightness", "tight chest", "heart attack",
    "cant breathe", "cannot breathe", "can not breathe", "not breathing", "trouble breathing",
    "difficulty breathing", "hard to breathe", "struggling to breathe", "short of breath",
    "shortness of breath",
    "stroke", "face drooping", "face is drooping", "slurred speech", "slurring words",
    "numb on one side", "one side is numb", "weakness on one side",
    "heavy bleeding", "bleeding heavily", "bleeding a lot", "wont stop bleeding", "will not stop bleeding",
    "unconscious", "passed out", "seizure", "overdose", "severe allergic reaction", "anaphylaxis",
)

CRISIS_SAY = (
    "I'm really glad you told me. Please call or text 988 now to reach the Suicide and Crisis Lifeline, "
    "or call 911 if you are in immediate danger."
)
MEDICAL_SAY = "This could be an emergency. Please hang up and call 911 now."


def _normalize(text: str) -> str:
    text = text.casefold().replace("\u2019", "'").replace("'", "")
    return " " + " ".join(re.findall(r"[a-z0-9]+", text)) + " "


def emergency_message(*texts: str) -> Optional[str]:
    """The 988 or 911 wording if any text holds an emergency phrase, else None."""
    joined = _normalize(" . ".join(t for t in texts if t))
    if any(f" {phrase} " in joined for phrase in CRISIS_PHRASES):
        return CRISIS_SAY
    if any(f" {phrase} " in joined for phrase in MEDICAL_PHRASES):
        return MEDICAL_SAY
    return None
