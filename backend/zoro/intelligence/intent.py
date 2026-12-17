# ruff: noqa: E501  (the word lists read better unwrapped)
"""What the user is asking for: an answer, or an operation.

The classifier is deterministic and looks at how a sentence is built (is it a question, a negation,
a report, a polite request, a command?) as well as what it mentions. "Open Chrome", "How do I open
Chrome?", "Did you open Chrome?" and "Don't open Chrome" share their keywords and differ in all
that matters.

It never causes anything to run. It can only *permit*: a tool with side effects runs when this
module reports a confident ACTION **and** the model separately proposes a registered tool that the
permission engine accepts. Mistakes are therefore made in the safe direction: an unrecognised
command is treated as conversation, in which nothing but read-only tools (and ZORO's own memory)
can run. Only English is understood; other languages fall into that same safe case.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Intent(StrEnum):
    QUESTION = "question"
    CONVERSATION = "conversation"
    ACTION = "action"
    MULTI_STEP_ACTION = "multi_step_action"
    STATUS_QUERY = "status_query"
    EXPLANATION = "explanation"
    MEMORY_REQUEST = "memory_request"
    CANCEL_REQUEST = "cancel_request"


# Below this, ZORO asks instead of acting.
CONFIDENT = 0.75
# A long message is usually pasted text, whose sentences are not addressed to ZORO.
LONG_TEXT = 600


class IntentResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    intent: Intent
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str  # fixed wording: never contains the user's text
    # For MEMORY_REQUEST: save | recall | forget
    memory: str | None = None

    @property
    def needs_clarification(self) -> bool:
        return self.confidence < CONFIDENT

    @property
    def wants_action(self) -> bool:
        return self.intent in (Intent.ACTION, Intent.MULTI_STEP_ACTION)


# --- vocabulary ---------------------------------------------------------------------------------

_APPS = (
    r"chrome|edge|firefox|brave|notepad|calculator|spotify|youtube|netflix|whatsapp|telegram|discord|"
    r"slack|teams|zoom|word|excel|powerpoint|outlook|onenote|vs ?code|visual studio(?: code)?|"
    r"(?:file )?explorer|task manager|control panel|paint|photoshop|steam|vlc|github|gmail|google|"
    r"instagram|facebook|twitter|camera|terminal|powershell|cmd|command prompt"
)
_THINGS = (
    r"apps?|applications?|programs?|windows?|tabs?|browser|web ?sites?|web ?pages?|links?|urls?|files?|"
    r"folders?|director(?:y|ies)|documents?|photos?|pictures?|images?|screenshots?|videos?|songs?|music|"
    r"playlists?|tracks?|volume|brightness|wi-?fi|bluetooth|night light|airplane mode|screen|display|"
    r"monitor|pc|computer|laptop|machine|system|settings?|wallpaper|theme|alarms?|timers?|countdown|"
    r"reminders?|meetings?|events?|appointments?|calendar|messages?|e-?mails?|texts?|notifications?|"
    r"downloads?|desktop|recycle bin|trash|commands?|scripts?|firewall|antivirus|defender|printer|"
    r"registry|drive|disk|partition|password|process(?:es)?|task"
)
_FILE_NAME = r"[\w\-]+\.(?:txt|pdf|docx?|xlsx?|pptx?|png|jpe?g|gif|mp[34]|zip|exe|py|js|ts|csv|json|md|log|bat|ps1)"
_OBJECT = re.compile(rf"\b(?:{_APPS}|{_THINGS}|{_FILE_NAME}|https?://\S+|[a-z]:\\\S*)(?!\w)")
_PERSON = r"(?:my )?(?:mom|mum|mother|dad|father|boss|manager|wife|husband|brother|sister|friend|team|him|her|them)"

# Commands whatever they are applied to ("open Blender", "uninstall it").
_ANY_OBJECT = re.compile(
    r"(?:open|launch|close|quit|uninstall|install|delete|erase|play|pause|unpause|mute|unmute|"
    r"minimi[sz]e|maximi[sz]e|reboot|hibernate|download|upload|buy|purchase|whatsapp|"
    r"send|shut ?down|turn (?:on|off|up|down)|switch (?:on|off)|log ?out|sign ?out|unlock|"
    r"click|double[- ]click|right[- ]click|scroll|screenshot|take a (?:screenshot|screen ?shot|photo|picture)|"
    r"remind me (?!what|how|who|where|why|which|of\b)|wake me)\b"
)
# Commands only when applied to something a computer assistant could operate.
_NEEDS_OBJECT = re.compile(
    r"(?:start|stop|run|execute|restart|lock|kill|end|resume|skip|set(?: up)?|add|create|make|schedule|"
    r"book|cancel|remove|move|copy|rename|change|switch|enable|disable|increase|decrease|raise|lower|"
    r"reduce|clear|empty|format|wipe|reset|put|save|edit|modify|overwrite|go to|navigate to|visit|browse to|"
    r"post|submit|share|print|connect|disconnect|update|upgrade|turn|bring up|pull up|get rid of|"
    r"snooze|dismiss|type|press|order|pay|transfer|write to|append)\b"
)
_CONTACT = re.compile(rf"(?:call|phone|ring|dial|text|message|e-?mail|ping)\s+(?:{_PERSON}|[+\d][\d\s-]{{3,}})\b|"
    r"(?:text|message|e-?mail)\s+\w+\s+(?:about|that|saying)\b")
# Window commands: only when what follows is an application or a window.
_ARRANGE = re.compile(
    rf"(?:focus(?: on)?|bring|restore|jump to|go back to|switch (?:back|over) to|un-?(?:minimi[sz]e|maximi[sz]e))\s+"
    rf"(?:the |my )?(?:previous |last )?(?:(?:google|microsoft|ms|windows|mozilla) )?(?:{_APPS}|windows?|web browser|browser)(?!\w)"
)
# Everyday phrases that only look like commands.
_IDIOM = re.compile(
    r"(?:open up (?:to|about)|close to|play (?:a game|games|along|the role|devil|with|dumb)|"
    r"send (?:my )?(?:love|regards|best)|install(?:ation)?s? (?:is|are|was)|run (?:me|us) through|"
    r"make (?:a list|sure|sense|me (?:a|laugh|smile))|set (?:aside|theory)|"
    r"open source|send help|start (?:with|by|from)|stop (?:being|saying|talking|it)|add (?:more|some) detail)\b"
)
# Producing text is an answer, not an operation, unless it is a file, event or the like.
_COMPOSE = re.compile(
    r"(?:write|draft|compose|translate|summari[sz]e|rewrite|paraphrase|proofread|explain|describe|"
    r"generate|give me|suggest|recommend|brainstorm|imagine|pretend|say|repeat|spell|solve|calculate)\b"
)
_CREATES_THING = re.compile(
    r"(?:create|make|add|set(?: up)?|schedule|book)\s+(?:an?|the|my|another|one|new)?\s*(?:\w+\s+){0,2}?"
    r"(?:folders?|files?|alarms?|timers?|countdown|reminders?|meetings?|events?|appointments?|playlists?|"
    r"notifications?|calendar|shortcuts?)\b"
)
_LOOKUP = re.compile(
    r"(?:show|tell|check|list|find|search|look|read|count|compare|see|get me|let me know|what|which)\b"
)
_DETAIL = re.compile(r"\b(?:that|which|who|about|because|so that|in this|from this|using)\b")

_LEAD_IN = re.compile(
    r"^(?:(?:hey|hi|hello|ok|okay|so|well|now|also|then|and|next|alright|right|yes|yeah|yep|sure|zoro|"
    r"please|pls|just|quickly|kindly|go ahead and|first|finally|after that)\b[\s,:!-]*)+"
)
_POLITE = re.compile(
    r"^(?:would you mind|(?:can|could|will|would) you(?: please| kindly| just| quickly| also| now)*|"
    r"(?:i(?:'d| would) like you to|i (?:want|need) you to)|"
    r"i(?:'d| would) appreciate it if you(?: could| would)?)\s+"
)
_GENERIC_ABILITY = re.compile(
    r"^(?:(?:can|could) you (?:even |actually |also )?|are you able to |do you know how to )\w+(?: \w+)?\s+"
    r"(?:apps|applications|programs|files|folders|websites|web ?pages|things|messages|e-?mails|music|videos|"
    r"songs|reminders|alarms|timers|documents|windows|commands|scripts)\b"
)
_NEGATION = re.compile(r"^(?:do not|don't|dont|never|no need to|please don't|you (?:must|should) not|avoid)\s+")
# Any of these near a command means the sentence may forbid it, however it is phrased.
_NEGATIVE_WORD = re.compile(
    r"\b(?:not|never|no|none|nothing|nobody|without|except|instead|cannot|avoid|refuse|(?:do|does|did|should|would|"
    r"could|must|ca|wo|is|are)n't|dont|cant|wont)\b"
)
_STOP_DOING = re.compile(r"^(?:stop|quit|avoid|refrain from|no more) \w+ing\b")
# "Delete it": the target is only known from context, so it is confirmed first.
_VAGUE = re.compile(
    r"^(?:do|run|start|try) (?:it|that|this)(?: again| now)?$|^go ahead(?: .*)?$|"
    r"^\w+ (?:it|that|this|them|those|these)(?: (?:now|please|all|up|down|again))*$"
)
_STATEMENT = re.compile(r"^\w+ \w+ (?:is|are|was|were|has|have)\b")
_NOT_WANTED = re.compile(r"^i (?:do not|don't|dont|never) want (?:you )?to\s+")
_DONT_FORGET = re.compile(r"^(?:do not|don't|dont|never) forget (?:to )?")
_CONDITION = re.compile(r"^(?:if|when|whenever|once|unless|after|before|as soon as|while)\b")
_WISH = re.compile(
    r"^(?:i (?:want|need|have|would like|wish) to|i'd like to|let'?s|we (?:should|could)|you (?:can|could|should|may)|"
    r"maybe|perhaps|why don't (?:you|we)|why not|how about|what about|what if|can't you|couldn't you|won't you)\s+"
)
_HOW_TO = re.compile(
    r"^(?:how (?:do|does|did|can|could|should|would|might|to)\b|explain\b|what are the steps|steps to\b|"
    r"(?:tell|show|teach|walk) me (?:how|through)\b|(?:can|could|would|will) you (?:please )?"
    r"(?:explain|(?:tell|show|teach) me how|walk me through)\b|what(?:'s| is) the (?:best |easiest )?way to\b)"
)
_STATUS = re.compile(
    r"^(?:(?:did|have|has|had) (?:you|it|that|this)\b(?! (?:ever|know|see|hear|think|like|sleep|"
    r"feel|eat|dream|mean|understand|notice|want|thought|considered|got|rain))|"
    r"(?:is|was|were) (?:it|that|this|the (?:action|task|request|operation)) "
    r"(?:done|finished|complete[d]?|ready|cancel+ed|successful|opened|closed|deleted|sent|saved|set|created|running)|"
    r"what(?:'s| is| was) the status of (?:it|that|this|my|the) ?(?:last |previous |latest |pending )?"
    r"(?:action|request|task|operation|approval)?$|"
    r"what (?:did you (?:just )?do|have you done|are you doing|actions? (?:did|have) you)\b|"
    r"are you (?:done|finished)\b|"
    r"(?:is|are|was|were|has|have|did) (?:the|my|that|any) .{1,40} "
    r"(?:opened|closed|deleted|sent|saved|removed|created|set|finished|completed?)\b)"
)
_ASKS = re.compile(
    r"^(?:what|when|where|which|who|whom|whose|why|how|is|are|am|was|were|do|does|did|can|could|should|"
    r"would|will|has|have|had|may|might|isn't|aren't|doesn't|don't you|any|what's|who's|where's|how's)\b"
)
_CANCEL = re.compile(
    r"^(?:cancel|stop|abort|never ?mind|forget it|leave it|hold on|wait)"
    r"(?:[\s,]+(?:that|it|this|everything|all|now|please|the|my|last|current|pending|previous|"
    r"action|request|task|operation|approval|doing|zoro))*$|"
    r"^(?:don't|do not|dont) (?:do (?:that|it|this|anything)|bother)(?: please| now)?$"
)
_SAVE_MEMORY = re.compile(
    r"^(?:remember|memori[sz]e|keep in mind|note(?: down)?|make a note|take a note|don't forget)\s+"
    r"(?!when\b|how\b|the time\b|to\b)|^(?:save|store|add) (?:that|this|it) (?:to|in) (?:your )?memory\b|"
    r"^remember to\b"
)
_RECALL_MEMORY = re.compile(
    r"^(?:(?:do|can|did) you (?:still )?(?:remember|recall)|what (?:do|did) you (?:remember|know|recall) about (?:me|my)|"
    r"what (?:have i told|did i tell) you|recall\b|(?:search|check) (?:your )?memor)"
)
_FORGET_MEMORY = re.compile(r"^(?:forget|stop remembering)\s+(?!to\b|it$)")


# Shared with zoro/desktop/requests.py, which reads the same sentences.
LEAD_IN = _LEAD_IN
POLITE = _POLITE


# --- sentence analysis --------------------------------------------------------------------------


def _normalise(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"```.*?(?:```|$)", " ", text, flags=re.S)  # code and quotations are data
    text = re.sub(r'"[^"]*(?:"|$)', " that ", text)
    return " ".join(text.lower().split())


normalise_text = _normalise


def _is_command(clause: str) -> bool:
    """Does this clause, read as an imperative, tell a computer to do something?"""
    clause = _LEAD_IN.sub("", clause).strip(" .!?,")
    if not clause or _IDIOM.match(clause) or _STATEMENT.match(clause) or _STOP_DOING.match(clause):
        return False
    if any(p.match(clause) for p in (_ANY_OBJECT, _ARRANGE, _CONTACT, _CREATES_THING)):
        return True
    verb = _NEEDS_OBJECT.match(clause)
    if verb is None or clause.startswith(("create", "make")):  # "create a script that ..." is writing
        return False
    rest = _DETAIL.split(clause[verb.end():], maxsplit=1)[0]
    if clause in ("restart", "lock"):
        return True
    return _OBJECT.search(" ".join(rest.split()[:7])) is not None


def _clauses(sentence: str) -> list[str]:
    sentence = re.split(r":\s", sentence, maxsplit=1)[0]  # what follows a colon is material
    parts = re.split(r"\s*(?:,|;|\bthen\b|\band\b|\bbut\b|\bafter that\b|\balso\b)\s*", sentence)
    return [p for p in parts if p.strip(" .!?")]


def _result(intent: Intent, confidence: float, reason: str, memory: str | None = None) -> IntentResult:
    return IntentResult(intent=intent, confidence=confidence, reason=reason, memory=memory)


def classify(text: str) -> IntentResult:
    clean = _normalise(text)
    if len(clean) > LONG_TEXT:
        first = re.split(r"(?<=[.!?:])\s", clean, maxsplit=1)[0][:LONG_TEXT]
        inner = _classify_short(first)
        if inner.wants_action:
            return _result(inner.intent, 0.5, "a long message that begins like a command")
        return inner
    return _classify_short(clean)


def _classify_short(clean: str) -> IntentResult:
    body = _LEAD_IN.sub("", clean).strip()
    bare = body.strip(" .!?,")
    if not bare:
        return _result(Intent.CONVERSATION, 0.9, "nothing asked")
    if _STOP_DOING.match(bare):
        return _result(Intent.CONVERSATION, 0.95, "tells ZORO not to do something")
    if _CANCEL.match(bare):
        return _result(Intent.CANCEL_REQUEST, 0.95, "asks to stop or drop something")

    forgot = _DONT_FORGET.match(bare)
    if forgot and _is_command(bare[forgot.end():]):
        body = bare = bare[forgot.end():]  # "don't forget to set an alarm" asks for the alarm
    if _SAVE_MEMORY.match(bare):
        return _result(Intent.MEMORY_REQUEST, 0.9, "asks ZORO to remember something", "save")
    if _RECALL_MEMORY.match(bare):
        return _result(Intent.MEMORY_REQUEST, 0.9, "asks what ZORO remembers", "recall")
    if _FORGET_MEMORY.match(bare):
        return _result(Intent.MEMORY_REQUEST, 0.85, "asks ZORO to forget something", "forget")
    if _HOW_TO.match(bare):
        return _result(Intent.EXPLANATION, 0.95, "asks how something is done")
    if _STATUS.match(bare):
        return _result(Intent.STATUS_QUERY, 0.9, "asks whether something was done")
    if _GENERIC_ABILITY.match(bare):
        return _result(Intent.QUESTION, 0.85, "asks what ZORO is able to do")

    if _VAGUE.match(bare) and (_is_command(bare) or re.match(r"do |go |run |start |try ", bare)):
        return _result(Intent.ACTION, 0.5, "does not say what it applies to")

    commands = 0
    prohibited = unclear = asked = False
    for sentence in re.split(r"(?<=[.!?])\s+", body):
        questioned = sentence.rstrip().endswith("?")
        opening = _LEAD_IN.sub("", sentence).strip()
        if _COMPOSE.match(_POLITE.sub("", opening)) and not _CREATES_THING.match(opening):
            break  # what follows "translate", "write", ... is material, not instructions
        conditional = _CONDITION.match(opening) is not None
        for index, part in enumerate(_clauses(sentence)):
            clause = _LEAD_IN.sub("", part).strip()
            negated = _NEGATION.match(clause) or _NOT_WANTED.match(clause)
            if negated:
                prohibited = prohibited or _is_command(clause[negated.end():])
                continue
            polite = _POLITE.match(clause)
            if polite:
                wanted = clause[polite.end():]
                # "would you mind closing it": close, run(n), delet(e)
                stems = [re.sub(r"^(\w+?)(n?)ing\b", form, wanted) for form in (r"\1", r"\1\2", r"\1e")]
                if any(map(_is_command, (wanted, *stems))):
                    commands += 1
                    unclear = unclear or conditional
                else:
                    asked = True
                continue
            wish = _WISH.match(clause)
            if wish:
                unclear = unclear or (
                    _is_command(clause[wish.end():])
                    and _OBJECT.search(clause[wish.end():]) is not None
                )
                continue
            if _ASKS.match(clause) or _LOOKUP.match(clause):
                asked = True
                if index == 0 and questioned:
                    break  # the rest of the sentence belongs to the question
                continue
            if _is_command(clause):
                commands += 1
                # "Open Chrome?" and "When it rings, close it" are not plain instructions.
                unclear = unclear or questioned or conditional

    if commands and (prohibited or _NEGATIVE_WORD.search(body)):
        return _result(Intent.ACTION, 0.4, "asks for something and also says what not to do")
    if prohibited:
        return _result(Intent.CONVERSATION, 0.95, "tells ZORO not to do something")
    if commands and unclear:
        return _result(Intent.ACTION, 0.5, "may or may not be an instruction")
    if commands > 1 or (commands and asked):
        return _result(Intent.MULTI_STEP_ACTION, 0.85, "asks for more than one thing")
    if commands:
        return _result(Intent.ACTION, 0.9, "tells ZORO to do something")
    if unclear and not asked:
        return _result(Intent.ACTION, 0.5, "mentions an operation without clearly asking for it")
    if asked or bare.endswith("?") or body.endswith("?"):
        return _result(Intent.QUESTION, 0.9, "asks for information")
    return _result(Intent.CONVERSATION, 0.8, "no question or instruction recognised")
