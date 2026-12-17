"""Keeps credentials out of anything ZORO stores. Enforced where data is written, never by a model.

Two questions, with different tolerance for mistakes:

- `memory_refusal`: may this become a long-term memory? Strict: when in doubt, no. It looks at the
  proposed content and at what the user actually said, because a model can pass on a bare password
  that does not look like anything once its sentence is gone.
- `holds_credential`: did the user disclose a credential? Decides what is refused and what is kept
  in chat history.
- `reply_holds_credential`: for text ZORO wrote. Only a real secret counts, never code or talk
  about one.

Detection is heuristic. A credential with no telltale format, label or request around it can still
get through (see the Phase 4.1S report).

`python -m zoro.security.credential_guard <database>` lists, without showing any content, the rows
of an existing database that these rules would not store today. It opens the file read-only.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import sys
from pathlib import Path

from zoro.security.secret_filter import secret_reason

log = logging.getLogger(__name__)

# Fixed wording: it never contains any part of what was refused.
REFUSAL = (
    "I can't save passwords or authentication secrets in memory. Please use a password manager. "
    "Nothing was saved."
)
WITHHELD = "[Not stored: this message contained a password or other credential.]"

_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|PuTTY-User-Key-File|(?i:\bprivate-lines:)"
)
_KEY_FORMATS = re.compile(
    r"\b(?:sk-ant-[\w-]{8,}|sk-[\w-]{20,}|[srp]k_(?:live|test)_[A-Za-z0-9]{10,}|"
    r"gsk_[A-Za-z0-9]{16,}"
    r"|AIza[\w-]{30,}|AQ\.[\w-]{20,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_\w{20,}|glpat-[\w-]{16,}|"
    r"npm_[A-Za-z0-9]{20,}"
    r"|hf_[A-Za-z0-9]{20,}|xox[abeprs]-[\w-]{10,}|(?:AKIA|ASIA)[0-9A-Z]{16}|ya29\.[\w-]{20,})"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"
)
_AUTH_HEADER = re.compile(r"(?i)\b(?:bearer|basic)\s+([A-Za-z0-9._~+/=-]{8,})")
_URL_PASSWORD = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/:@]*:[^\s/@]+@[^\s]+")
_LABEL = (
    r"(?:password|passwd|pswd|pwd|pw|p/w|pass ?word|passcode|passphrase|pin(?: number)?|otp|cvv|"
    r"api[ _-]?key|secret(?:[ _-]?(?:access[ _-]?)?key)?"
    r"|client[ _-]?secret|access[ _-]?key|(?:access|auth|refresh|session|api)[ _-]?token|"
    r"token|session(?:[ _-]?id)?"
    r"|(?:session[ _-]?)?cookie|(?:recovery|backup) codes?|(?<=my )pass|login secret|"
    r"(?:wifi|wi-fi|network) key"
    r"|code(?= (?:to|for|of) (?:my|the) (?:account|router|phone|safe|door|vault|locker|wifi)))"
)
# Quotes, markup and brackets that may surround a label or a value.
_WRAP = r"[\"'`*_>\]\)]{0,4}"
_ASSIGNED = re.compile(
    rf"(?i)(?<![a-z])({_LABEL})s?(?![a-z]){_WRAP}"
    r"(?:\s+(?:for|to|of|on)(?:\s+(?!is\b)\S+){1,3}?)?"
    r"(?:\s*(?::|=>|=|->|→|\|)\s*|['’]s\s+"
    r"|\s+(?:was |has been )?(?:changed|reset|updated|set) to\s+"
    r"|\s+(?:is|are|was|hai|will be|would be|happens to be|i (?:use|chose|picked) is)"
    r"(?:\s+(?:now|actually|currently|definitely))?\s*:?\s+)"
    r"[\"'`*_<\[\(]{0,4}([^\s\"'`;,<>*]+)"
)
# A dash reads as a separator only after "my", "our" or "the": otherwise it is punctuation.
_DASHED = re.compile(
    rf"(?i)\b(?:my|our|the)\s+(?:\w+\s+){{0,2}}?({_LABEL}){_WRAP}\s+[-–—]{{1,2}}\s+"
    r"[\"'`*]{0,4}([^\s\"'`;,<>*]+)"
)
_CHANGED_TO = re.compile(
    r"(?i)\b(?:changed|reset|set|updated)\s+(?:my|the)\s+(?:\w+\s+)?(?:password|pw|passcode|"
    r"passphrase|pin)\s+to\s+([^\s\"'`;,]+)"
)
# The message is nothing but the label and the value: "my gmail password hunter2", "Pass: hunter2".
_BARE = re.compile(
    r"(?i)^\s*(?:my\s+(?:[\w-]+\s+)?(?:password|pw|passcode|passphrase)\s+|pass\s*:\s*|"
    r"new (?:password|pw)\s+)([^\s\"'`]{6,})\s*[.!]?\s*$"
)
_PIN_DIGITS = re.compile(r"(?i)(?<![a-z])(?:otp|cvv|pin number|pin)\s+\d{3,8}\b")
# "the token expiry", "the password field": the noun names a feature, not somebody's secret.
_FEATURE = re.compile(
    r"(?i)(?<![a-z])(?:password|passcode|token|secret|key|pin|login|cookie)s?\s+(?:expiry|reset|"
    r"hashed|hashing|section|out|field|file|manager|policy|polic|screen|page|form|email|template|"
    r"endpoint|name|length|rules?|requirements?|rotation|limit|validator|strength|storage)\b"
)
# Terms with digits in them that are not anybody's password.
_TECH_WORDS = re.compile(
    r"(?i)^(?:sha-?\d+|md5|base\d+|utf-?\d+|oauth2?|python\d*|ipv[46]|wpa\d|aes-?\d+|rsa-?\d+|"
    r"ed25519|s3|ec2|win(?:dows)?\d+|iphone\d+|http2|x509|2fa|h264|mp[34]|\d+(?:st|nd|rd|th|am|pm|"
    r"gb|mb|kb|px|ms|fa)?|v\d+(?:\.\d+)*)$"
)
# "the password is found under Settings" is prose; "the password is hunter2." states a value.
_MINE = re.compile(r"(?i)\b(?:my|our)\s+(?:[\w-]+\s+){0,2}$")
_COPULA = re.compile(r"(?i)\s(?:is|are|was)\s")
_CLAUSE_ENDS = re.compile(r"(?i)[\"'`)\]}]*(?:$|[.!?;,\n]|\s+(?:and|for|so|but|please)\b)")
_TAGGED = re.compile(rf"(?i)<({_LABEL})>\s*([^<\s]+)\s*</")
_REVERSED = re.compile(
    rf"(?i)(?<!\S)(\S+)\s+is\s+(?:my|the|our)\s+(?:\S+\s+){{0,2}}?({_LABEL})(?![a-z])"
)
# The value said inside a sentence, with the label after it or not at all.
_USED_AS = re.compile(
    r"(?i)\b(?:use|using|set|chose|choose|picked|type)\s+(\S+)\s+(?:as|for)\s+(?:my|the|a)\s+"
    r"(?:\w+\s+)?(?:password|pw|passcode|passphrase|pin)\b"
)
_USED_TO = re.compile(r"(?i)\bi\s+(?:use|type|enter)\s+(\S+)\s+to\s+(?:log ?in|sign ?in|unlock)\b")
_PAIR = re.compile(
    r"(?i)\b(?:my|our)\s+(?:\w+\s+)?(?:credentials|log[- ]?in(?: details| info)?)\s+"
    r"(?:is|are)\s*:?\s*([^\s,;/]+)\s*(?:and|/|,|;)\s*([^\s,;]+)"
)
_COMBINATION = re.compile(
    r"(?i)\bcombination\b[^.\n]{0,30}?\b(?:safe|lock|locker|vault)\b[^.\n]{0,15}?\bis\s+"
    r"\d[\d -]{2,}\d"
)
_HINDI = re.compile(
    r"(?i)(?:password|passwd|pwd|passcode|pin|otp|पासवर्ड|पिन)\s+(\S+)\s+(?:hai|h|है)(?!\w)"
)
_SIGN_IN_TOOLS_WORDS = (
    "google github facebook microsoft apple fingerprint face biometrics oauth sso keys key "
    "manager bitwarden yubikey authenticator email phone password passwords passkey card"
)
_SIGN_IN_TOOLS = frozenset(_SIGN_IN_TOOLS_WORDS.split())
# Stand-ins written in code and documentation, not anyone's secret.
_STAND_IN = re.compile(
    r"(?i)^(?:[$%{]|your[_-]|my[_-]|<)|[(\[]|^(?:os|process|env|self|config|settings|response|"
    r"request|data|args)\."
    r"|^(?:none|null|undefined|true|false|str|string|\*+|x{3,}|\.{3}|password|passwd|pw|token|"
    r"secret|api_key|example)[\"'`:,.)]*$"
)
_SIGN_IN = re.compile(r"(?i)\b(?:log|sign)(?:s|ged|ging)?[ -]?in\b")
# Words that follow "password is ..." in ordinary speech.
_ORDINARY_WORDS = """
    a an the not no too very so my your our their his her its this that these those it is
    in on for to of from with at by as and or but if when how what why where who which
    stored saved safe secure strong weak long short same different unique unknown wrong
    incorrect correct right required needed important missing expired empty valid invalid
    protected encrypted hashed private public reset changed compromised leaked shared used
    usually often always never still case case-sensitive something nothing easy hard
    difficult better best good bad just only also now then here there asked sent kept
    called like one two more less than which there strength policy will be happens field
    manager hashed salted over click enter choose your yours kya kahan kaise found rejected
    accepted available located shown sensitive rotated refreshed automatically slow annoying
    broken working probably return def raise import
"""
_NOT_A_VALUE = frozenset(_ORDINARY_WORDS.split())
_NUMERIC = frozenset(
    {"pin", "otp", "cvv", "recovery code", "recovery codes", "backup code", "backup codes"}
)
_STRICT_ONLY = frozenset({"token", "session", "cookie", "session cookie", "secret"})

_VERB = (
    r"(?:remember|memori[sz]e|save|store|keep|record|add(?: it| this)? to (?:your )?memory|"
    r"note(?: down)?|make a note of|take a "
    r"note of|don't forget)"
)
_NOUN = (
    r"(?:pass ?words?|passwd|passcodes?|passphrases?|pins?\b|otps?\b|cvv|credentials?|log[- "
    r"]?in (?:details|info(?:rmation)?|credentials?|password)"
    r"|my log[- ]?ins?\b|(?:api|access|secret|private|ssh) keys?|(?:access|auth|refresh|"
    r"session|api) tokens?|tokens?\b|secrets?\b"
    r"|(?:recovery|backup) codes?|(?:session|auth|login) cookies?\b|cookie values?|connection "
    r"strings?)(?![- ]?(?:managers?|polic(?:y|ies)|recipe|santa|garden))"
)
_ASK = (
    r"(?:^|[.!?;:]\s+|,\s*|\band\s+|\bthen\s+)(?:(?:please|pls|hey|hi|ok|okay|zoro|also|just|"
    r"so)[\s,:]+)*"
    r"(?:(?:can|could|will|would) you (?:please )?|i (?:want|need) you to |i(?:'d| would) "
    r"like you to )?"
)
_STORE_REQUEST = re.compile(
    rf"(?i){_ASK}(?:{_VERB}\b(?! to (?:change|reset|update|"
    rf"rotate)\b)[^.?!\n]{{0,60}}?(?<![a-z]){_NOUN}"
    rf"|use (?:this|my|"
    rf"the following)[^.?!\n]{{0,30}}?(?<![a-z]){_NOUN}[^.?!\n]{{0,40}}?"
    rf"\b(?:whenever|when|every time|next time)\b)"
)
_LATER = re.compile(
    rf"(?i)(?<![a-z])(?:{_NOUN}|my pass\b)(?:(?![.!?]\s)[^\n]){{0,80}}?\b(?:remember|save|"
    rf"store|keep|"
    rf"memori[sz]e|don['’]t forget)\s+(?:it|this|that|them)\b"
)
_TOKEN = re.compile(r"\S+")
# Any naming of a credential. Stricter than a disclosure: used only for what may become a memory.
_MENTION = re.compile(
    r"(?i)(?<![a-z])(?:pass ?words?|passwd|pswd|pwd|pw|passcodes?|passphrases?|pins?|otps?|cvv|"
    r"credentials?|api[ _-]?keys?|(?:secret|private|ssh|access) keys?|tokens?|secrets?|"
    r"log[- ]?ins?|(?:recovery|backup) codes?|session cookies?|(?:wifi|wi-fi|network) key|"
    r"combination (?:to|for|of) (?:my|the) (?:safe|lock|locker|vault))(?![a-z])"
    r"(?![- ]?(?:managers?|polic(?:y|ies)|pages?|screens?|buttons?|santa|recipe|garden))"
)
# "password hunter2", "pw - hunter2": a label run straight into something, with no verb between.
_SAYS_A_SECRET = re.compile(
    r"(?i)(?<![a-z])(?:password|passwd|pwd|pw|passcode|passphrase|login secret)"
    r"(?:\s+for\s+the\s+user)?\s*(?:[:=–—-]\s*)?[\"'`]?(?!(?:manager|policy|page|screen|"
    r"button)s?\b)"
    r"[^\s\"'`]{6,}[\"'`]?\s*[.!]?$"
)
_REQUEST_WORDS_LIST = (
    "remember memorise memorize save store keep record note down make take don dont forget please "
    "pls can could will would you i want need like to memory for next time later whenever when "
    "every log login logins logs in sign account details info information credentials credential "
    "password passwords passwd pwd pw pass word passcode passcodes passphrase pin pins otp cvv api "
    "access secret secrets private ssh key keys token tokens session cookie cookies recovery "
    "backup code codes connection string strings wifi router banking bank email gmail netflix "
    "server admin user use this that it my me s t i'd hey hi ok okay zoro also just so add and "
    "then them the following is here"
)
_REQUEST_WORDS = frozenset(_REQUEST_WORDS_LIST.split())


def _looks_secret(token: str) -> bool:
    """A single word that reads like a generated or "complex" password."""
    word = token.strip("\"'`.,;:!?()[]{}<>")
    if len(word) < 8 or "://" in word or re.fullmatch(r"[\w.+-]+@[\w-]+\.[\w.-]+", word):
        return False
    letters, digits = any(c.isalpha() for c in word), any(c.isdigit() for c in word)
    if letters and digits and any(c in "!@#$%^&*=+~|?" for c in word):
        return True
    if len(word) >= 24 and re.fullmatch(r"[A-Za-z0-9+/_=-]+", word):
        mixed = any(c.islower() for c in word) and any(c.isupper() for c in word)
        return digits and (mixed or re.fullmatch(r"[0-9a-fA-F]+", word) is not None)
    return False


def _is_value(value: str) -> bool:
    word = value.strip("\"'`.,!?;:)]}")
    if len(word) < 3 or word.lower() in _NOT_A_VALUE:
        return False
    return not (word.startswith("[REDACTED") or _STAND_IN.search(value))


def _assigned_value(text: str) -> bool:
    for pattern in (_ASSIGNED, _DASHED, _TAGGED):
        for match in pattern.finditer(text):
            label = match.group(1).lower()
            raw = match.group(2)
            value = raw.strip("\"'`.!?)]}")
            if not _is_value(raw):
                continue
            between = text[match.end(1) : match.start(2)]
            if _COPULA.search(between) and not _MINE.search(text[: match.start(1)]):
                plain = value.isalpha()
                if plain and not _CLAUSE_ENDS.match(text, match.end(2)):
                    continue
            if label in _NUMERIC:
                if any(c.isdigit() for c in value):
                    return True
            elif label in _STRICT_ONLY:  # everyday words: the value must look like a secret
                if len(value) >= 12 or any(not c.isalpha() for c in value):
                    return True
            else:
                return True
    return False


def _said_in_a_sentence(text: str) -> bool:
    for match in _REVERSED.finditer(text):  # "<value> is my password"
        value, label = match.group(1).strip("\"'`.,!?"), match.group(2).lower()
        word = label.startswith("pass") and len(value) >= 6 and value.lower() not in _NOT_A_VALUE
        if word or _looks_secret(value):
            return True
    if any(_is_value(m.group(1)) for m in _USED_AS.finditer(text)):
        return True
    for match in _USED_TO.finditer(text):
        value = match.group(1).strip("\"'`.,!?")
        if len(value) >= 6 and value.lower() not in _SIGN_IN_TOOLS and _is_value(value):
            return True
    if any(_is_value(m.group(1)) and _is_value(m.group(2)) for m in _PAIR.finditer(text)):
        return True
    if any(_is_value(m.group(1)) for m in _HINDI.finditer(text)):
        return True
    return _COMBINATION.search(text) is not None


def _names_a_value(text: str) -> bool:
    """Beyond the words of the request itself, is there anything that could be the secret?"""
    words = re.findall(r"[^\s,.;:!?\"'`()\[\]{}<>*/=|-]+", text.replace("’", "'"))
    return any(w.lower() not in _REQUEST_WORDS and w.lower() not in _NOT_A_VALUE for w in words)


def _url_secret(text: str) -> bool:
    """A password written into a URL, unless it is a stand-in such as user:password@host."""
    for match in _URL_PASSWORD.finditer(text):
        password = match.group(0).split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]
        if _is_value(password) and password.lower() not in ("pass", "secret"):
            return True
    return False


def _value_like(token: str) -> bool:
    """Letters and digits together, or a "complex" word: what a password tends to look like."""
    word = token.strip("\"'`.,;:!?()[]{}<>|")
    if len(word) < 6 or "://" in word or "@" in word and "." in word or "/" in word:
        return False
    mixed = any(c.isalpha() for c in word) and any(c.isdigit() for c in word)
    return (mixed and not _TECH_WORDS.match(word) and not _STAND_IN.search(word)) or _looks_secret(
        word
    )


def holds_credential(text: str) -> bool:
    """Did the user disclose a credential here? Decides what is refused and what is not stored."""
    if _PRIVATE_KEY.search(text) or _KEY_FORMATS.search(text) or _url_secret(text):
        return True
    if any(any(c.isdigit() for c in m) or len(m) >= 16 for m in _AUTH_HEADER.findall(text)):
        return True
    if _assigned_value(text) or _said_in_a_sentence(text) or _PIN_DIGITS.search(text):
        return True
    if any(_is_value(m.group(1)) for p in (_CHANGED_TO, _BARE) for m in p.finditer(text)):
        return True
    if mentions_credential(text) and any(_value_like(t) for t in _TOKEN.findall(text)):
        return True
    if (secret_reason(text) or "").startswith(("a card", "an ID")):
        return True
    asked = asks_to_store(text)
    if asked and not _FEATURE.search(text) and _names_a_value(text):
        return True
    context = asked or _SIGN_IN.search(text)
    return bool(context) and any(_looks_secret(t) for t in _TOKEN.findall(text))


def reply_holds_credential(text: str) -> bool:
    """For text ZORO or a model wrote: only an actual secret, never talk or code about one."""
    if _PRIVATE_KEY.search(text) or _KEY_FORMATS.search(text) or _url_secret(text):
        return True
    return any(
        len(token) >= 16 and any(c.isdigit() for c in token) for token in _AUTH_HEADER.findall(text)
    )


def asks_to_store(text: str) -> bool:
    """Is the user asking ZORO to keep a credential, whether or not the value is here?"""
    text = text.replace("’", "'")
    return bool(_STORE_REQUEST.search(text) or _LATER.search(text))


def mentions_credential(text: str) -> bool:
    return _MENTION.search(text) is not None


def request_is_sensitive(request: str) -> bool:
    """Should nothing be written to memory on the strength of this request?"""
    if request == WITHHELD or request.startswith("[not stored"):
        return True
    return asks_to_store(request) or holds_credential(request) or secret_reason(request) is not None


def memory_refusal(content: str, request: str | None = None) -> str | None:
    """A safe category if `content` must not become a memory, else None. Fails closed."""
    try:
        if content.strip() == WITHHELD:  # nothing real is left to remember
            return "credential_content"
        if request is not None and (request_is_sensitive(request) or mentions_credential(request)):
            return "sensitive_request"
        if secret_reason(content) or holds_credential(content) or asks_to_store(content):
            return "credential_content"
        named = mentions_credential(content) and _SAYS_A_SECRET.search(content)
        if named and _names_a_value(_MENTION.sub(" ", content)):
            return "credential_content"
        if any(_looks_secret(t) for t in _TOKEN.findall(content)):
            return "secret_like_token"
    except Exception:  # never log the input: only that the check could not be made
        log.error("The credential check failed; refusing the write")
        return "check_failed"
    return None


# --- audit of an existing database ------------------------------------------------------------

_AUDITED = (
    ("memories", "id", ("content",)),
    ("messages", "id", ("content",)),
    ("conversations", "id", ("title",)),
    (
        "actions",
        "id",
        ("user_request", "description", "parameters_json", "result", "error_message"),
    ),
    ("action_events", "id", ("detail",)),
)


def audit(path: Path) -> list[tuple[str, str, str]]:
    """(table, row id, column) for every stored value these rules flag. Read-only."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    found: list[tuple[str, str, str]] = []
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, key, columns in _AUDITED:
            if table not in tables:
                continue
            for column in columns:
                role = ", role" if table == "messages" else ""
                for row in conn.execute(f"SELECT {key}, {column}{role} FROM {table}"):
                    row_id, value = row[0], row[1]
                    if not isinstance(value, str) or value == WITHHELD:
                        continue
                    if table == "memories":
                        flagged = memory_refusal(value) is not None
                    elif role and row[2] != "user":
                        flagged = reply_holds_credential(value)
                    else:
                        flagged = holds_credential(value)
                    if flagged:
                        found.append((table, str(row_id), column))
    finally:
        conn.close()
    return found


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        print("usage: python -m zoro.security.credential_guard <path to zoro.db>")
        sys.exit(2)
    rows = audit(Path(sys.argv[1]))
    for table, row_id, column in rows:
        print(f"{table}  id={row_id}  column={column}")
    print(
        f"{len(rows)} value(s) look like they hold a credential. No content is shown; nothing "
        f"was changed."
    )
