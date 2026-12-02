"""Reply-language detection: English, Hindi (Devanagari) or Hinglish (Roman Hindi)."""

from __future__ import annotations

import re
from typing import Literal

Lang = Literal["en", "hi", "hinglish"]

# Words that are almost never English, so one is enough in a short message.
_STRONG = frozenset({
    "kya", "kaise", "kaisa", "kaisi", "nahi", "nahin", "hai", "hain", "batao", "bataiye", "bhai",
    "yaar", "accha", "acha", "achha", "theek", "thik", "kyun", "kyon", "chahiye", "haan", "mujhe",
    "tumhe", "aapko", "kaun", "kitna", "kitne", "karo", "kijiye", "samjhao", "dikhao", "suno",
})
# Common Hindi function words that also look like English words or names, so they only count
# towards the ratio.
_WEAK = frozenset({
    "mera", "meri", "mere", "tum", "aap", "kar", "karna", "raha", "rahi", "rahe", "hoga", "tha",
    "thi", "hum", "kuch", "sab", "bahut", "abhi", "phir", "matlab", "bolo", "wala", "wali", "se",
    "ko", "ka", "ki", "ke", "mein", "aur", "lekin", "toh", "bhi", "kab", "kahan", "kal", "aaj",
    "ji", "ho", "hu", "hoon", "kiya", "diya", "liya", "gaya", "naya", "purana",
})
_WORD = re.compile(r"[a-z]+")


def _is_devanagari(ch: str) -> bool:
    return "ऀ" <= ch <= "ॿ"


def detect_language(text: str) -> Lang:
    script = [c for c in text if c.isalpha() or _is_devanagari(c)]
    if not script:
        return "en"
    if sum(_is_devanagari(c) for c in script) / len(script) >= 0.3:
        return "hi"
    words = _WORD.findall(text.lower())
    if not words:
        return "en"
    strong = sum(w in _STRONG for w in words)
    weak = sum(w in _WEAK for w in words)
    if strong >= 2 or (strong >= 1 and len(words) <= 4):
        return "hinglish"
    if strong + weak >= 2 and (strong + weak) / len(words) >= 0.25:
        return "hinglish"
    return "en"


def resolve_language(setting: str, text: str) -> Lang:
    if setting in ("en", "hi", "hinglish"):
        return setting  # type: ignore[return-value]
    return detect_language(text)
