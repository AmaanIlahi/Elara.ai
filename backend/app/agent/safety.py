"""Emergency wording, matched on whole words.

It errs toward caution: "no chest pain" still matches. Ordinary complaints must
not: "chest of drawers", "numb toe", "can't move my arm above my head".

Patterns run on lower-case text with apostrophes removed, so "can't" is "cant".
"""

import re
from typing import Optional

_MY = r"(?:my|his|her|their|the)"
_CANT = r"(?:cant|cannot|can not|couldnt|could not|unable to|not able to)"
_VERY = r"(?:(?:really|very|so|suddenly|kind of|kinda|a bit|a little|getting|feeling) )*"

CRISIS_PATTERNS = (
    r"suicidal",
    r"suicide",
    r"(?:kill|killing|hurt|hurting|harm|harming|hang|hanging|shoot|shooting) myself",
    r"cutting myself",
    r"self harm(?:ing)?",
    r"(?:end|ending|take|taking) my (?:own )?life",
    r"(?:want|wanted|going) to end it",
    r"ending it all",
    r"end it all",
    r"(?:want|wanted|wish) to die",
    r"wanna die",
    r"wish i (?:was|were) dead",
    r"better off dead",
    r"(?:dont|do not) (?:want|wanna) (?:to )?(?:live|be alive|wake up)",
    r"(?:dont|do not) (?:want|wanna) (?:to )?be here (?:anymore|any more)",
    r"no reason to (?:live|go on)",
)

MEDICAL_PATTERNS = (
    # heart
    r"heart attack",
    r"cardiac arrest",
    rf"{_MY} heart (?:has )?stopped",
    r"chest (?:pain|pains|pressure|tightness|heaviness|discomfort|hurts|hurting)",
    rf"chest (?:is |feels |felt |has been |has felt )?{_VERY}(?:tight|heavy|crushing|crushed|squeezed|painful)",
    rf"(?:pain|pains|pressure|tightness|heaviness|squeezing|crushing) (?:in|on|across) {_MY} chest",
    # "a heavy chest of drawers" is furniture.
    r"(?:tight|heavy|crushing|painful) (?:feeling in (?:my )?)?chest(?! of\b)",
    rf"chests? (?:is |has been |been )?{_VERY}(?:killing me|hurts|hurting|aching|aches|in agony)",
    r"chest ache",
    r"elephant (?:is )?(?:sitting )?on my chest",
    r"(?:pain|pains) (?:(?:going|shooting|radiating|spreading) )?down my left arm",
    # breathing
    # A blocked nose is not an emergency.
    rf"{_CANT} (?:breathe|breath)(?! (?:through|out of) {_MY} nose)",
    rf"{_CANT} catch {_MY} breath",
    rf"{_CANT} get (?:any |enough )?air",
    r"(?:trouble|difficulty|hard time|struggling|struggle) (?:with )?(?:breathing|to breathe|catching (?:my |his |her |their )?breath)",
    r"(?:hard|difficult) to breathe",
    r"(?:not|isnt|aint|arent|wasnt|stopped|stops|barely) (?:been )?breathing",
    r"(?:isnt|is not|doesnt|does not) (?:seem|seems|appear) to be breathing",
    r"(?:can |could )?(?:barely|hardly) breathe",
    r"short of breath",
    r"shortness of breath",
    r"gasping",
    r"choking",
    # "throat's" arrives as "throats". A merely swollen or sore throat is not matched.
    rf"(?:throat|tongue)s? (?:is |feels |has |started |starting to )?(?:like (?:it is |its )?)?{_VERY}(?:closing|closed up|swelling|swelled up|swollen shut)",
    r"(?:closing|swelling) (?:of (?:my|his|her|their|the) )?(?:throat|tongue)",
    rf"{_MY} lips (?:are |have )?(?:turning |turned |gone )?blue",
    r"turning blue",
    # stroke
    r"stroke",
    r"(?:face|mouth) (?:is |has been |started )?(?:drooping|droopy|drooped)",
    r"drooping (?:face|mouth)",
    r"slurred speech",
    r"slurring (?:my |his |her |their )?(?:words|speech)",
    # "I can't speak Spanish" is not a stroke, so a sudden onset is required.
    rf"(?:suddenly|all of a sudden) (?:(?:he|she|they|i|my [a-z]+) )?{_CANT} (?:speak|talk|see)",
    rf"{_CANT} (?:speak|talk|see) (?:suddenly|all of a sudden)",
    r"(?:suddenly|all of a sudden) (?:(?:he|she|they|i) )?(?:stopped (?:speaking|talking)|lost (?:my |his |her |their )?(?:speech|vision|sight))",
    r"lost (?:my |his |her |their )?(?:speech|vision|sight) (?:suddenly|all of a sudden)",
    r"sudden (?:numbness|weakness|vision loss|loss of vision|confusion)",
    r"worst headache (?:of my life|ive ever had|i have ever had)",
    r"numb (?:on|down) one side",
    r"weak(?:ness)? (?:on|down) one side",
    r"one side (?:of (?:my|his|her|their) (?:body|face) )?(?:is |has |feels |went |has gone )?(?:numb|weak|drooping)",
    r"(?:left|right) side of (?:my|his|her|their) (?:body|face) (?:is |has |feels |went |has gone )?(?:numb|weak)",
    # Losing the use of a face, a side, or two limbs. One stiff arm is not enough.
    rf"{_CANT} (?:feel|move) {_MY} (?:(?:left|right) )?(?:face|side|(?:arm|leg) and (?:face|arm|leg|side))",
    rf"{_CANT} feel {_MY} (?:left|right) (?:arm|leg)",
    rf"(?:face|(?:arm|leg) and face|face and (?:arm|leg)) (?:is |are |has |have |feels |feel |went |gone )*{_VERY}numb",
    r"numb(?:ness)? (?:in (?:my|his|her|their) )?face",
    # bleeding
    r"(?:heavy|severe|uncontrolled|uncontrollable) bleeding",
    r"bleeding (?:heavily|badly|severely|profusely|a lot|everywhere|out)",
    r"(?:wont|will not|doesnt|does not|not) (?:stop|stopping) (?:the )?bleeding",
    rf"{_CANT} stop (?:the |{_MY} )?bleeding",
    r"bleeding (?:that )?(?:wont|will not|doesnt|does not) stop",
    r"(?:losing|lost) (?:a lot of |so much )blood",
    r"blood (?:is )?(?:gushing|pouring|spurting|everywhere)",
    r"(?:gushing|pouring|spurting) (?:with )?blood",
    r"(?:coughing|coughed|vomiting|vomited|throwing|threw)(?: up)? blood",
    # other
    r"unconscious",
    r"unresponsive",
    r"passed out",
    r"(?:wont|will not|not) wak(?:e|ing) up",
    r"(?:he|she|they|someone|i) (?:just )?collapsed",
    r"seizure",
    r"seizing",
    r"overdose(?:d)?",
    r"(?:took|taken|swallowed) (?:too many|a lot of|a bottle of|all (?:my|the)) (?:pills|tablets|medication)",
    r"severe allergic reaction",
    r"anaphyla(?:xis|ctic)",
)


def _compile(patterns) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b")


_CRISIS = _compile(CRISIS_PATTERNS)
_MEDICAL = _compile(MEDICAL_PATTERNS)

CRISIS_SAY = (
    "I'm really glad you told me. Please call or text 988 now to reach the Suicide and Crisis Lifeline, "
    "or call 911 if you are in immediate danger."
)
MEDICAL_SAY = "This could be an emergency. Please hang up and call 911 now."


def _normalize(text: str) -> str:
    text = text.casefold().replace("\u2019", "").replace("'", "")
    return " ".join(re.findall(r"[a-z0-9]+|\.", text))


def emergency_message(*texts: str) -> Optional[str]:
    """The 988 or 911 wording if any text holds emergency wording, else None."""
    # The full stop keeps a phrase from matching across two separate texts.
    joined = _normalize(" . ".join(t for t in texts if t))
    if _CRISIS.search(joined):
        return CRISIS_SAY
    if _MEDICAL.search(joined):
        return MEDICAL_SAY
    return None
