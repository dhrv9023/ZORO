"""What may leave this PC, and when a request is worth sending.

Everything here is a fixed rule: no model decides. A cloud request carries the message just typed,
after `keep_local` finds nothing private in it. A follow-up also carries the last exchange or two:
the user's own questions, and earlier answers only if a cloud model wrote them, so that nothing a
local model learned from memories or from this PC goes out. Every piece is checked. Saved memories,
tool results, receipts and the state of this PC are never added. When in doubt, it stays local.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date

from zoro.execution.desktop_tools import DESKTOP_OPERATIONS
from zoro.intelligence.intent import Intent, IntentResult
from zoro.intelligence.truth import is_record
from zoro.intelligence.types import ChatMessage, ChatRequest
from zoro.memory.conversations import StoredMessage
from zoro.security.credential_guard import mentions_credential, request_is_sensitive
from zoro.security.redaction import MASK

MAX_CLOUD_CHARS = 6_000
MAX_CLOUD_OUTPUT = 2_048
MAX_EARLIER_EXCHANGES = 2
MAX_EARLIER_REPLY = 3_000
NOT_SHARED = "(The earlier answer is not available to you.)"

CLOUD_PROMPT = """You answer one message for ZORO, an assistant app. You see only that message: \
no earlier conversation, no files and nothing about the user's computer. If something needed \
is missing, say what. You cannot operate the computer or check anything on it, so never say \
that something was opened, changed, checked or saved. If tools are listed, calling one only \
proposes it; the app decides whether it runs. Reply in the language of the message, clearly \
and without padding."""

REASONING_PROMPT = CLOUD_PROMPT + """

Answer in the JSON form asked for. `answer` is what the user reads: keep it under 350 words. Put \
a procedure the user should carry out in `steps`, not in `answer`, and set `intent` to "plan"; \
for anything else leave `steps` empty. If the message is too unclear to answer, set \
`needs_clarification` and ask one question. List anything you would need in `missing_information`. \
Only if the user asked for an application to be opened, switched to, minimized, maximized or \
restored, put it in `proposed_calls`; nothing there runs."""

_PRIVATE = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.-]+"  # e-mail address
    r"|(?<![\w.])\+?\d(?:[ ()-]?\d){8,}(?![\w.])"  # phone, account or ID number
    r"|\b[A-Za-z]:[\\/]|\\\\\w|(?<!\w)~?/(?:home|Users|etc)/"  # a path on this PC
    r"|%[A-Z_]{4,}%|\$env:"
    r"|(?m:^\s*(?:export |set |\$)?[A-Z][A-Z0-9_]{2,}\s*=\s*\S)"  # environment variables
    r"|(?i:\b(?:set-)?cookie\s*:|\bauthorization\s*:)"
    r"|\b[A-Z]{5}\d{4}[A-Z]\b"  # Indian PAN
    r"|(?i:\bmy (?:\w+(?:'s)? ){0,2}(?:address|salary|income|debts?|loans?|bank|tax(?:es)?|"
    r"account number|credit score|diagnos[ei]s|medical|health|medication|symptoms|illness|"
    r"therapist|doctor|passport|aadhaar|pan card|licen[cs]e|phone|mobile|date of birth|"
    r"birthday|divorce|"
    r"religion|sexuality)\b)"
)
_EARLIER = re.compile(
    r"\b(?:above|previous(?:ly)?|earlier|you (?:said|wrote|gave|told|mentioned|suggested)|"
    r"your (?:last |previous )?(?:answer|reply|plan|list|code|suggestion|explanation)|"
    r"last (?:answer|reply|message)|continue|go on|we (?:discussed|talked|were))\b",
    re.IGNORECASE,
)
_POINTS_BACK = re.compile(
    r"\b(?:it|that|this|these|those|them|they|one|same|again|more)\b", re.IGNORECASE
)
_FOLLOWS = re.compile(
    r"\b(?:instead|cheaper|shorter|longer|simpler|(?:first|second|third|last|other) "
    r"(?:one|option|approach|choice|step)|option \d)\b",
    re.IGNORECASE,
)
# A follow-up that cannot be understood without the answer it follows.
_ABOUT_ANSWER = re.compile(
    r"\b(?:you|your|(?:first|second|third|last) (?:one|option|approach|choice|step|point)|"
    r"option \d|that (?:plan|list|answer|approach|recommendation|code|table))\b",
    re.IGNORECASE,
)
# A request for more work on the topic, as opposed to a remark such as "thanks, that's great".
_ASKS_MORE = re.compile(
    r"^(?:(?:and|so|ok|okay|but|then|now)[, ]+)*(?:compare|explain|make|expand|elaborate|"
    r"summari[sz]e|rewrite|give|show|tell me|what|why|how|which|can you|could you|would|should)\b",
    re.IGNORECASE,
)

# Signs of work a small local model does badly. One is not enough unless the request is long.
_HARD = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:plan|roadmap|strategy|schedule|itinerary|curriculum)\b",
        r"\bstep[- ]by[- ]step\b|\bmulti[- ]?step\b|\bworkflow\b|\bphases?\b|\bmilestones?\b"
        r"|\bweek[- ]by[- ]week\b",
        r"\brecommend\b|\bwhich (?:approach|option) (?:suits|is better|should)\b",
        r"\bcompare\b|\btrade-?offs?\b|\bpros and cons\b|\bversus\b|\badvantages and\b",
        r"\banaly[sz]e\b|\banalysis\b|\bevaluate\b|\bcritique\b|\bcritically\b|\binterpret\b",
        r"\bin (?:depth|detail)\b|\bdetailed\b|\bcomprehensive\b|\bthorough(?:ly)?\b",
        r"\bdesign (?:a|an|the)\b|\barchitecture\b|\balgorithm\b|\bdebug\b|\brefactor\b",
        r"\bprove\b|\bderive\b|\bproof\b|\boptimi[sz]e\b|\breason(?:ing)? (?:through|about)\b",
        r"\bconstraints?\b|\bassumptions?\b|\brisks?\b|\brequirements?\b|\bambigu\w+\b",
    )
]


def _private(text: str) -> str | None:
    """What in this text must not leave the PC, or None."""
    try:
        if MASK in text or request_is_sensitive(text) or mentions_credential(text):
            return "it may involve a password, key or other credential"
        if _PRIVATE.search(text):
            return "it may contain private details"
    except Exception:  # a check that cannot be made is not a pass
        return "its contents could not be checked"
    return None


def keep_local(text: str) -> str | None:
    """Why this message must stay on this PC, or None if it may be sent."""
    why = _private(text)
    if why is None and len(text) > MAX_CLOUD_CHARS:
        why = "it is too long to send"
    return why


def refers_back(text: str) -> bool:
    short = len(text.split()) <= 12
    return bool(_EARLIER.search(text) or (short and (_POINTS_BACK.search(text) or
                _FOLLOWS.search(text))))  # fmt: skip


class NoSafeContext(Exception):
    """A follow-up whose meaning cannot be sent. The text says why."""


def earlier_context(
    history: Sequence[StoredMessage], current_id: int, text: str
) -> list[ChatMessage]:
    """The least of the conversation that a follow-up needs, or NoSafeContext.

    Empty when the message stands by itself. At most two exchanges, never the whole history.
    """
    before = [m for m in history if m.id < current_id and m.role in ("user", "assistant")]
    if not before or not refers_back(text):
        return []
    found: list[ChatMessage] = []
    wanted = text
    for _ in range(MAX_EARLIER_EXCHANGES):
        reply = before.pop() if before and before[-1].role == "assistant" else None
        question = before.pop() if before and before[-1].role == "user" else None
        why = _unsendable(question, reply, wanted)
        if why is not None:
            if found:
                break  # the nearer exchange is enough
            raise NoSafeContext(why)
        assert question is not None
        shared = NOT_SHARED
        if reply is not None and _sendable_reply(reply):
            shared = reply.content[:MAX_EARLIER_REPLY]
        found = [ChatMessage.user(question.content), ChatMessage.assistant(shared), *found]
        if not refers_back(question.content):
            break
        wanted = question.content
    return found


def _sendable_reply(reply: StoredMessage) -> bool:
    """Only what a cloud model wrote: it was made from nothing but what had already been sent."""
    return (
        reply.location == "cloud" and reply.status == "complete" and _private(reply.content) is None
    )


def _unsendable(
    question: StoredMessage | None, reply: StoredMessage | None, follow_up: str
) -> str | None:
    if question is None:
        return "it refers to something ZORO cannot send"
    if reply is not None and is_record(reply):
        return "it follows something ZORO did or checked on this PC, which is not sent"
    if keep_local(question.content) is not None:
        return "it follows a message that may hold private details"
    if _ABOUT_ANSWER.search(follow_up) and (reply is None or not _sendable_reply(reply)):
        return "it refers to an earlier answer written on this PC, which is not sent"
    return None


def continues_cloud_topic(
    history: Sequence[StoredMessage], current_id: int, text: str, intent: IntentResult
) -> bool:
    """A request for more on what a cloud model has just answered."""
    last = next((m for m in reversed(history) if m.id < current_id and m.role == "assistant"), None)
    return (
        last is not None
        and last.location == "cloud"
        and intent.intent in (Intent.QUESTION, Intent.EXPLANATION, Intent.CONVERSATION)
        and not intent.memory
        and refers_back(text)
        and _ASKS_MORE.match(text.strip()) is not None
    )


def needs_reasoning(text: str, intent: IntentResult) -> bool:
    """Hybrid mode: is this worth a cloud request? Operations and everyday talk never are."""
    if intent.memory or intent.intent not in (
        Intent.QUESTION, Intent.EXPLANATION, Intent.CONVERSATION,
    ):  # fmt: skip
        return False
    signs = sum(1 for p in _HARD if p.search(text))
    words = len(text.split())
    return (signs >= 2 and words >= 8) or (signs == 1 and words >= 25)


def minimal(request: ChatRequest) -> ChatRequest:
    """The only form in which a request goes to a cloud provider, built from an allowlist.

    Raises ValueError rather than send something that should have stayed here.
    """
    messages = request.messages
    roles = ["user", "assistant"] * MAX_EARLIER_EXCHANGES + ["user"]
    if not messages or len(messages) > len(roles) or len(messages) % 2 == 0:
        raise ValueError("it would include too much of the conversation")
    if [m.role for m in messages] != roles[: len(messages)]:
        raise ValueError("it is not a plain exchange")
    *earlier, current = messages
    why = keep_local(current.text())
    for message in earlier:
        why = why or _private(message.text())
    if why is not None:
        raise ValueError(why)
    clean = [
        ChatMessage.user(m.text()) if m.role == "user" else ChatMessage.assistant(m.text())
        for m in messages
    ]
    return ChatRequest(
        model=request.model,
        system=REASONING_PROMPT if request.output_schema else CLOUD_PROMPT,
        context=f"Today is {date.today():%d %B %Y}.",
        messages=clean,
        tools=[t for t in request.tools if t.name in DESKTOP_OPERATIONS],
        max_output_tokens=min(request.max_output_tokens, MAX_CLOUD_OUTPUT),
        effort=request.effort,
        output_schema=request.output_schema,
    )
