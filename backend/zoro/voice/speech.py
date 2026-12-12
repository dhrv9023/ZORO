"""Turning a streamed AI reply into speakable sentences, picking the voice, and the pipeline that
synthesises and plays them.

The text spoken is exactly the AI's reply text with markup removed. Nothing is rewritten,
summarised or translated here.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from zoro.voice.cancel import CancelToken
from zoro.voice.config import DEFAULT_ENGLISH_VOICE, MAX_SENTENCE_CHARS, MIN_SENTENCE_CHARS
from zoro.voice.exceptions import Cancelled, VoiceError
from zoro.voice.interfaces import AudioChunk, TtsEngine
from zoro.voice.models import VoiceInfo
from zoro.voice.playback import Player

log = logging.getLogger(__name__)

_FENCE = "```"
_ABBREVIATIONS = {
    "mr",
    "mrs",
    "ms",
    "dr",
    "prof",
    "vs",
    "etc",
    "sr",
    "jr",
    "st",
    "no",
    "e.g",
    "i.e",
    "a.m",
    "p.m",
}
_EMOJI = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff\U0000fe0f\U0000200d]+"
)
_URL = re.compile(r"(?:https?://|www\.)\S*[^\s.,;:!?)\]\"']")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+", re.MULTILINE)
_EMPHASIS = re.compile(r"\*\*|__|\*|~~|`|(?<!\w)_|_(?!\w)")


def clean_for_speech(text: str) -> str:
    """Strip markdown, URLs and emoji so the voice does not read symbols aloud."""
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = _HEADING.sub("", text)
    text = _BULLET.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = _EMOJI.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _ends_sentence(buffer: str, index: int) -> bool:
    """Is the punctuation at `index` the end of a sentence (not a decimal or an abbreviation)?"""
    char = buffer[index]
    if char in "!?।॥…\n":
        return True
    if char != ".":
        return False
    before = buffer[:index]
    word = re.search(r"([A-Za-z.]+)$", before)
    if word and word.group(1).lower().strip(".") in _ABBREVIATIONS:
        return False
    return not (
        index > 0
        and before[-1:].isdigit()
        and index + 1 < len(buffer)
        and buffer[index + 1].isdigit()
    )


class SentenceChunker:
    """Collects streamed text and releases it a sentence at a time.

    Fenced code blocks are dropped (read once as "code omitted"). Very short sentences are held
    back and joined to the next one so playback is not choppy.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._in_fence = False
        self._held_ticks = ""
        self._code_marked = False

    def feed(self, text: str) -> list[str]:
        self._buffer += self._strip_code(text)
        return self._drain(final=False)

    def flush(self) -> list[str]:
        self._buffer += self._held_ticks if not self._in_fence else ""
        self._held_ticks = ""
        return self._drain(final=True)

    def _strip_code(self, text: str) -> str:
        text = self._held_ticks + text
        self._held_ticks = ""
        out: list[str] = []
        while text:
            if _FENCE in text:
                head, _, text = text.partition(_FENCE)
                if not self._in_fence:
                    out.append(head)
                    if not self._code_marked:
                        out.append(" (code omitted). ")
                        self._code_marked = True
                self._in_fence = not self._in_fence
                continue
            tail = len(text) - len(text.rstrip("`"))
            if 0 < tail < 3:  # a fence marker may be split across two deltas
                self._held_ticks = text[-tail:]
                text = text[:-tail]
            if not self._in_fence:
                out.append(text)
            break
        return "".join(out)

    def _drain(self, final: bool) -> list[str]:
        sentences: list[str] = []
        start = 0
        i = 0
        buf = self._buffer
        while i < len(buf):
            if buf[i] in ".!?।॥…\n" and (i + 1 < len(buf) or final) and _ends_sentence(buf, i):
                # Closing quotes and brackets belong with the sentence.
                end = i + 1
                while end < len(buf) and buf[end] in "\"')]»”’":
                    end += 1
                if end < len(buf) and not buf[end].isspace():
                    i = end
                    continue
                piece = clean_for_speech(buf[start:end])
                if piece:
                    sentences.append(piece)
                start = end
                i = end
                continue
            if i - start >= MAX_SENTENCE_CHARS:
                cut = max(buf.rfind(",", start, i), buf.rfind(" ", start, i))
                cut = cut + 1 if cut > start else i
                piece = clean_for_speech(buf[start:cut])
                if piece:
                    sentences.append(piece)
                start = cut
                i = cut
                continue
            i += 1
        rest = buf[start:]
        if final:
            piece = clean_for_speech(rest)
            if piece:
                sentences.append(piece)
            rest = ""
        self._buffer = rest
        return self._merge_short(sentences, final)

    def _merge_short(self, sentences: list[str], final: bool) -> list[str]:
        merged: list[str] = []
        carry = ""
        for index, sentence in enumerate(sentences):
            candidate = f"{carry} {sentence}".strip()
            last = index == len(sentences) - 1
            if len(candidate) < MIN_SENTENCE_CHARS and not (final and last):
                carry = candidate
                continue
            merged.append(candidate)
            carry = ""
        if carry:
            # Held text goes back in front of the buffer so the next feed continues it.
            self._buffer = carry + " " + self._buffer
        return merged


# --- voice selection -----------------------------------------------------------------------------


@dataclass(frozen=True)
class VoiceChoice:
    voice: VoiceInfo | None
    notice: str | None = None  # shown to the user when the ideal voice is not installed


def choose_voice(
    voices: list[VoiceInfo], preferred: str | None, language: str, hinglish_voice: str = "english"
) -> VoiceChoice:
    """Pick an installed voice for a reply language ("en", "hi" or "hinglish").

    Only installed voices are ever returned. When a Hindi voice is wanted but none is installed,
    an English voice is used and the notice says so, rather than pretending. English is never read
    by a voice for another language.
    """
    if not voices:
        return VoiceChoice(None, "No speech voices are installed.")
    by_id = {v.id: v for v in voices}
    wanted = (
        "hi" if language == "hi" or (language == "hinglish" and hinglish_voice == "hindi") else "en"
    )
    matching = [v for v in voices if v.language_code == wanted]
    pick = by_id.get(preferred) if preferred else None
    if pick is not None and pick.language_code == wanted:
        return VoiceChoice(pick)
    if matching:
        default = by_id.get(DEFAULT_ENGLISH_VOICE)
        return VoiceChoice(default if default in matching else matching[0])
    if wanted == "en":
        return VoiceChoice(None, "No English speech voice is installed.")
    fallback = pick or next((v for v in voices if v.language_code == "en"), voices[0])
    return VoiceChoice(
        fallback,
        f"No Hindi voice is installed, so ZORO is using '{fallback.name}'. "
        "Add a Hindi Piper voice to the voices folder to hear Hindi properly.",
    )


# --- pipeline ------------------------------------------------------------------------------------


@dataclass
class SpeechTiming:
    first_text_at: float | None = None
    first_audio_at: float | None = None
    synth_s: float = 0.0
    play_started_at: float | None = None
    play_ended_at: float | None = None

    @property
    def tts_first_audio_ms(self) -> int | None:
        if self.first_text_at is None or self.first_audio_at is None:
            return None
        return int((self.first_audio_at - self.first_text_at) * 1000)

    @property
    def playback_ms(self) -> int | None:
        if self.play_started_at is None or self.play_ended_at is None:
            return None
        return int((self.play_ended_at - self.play_started_at) * 1000)


@dataclass
class SpeechOutcome:
    status: str  # "finished" | "cancelled" | "failed" | "silent"
    error: VoiceError | None = None
    timing: SpeechTiming = field(default_factory=SpeechTiming)


_END = object()


class SpeechPipeline:
    """Speaks one reply: sentences in, audio out, synthesis one sentence ahead of playback."""

    def __init__(
        self,
        tts: TtsEngine,
        player: Player,
        voice: VoiceInfo,
        speed: float,
        on_audio_start: Callable[[], None] | None = None,
        prefetch_chunks: int = 8,
    ) -> None:
        self._tts = tts
        self._player = player
        self._voice = voice
        self._speed = speed
        self._on_audio_start = on_audio_start
        self.cancel_token = CancelToken()
        self.timing = SpeechTiming()
        self._chunker = SentenceChunker()
        self._sentences: asyncio.Queue[object] = asyncio.Queue()
        self._audio: asyncio.Queue[object] = asyncio.Queue(maxsize=prefetch_chunks)
        self._tasks: list[asyncio.Task[None]] = []
        self._error: VoiceError | None = None
        self._text_ended = False
        self._spoke = False
        self._done: asyncio.Future[SpeechOutcome] | None = None

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._done = loop.create_future()
        self._tasks = [
            asyncio.create_task(self._synthesise(), name="tts-synth"),
            asyncio.create_task(self._play(), name="tts-play"),
        ]

    def feed(self, text: str) -> None:
        if self._text_ended or self.cancel_token.cancelled:
            return
        for sentence in self._chunker.feed(text):
            self._queue_sentence(sentence)

    def end_text(self) -> None:
        if self._text_ended:
            return
        self._text_ended = True
        for sentence in self._chunker.flush():
            self._queue_sentence(sentence)
        self._sentences.put_nowait(_END)

    def _queue_sentence(self, sentence: str) -> None:
        if self.timing.first_text_at is None:
            self.timing.first_text_at = time.perf_counter()
        self._sentences.put_nowait(sentence)

    def cancel(self, reason: str = "interrupted") -> None:
        """Stops synthesis and playback at once. Never touches the AI turn."""
        self.cancel_token.cancel(reason)
        self._player.stop(self.cancel_token)
        for task in self._tasks:
            task.cancel()

    async def wait(self) -> SpeechOutcome:
        assert self._done is not None, "call start() first"
        return await self._done

    # --- stages ----------------------------------------------------------------------------

    async def _synthesise(self) -> None:
        try:
            while True:
                item = await self._sentences.get()
                if item is _END:
                    break
                assert isinstance(item, str)
                started = time.perf_counter()
                async for chunk in self._tts.synthesize(
                    item, self._voice.id, self._speed, self.cancel_token
                ):
                    if self.timing.first_audio_at is None:
                        self.timing.first_audio_at = time.perf_counter()
                    await self._audio.put(chunk)
                self.timing.synth_s += time.perf_counter() - started
        except asyncio.CancelledError:
            raise
        except Cancelled:
            pass
        except VoiceError as exc:
            self._error = exc
            log.warning("Speech synthesis failed: %s", exc.code)
        finally:
            if not self.cancel_token.cancelled:
                await self._audio.put(_END)  # waits for room: the player is draining the queue

    async def _audio_stream(self) -> AsyncIterator[AudioChunk]:
        while True:
            item = await self._audio.get()
            if item is _END:
                return
            assert isinstance(item, AudioChunk)
            if not self._spoke:
                self._spoke = True
                self.timing.play_started_at = time.perf_counter()
                if self._on_audio_start is not None:
                    self._on_audio_start()
            yield item

    async def _play(self) -> None:
        status = "finished"
        error: VoiceError | None = None
        try:
            await self._player.play(self._audio_stream(), self.cancel_token)
            if not self._spoke:
                status = "silent"
        except asyncio.CancelledError:
            status = "cancelled"
        except Cancelled:
            status = "cancelled"
        except VoiceError as exc:
            status, error = "failed", exc
        finally:
            self.timing.play_ended_at = time.perf_counter()
            for task in self._tasks:
                if task is not asyncio.current_task():
                    task.cancel()
            if self._error is not None and status in ("finished", "silent"):
                status, error = "failed", self._error
            if self.cancel_token.cancelled and status != "failed":
                status = "cancelled"
            assert self._done is not None
            if not self._done.done():
                self._done.set_result(SpeechOutcome(status, error, self.timing))
