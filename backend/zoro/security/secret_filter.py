"""Detect secrets in text that is about to be stored long-term (memories, chat history).

Memories that look secret are refused outright. Chat history is stored with API-key-shaped
strings masked. Detection is heuristic: it errs towards refusing a memory.
"""

from __future__ import annotations

import re

from zoro.security.redaction import redactor

_PASSWORD_PHRASE = re.compile(
    r"(?i)\b(password|passwd|pwd|passcode|pin|otp|cvv|पासवर्ड|पिन)\b"
    r"(\s*(is|:|=|hai|h|है)\s*\S+|\s+\S+\s+(hai|h|है)\b)"
)
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_JWT = re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}")
_DIGIT_RUN = re.compile(r"(?<!\d)(?:\d[ -]?){12,19}(?!\d)")
_AADHAAR = re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def secret_reason(text: str) -> str | None:
    """Why `text` looks like it contains a secret, or None."""
    if redactor.redact(text) != text:
        return "an API key or token"
    if _PRIVATE_KEY.search(text):
        return "a private key"
    if _JWT.search(text):
        return "an access token"
    if _PASSWORD_PHRASE.search(text):
        return "a password or PIN"
    for match in _DIGIT_RUN.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return "a card number"
    if _AADHAAR.search(text):
        return "an ID number"
    return None


def mask_keys(text: str) -> str:
    """Mask API-key-shaped strings and registered secrets (used before storing chat text)."""
    return redactor.redact(text)
