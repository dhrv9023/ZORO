"""What desktop operation, if any, the user's own words ask for.

This is the check on the model: a proposed call is carried out only if it is the operation, on the
application, that is found here independently. It is deliberately narrow. Anything it does not
recognise is not a desktop request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from zoro.desktop.catalog import GROUPS, SPECS, normalise
from zoro.intelligence.intent import LEAD_IN, POLITE, normalise_text

Operation = Literal["open", "focus", "minimize", "maximize", "restore"]
PREVIOUS = "previous window"


REFERENCE = "it"  # "it", "that app", "the window": whatever was meant last
_REFERENCE_WORDS = "it that this app window application thing"
_REFERENCES = frozenset([*_REFERENCE_WORDS.split(), "that one", "this one", "them"])


@dataclass(frozen=True)
class DesktopRequest:
    operation: Operation
    target: str  # the user's words for the application, normalised; or PREVIOUS or REFERENCE


_RAW: tuple[tuple[Operation, str], ...] = (
    (
        "focus",
        r"^(?:bring|pull)\s+(.+?)\s+(?:back\s+)?(?:up\s+)?to (?:the )?(?:front|foreground|top)$",
    ),
    ("focus", r"^(?:bring|pull)\s+(.+?)\s+forward$"),
    ("restore", r"^(?:bring|put)\s+(.+?)\s+back(?:\s+up)?$"),
    ("minimize", r"^put\s+(.+?)\s+(?:in|into|to) the background$"),
    ("minimize", r"^(?:minimi[sz]e|hide)\s+(.+)$"),
    ("maximize", r"^maximi[sz]e\s+(.+)$"),
    ("restore", r"^(?:restore|un-?minimi[sz]e|un-?maximi[sz]e)\s+(.+)$"),
    ("focus", r"^(?:switch(?: back| over)? to|go(?: back)? to|focus(?: on)?|jump to)\s+(.+)$"),
    ("open", r"^(?:bring|pull)\s+(?!up\b)(.+?)\s+up$"),
    ("open", r"^(?:open(?: up)?|launch|start(?: up)?|run|bring up|pull up)\s+(.+)$"),
    ("open", r"^i (?:need|want) (.+?) (?:to be )?open(?:ed)?$"),
    ("focus", r"^show me (.+)$"),
)
_PATTERNS = tuple((operation, re.compile(pattern)) for operation, pattern in _RAW)
_TRAILING = re.compile(
    r"(?:\s+(?:please|pls|now|for me|again|right now|quickly|thanks|thank you|on (?:my|this) "
    r"(?:pc|computer|laptop)))+$"
)
_PREVIOUS = re.compile(
    r"^(?:the |my )?(?:previous|last|prior|same)(?: (?:window|app|application|one))?$"
)
_SWITCH_BACK = re.compile(r"^(?:switch|go|jump) back$")
_WORDS = re.compile(
    r"\b(?:apps?|applications?|programs?|windows?|running|installed|"
    r"opened|open|launch|minimi[sz]ed?|maximi[sz]ed?)\b"
)
_STATE = re.compile(
    r"^(?:(?:hey|ok|okay|so|and|zoro)[\s,]+)*(?:is|are|which|what|check|tell me|"
    r"do i have|can you (?:check|see|tell))\b"
    r".*\b(?:running|open|opened|minimi[sz]ed|maximi[sz]ed|active)\b"
)
_WHICH = re.compile(r"\b(?:which|what|any)\b.{0,20}\b(?:apps?|applications?|programs?|windows?)\b")


def asks_about_state(text: str) -> bool:
    """Does this ask whether a named application is running, or what is? Then only a look will do:
    an answer from memory or from earlier in the conversation may be out of date."""
    return _STATE.search(normalise_text(text)) is not None and (
        bool(mentioned(text)) or _WHICH.search(normalise_text(text)) is not None
    )


def _clause(text: str) -> str:
    """The sentence without greetings, politeness and trailing pleasantries."""
    clause = LEAD_IN.sub("", normalise_text(text)).strip(" .!?,")
    clause = LEAD_IN.sub("", POLITE.sub("", clause)).strip(" .!?,")
    return _TRAILING.sub("", clause).strip(" .!?,")


def _target(words: str) -> str:
    if _PREVIOUS.match(words):
        return PREVIOUS
    name = normalise(words)
    return REFERENCE if name in _REFERENCES else name


def parse(text: str) -> DesktopRequest | None:
    """The single desktop operation `text` asks for, or None."""
    clause = _clause(text)
    if _SWITCH_BACK.match(clause):
        return DesktopRequest("focus", PREVIOUS)
    for operation, pattern in _PATTERNS:
        match = pattern.match(clause)
        if match is None:
            continue
        target = _target(match.group(1))
        # "run it" and "start it" are too often about something other than an application.
        if target == REFERENCE and clause.startswith(("run ", "start ")):
            return None
        return DesktopRequest(operation, target)
    return None


def known_name(name: str) -> bool:
    """Is this how one of ZORO's applications, or a group of them, is called?"""
    names = {normalise(n) for s in SPECS for n in (s.name, s.id, *s.aliases)} | set(GROUPS)
    return name in names or singular(name) in names


def singular(name: str) -> str:
    """Speech recognition often adds an "s": "restore calculators". Never for "words"."""
    return name[:-1] if name.endswith("s") and len(name) > 4 and name != "words" else name


@dataclass(frozen=True)
class StateQuestion:
    """A question only a look at Windows can answer."""

    targets: tuple[str, ...]  # names, or REFERENCE; empty for "what is running?"
    about_running: bool  # asked with "running", which only ever means a program


_ADVERB = r"(?:still |currently |already |now |actually )?"
_IS = (
    rf"{_ADVERB}(running|open|opened|closed|minimi[sz]ed|maximi[sz]ed|active|focused|visible|"
    r"up|there|in (?:the )?(?:front|foreground|focus|background))"
)
_ONE = tuple(
    re.compile(p)
    for p in (
        rf"^(?:is|are)\s+(.+?)\s+{_IS}$",
        rf"^(?:check|tell me|see|let me know)\s+(?:if|whether)\s+(.+?)\s+(?:is|are)\s+{_IS}$",
        r"^do i (?:still )?have\s+(.+?)\s+(open|running)$",
    )
)
_ALL = re.compile(
    r"^(?:(?:which|what)\s+(?:apps?|applications?|programs?|windows?)\s+(?:are|is|do i have)\s*"
    r"(?:currently |still )?(?:running|open|opened)|what(?:'s| is) (?:currently |still )?"
    r"(?:running|open)|is anything (?:running|open))(?: (?:right )?now)?$"
)


def state_question(text: str) -> StateQuestion | None:
    clause = _clause(text)
    if _ALL.match(clause):
        return StateQuestion((), True)
    for pattern in _ONE:
        match = pattern.match(clause)
        if match is None:
            continue
        words = re.split(r"\s+(?:or|and)\s+", match.group(1))
        return StateQuestion(tuple(map(_target, words)), match.group(2) == "running")
    return None


def mentioned(text: str) -> set[str]:
    """The ids of every application ZORO knows that `text` names."""
    clean = f" {normalise_text(text)} "
    found: set[str] = set()
    for spec in SPECS:
        for name in (normalise(spec.name), *map(normalise, spec.aliases)):
            plural = "" if name == "word" else "s?"  # "calculators", as speech may be heard
            if re.search(rf"(?<![\w-]){re.escape(name)}{plural}(?![\w-])", clean):
                found.add(spec.id)
    return found


def about_applications(text: str) -> bool:
    """Could answering this need to know what is installed or running?"""
    clean = normalise_text(text)
    return bool(_WORDS.search(clean)) or bool(mentioned(text)) or any(g in clean for g in GROUPS)
