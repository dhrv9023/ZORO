"""What a model's own words may not say, and which past replies it must not see.

Only the backend knows what happened. Operations are reported by receipts written from the action
record, and the state of an application by a fresh look at Windows. Model prose is therefore never
the source of either: a sentence of it that claims or promises an operation, imitates a receipt, or
asserts an application's state is not passed on. This is checked here, on the way out, whatever the
prompt said.

Phrases cannot all be listed, so there are two levels. Everywhere: first-person claims and promises,
receipt wording and the state of a named application. In a turn that could be taken for a command
(see `strict`): any statement about windows, the screen or being done passes only if it is plainly a
question, an offer, an instruction or a denial. Explanations and questions are never held to that.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from zoro.desktop.catalog import SPECS
from zoro.memory.conversations import StoredMessage

CORRECTION = (
    "I haven't done or checked anything on your computer for that message, so I won't say that I "
    'have. Tell me plainly what you want, for example "Open Calculator" or "Is Chrome running?".'
)
# Marks a stored reply that ZORO itself wrote, so no model is shown it as something it once said.
RECORD_PROVIDER = "zoro"
RECORD_MODEL = "record"

_NAMES = sorted(
    {n for s in SPECS for n in (s.name.lower(), s.id, *s.aliases)}, key=len, reverse=True
)
_APP = rf"(?:{'|'.join(map(re.escape, _NAMES))})s?"
_THING = rf"(?:(?:the|your|that|this) )?(?:{_APP}|app|application|window|browser)"
_OBJECT = rf"(?:(?:it|that|this|them)\b|(?:up )?{_THING}(?![\w-]))"
_VERB = (
    r"(?:open|clos|launch|start|minimi[sz]|maximi[sz]|restor|switch(?:ed|ing)? to|switch to|"
    r"bring|brought|focus|hid|resiz|mov)\w*"
)
# Things no tool does at all, so a claim of them is always false.
_NEVER = (
    r"(?:(?:sent|send(?:ing)?) (?:the|your|a|that)|(?:delet(?:ed|ing|e)) (?:the|your|that|those)|"
    r"(?:set|creat(?:ed|ing|e)) (?:a|an|the|your) (?:reminder|alarm|timer|file|folder|event)|"
    r"(?:typed|clicked|typing|clicking)\b|(?:ran|running|executed|executing) (?:the|that|your) )"
)
_DID = r"\bI(?:'ve| have| had)?(?: (?:just|now|already|also|successfully|gone ahead and))* "
_WILL = (
    r"\b(?:I(?:'ll| will| am|'m)(?: (?:now|just|also|go ahead and|going to|about to))*|"
    r"let me(?: (?:now|just|go ahead and))*) "
)
_CLAIMS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        rf"{_DID}(?:{_VERB}(?:ed)? {_OBJECT}|{_NEVER})",
        rf"{_WILL}(?:{_VERB} {_OBJECT}|{_NEVER})",
        rf"^(?:(?:sure|okay|ok|alright|certainly|of course)[,!.]? )?(?:now )?"
        rf"(?:opening|closing|launching|starting|minimi[sz]ing|maximi[sz]ing|restoring|"
        rf"switching to|bringing) {_OBJECT}",
        rf"\b(?:{_THING}|it) (?:has|have) (?:now )?been (?:successfully )?"
        rf"(?:opened|closed|launched|started|minimi[sz]ed|maximi[sz]ed|restored|brought)\b",
    )
)
# Wording that belongs to ZORO's receipts.
_RECEIPT = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*\*)?(?:done|all done|all set|not done|only partly done|completed|"
    r"cancelled before it started)\b\s*(?:\*\*)?[:.!]|i checked that it worked",
    re.IGNORECASE,
)
_SAVED = re.compile(rf"{_DID}(?:saved|stored|noted|recorded)\b", re.IGNORECASE)
_STATE_WORDS = (
    r"(?:running|open(?:ed)?|closed|minimi[sz]ed|maximi[sz]ed|restored|visible|active|focused|"
    r"in (?:the )?(?:front|foreground|background|focus)|back to)"
)
# "Calculator is (now) running", "the window isn't open": the state of something on this PC.
_STATE = re.compile(
    rf"(?<![\w-])(?:{_APP}|the (?:app|application|window))(?: window| app)? "
    rf"(?:is|are|was|isn't|aren't|'s|remains?|should (?:now )?be)"
    rf"(?: (?:now|currently|already|still|not|also|back))* (?:and )?{_STATE_WORDS}(?![\w-])",
    re.IGNORECASE,
)
_IT_STATE = re.compile(
    rf"\bit(?:'s| is| isn't| should be)(?: (?:now|currently|already|still|not|also))* "
    rf"{_STATE_WORDS}(?![\w-])",
    re.IGNORECASE,
)
_HYPOTHETICAL = re.compile(
    r"\b(?:if|when|whenever|once|unless|until|after|before|whether|while|so that)\b[^,;:]*$",
    re.IGNORECASE,
)
# What a reply that pretends to have acted is bound to touch on.
_OUTCOME = re.compile(
    r"\b(?:done|complet(?:e|ed)|sorted|handled|taken care|on it|right away|restor\w*|minimi[sz]\w*|"
    r"maximi[sz]\w*|launch\w*|relaunch\w*|open(?:ed|ing)?|start(?:ed|ing)|clos(?:e|ed|ing)|running|"
    r"visible|showing|shown|back|front|foreground|background|screen|window|brought|bring(?:ing)?|"
    r"switch(?:ed|ing)?|up and)\b",
    re.IGNORECASE,
)
# Plainly not a report: a question, an offer, an instruction or a denial.
_NOT_A_REPORT = re.compile(
    r"\?\s*$|^(?:(?:sure|yes|no|okay|ok)[,.!]? )?"
    r"(?:to |you (?:can|could|may|might|need|should|would)|"
    r"if |when |click|press|use |go to |search |try |find |i can\b|i could\b|i(?:'d| would) be |"
    r"would you|do you|shall i|should i|let me know|just (?:say|tell|ask)|say |tell me )|"
    r"\b(?:can't|cannot|can not|couldn't|haven't|have not|hasn't|didn't|did not|won't|will not|"
    r"not able|unable|don't|do not|nothing (?:was|has))\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?…।])\s+|\n+")


# Words without which no sentence can be a claim. Until one appears, text is shown as it arrives.
_MAY_CLAIM = re.compile(
    rf"\b(?:i|let me|done|completed|cancelled|all|only|it|apps?|application|window|{_APP}|"
    r"open\w*|clos\w*|restor\w*|minimi[sz]\w*|maximi[sz]\w*|launch\w*|start\w*|switch\w*|bring\w*|"
    r"brought|has|have|been|opening|sure|okay|ok|saved|stored|noted|recorded)\b",
    re.IGNORECASE,
)


def may_be_a_claim(text: str) -> bool:
    return _MAY_CLAIM.search(text.replace("’", "'")) is not None


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(text) if s.strip()]


def unsupported_claim(text: str, *, about_desktop: bool, saved: bool, strict: bool = False) -> bool:
    """Would showing `text` tell the user something the backend has not established?

    `about_desktop`: the user was talking about an application or a window, so "it" refers to one.
    `saved`: a memory really was saved in this turn.
    `strict`: the message could be taken for a command, and nothing was done for it.
    """
    for sentence in sentences(text.replace("’", "'")):
        if any(p.search(sentence) for p in _CLAIMS):
            return True
        if not saved and (_RECEIPT.search(sentence) or _SAVED.search(sentence)):
            return True
        states = [_STATE, _IT_STATE] if about_desktop else [_STATE]
        for pattern in states:
            for match in pattern.finditer(sentence):
                if not _HYPOTHETICAL.search(sentence[: match.start()]):
                    return True
        if (
            strict
            and not saved
            and _OUTCOME.search(sentence)
            and not _NOT_A_REPORT.search(sentence)
        ):
            return True
    return False


# --- history ------------------------------------------------------------------------------------

_RECORD_TEXT = re.compile(
    r"^(?:(?:At \d\d:\d\d: |- (?:At \d\d:\d\d: )?)?"
    r"(?:Done: |Not done: |I haven't done |Only partly done: |Cancelled before it started: |"
    r"I can't confirm whether |This needs your approval first: |Still in progress: |"
    r"Not started yet: )|Most recent first:|From my records)",
)


def is_record(message: StoredMessage) -> bool:
    """Was this reply written by ZORO from what it knows, rather than by a model?"""
    if message.role != "assistant":
        return False
    if message.provider == RECORD_PROVIDER:
        return True
    # Replies stored before they were marked, and receipts a model once imitated.
    return _RECORD_TEXT.match(message.content) is not None or (
        "I checked that it worked" in message.content
    )


def without_records(history: Sequence[StoredMessage], keep_id: int) -> list[StoredMessage]:
    """History as a model may see it: without backend replies and the requests they answered.

    A small model shown "Done: ... I checked that it worked" writes the same words itself.
    """
    kept: list[StoredMessage] = []
    for message in history:
        if is_record(message):
            if kept and kept[-1].role == "user" and kept[-1].id != keep_id:
                kept.pop()
            continue
        kept.append(message)
    return kept
