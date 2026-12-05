"""Voice activity detection by adaptive energy.

This is deliberately simple: no extra dependency, no model, and cheap enough to run on every
20 ms block. It decides "is somebody speaking" from loudness relative to a noise floor that
follows the quietest recent audio. It does not tell speech from other loud sounds (a slammed door
counts), and a noisy room needs the sensitivity lowered. faster-whisper additionally applies its
own Silero VAD filter when transcribing, which trims silence and most non-speech noise from what
is sent to the model.

The minimum thresholds are low because some laptop microphones deliver speech very quietly: on
the target laptop, normal speech measured 0.0016-0.012 RMS over a room floor near 0.0002.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from zoro.voice.config import FRAME_MS, MIN_SPEECH_MS
from zoro.voice.pcm import rms

# (ratio over the noise floor, absolute minimum RMS) per sensitivity setting.
SENSITIVITY: dict[str, tuple[float, float]] = {
    "low": (4.0, 0.002),
    "medium": (3.0, 0.001),
    "high": (2.2, 0.0006),
}
# Interrupting ZORO while it talks must not be triggered by its own voice coming from the
# speakers, so it keeps a much higher bar than recording. Not a user setting.
BARGE_IN = (4.0, 0.020)

_FLOOR_MIN = 0.0002
_FLOOR_START_MAX = 0.005  # if the first audio is already loud, do not take it all as noise
_FLOOR_MAX = 0.05
_FLOOR_FALL = 0.2  # quickly down to a quieter block: a gap between words shows the real floor
_FLOOR_RISE = 0.003  # very slowly up (x2 in about 5 s), so quiet word endings stay speech
# Blocks this close to zero are not room sound: a stream starting up, a muted input, or a
# microphone that gates the gaps between words down to nothing.
_DIGITAL_SILENCE = 0.00006
# A stream starts with about 200 ms of it. Longer than this before any sound means gating, and the
# first sound heard (probably speech) must not then be taken for the noise floor.
_GATED_AFTER_BLOCKS = 25
_ONSET_MS = 60  # speech must persist this long before it counts as started (ignores clicks)


class EnergyVad:
    def __init__(self, sensitivity: str = "medium") -> None:
        self._ratio, self._minimum = SENSITIVITY.get(sensitivity, SENSITIVITY["medium"])
        self.floor = _FLOOR_MIN
        self._seeded = False  # the first real block sets the floor
        self._opening_silence = 0  # blocks of digital silence before that

    @classmethod
    def for_barge_in(cls) -> EnergyVad:
        vad = cls()
        vad._ratio, vad._minimum = BARGE_IN
        return vad

    @property
    def threshold(self) -> float:
        return max(self._minimum, self.floor * self._ratio)

    def is_speech(self, level: float) -> bool:
        if level <= _DIGITAL_SILENCE:
            if self._seeded:  # a gated gap is quieter than any room: let the floor fall to it
                self.floor = max(_FLOOR_MIN, self.floor + (level - self.floor) * _FLOOR_FALL)
            else:
                self._opening_silence += 1
                self._seeded = self._opening_silence >= _GATED_AFTER_BLOCKS
            return False
        if not self._seeded:
            self._seeded = True
            self.floor = min(_FLOOR_START_MAX, max(_FLOOR_MIN, level))
            return level > self.threshold
        speech = level > self.threshold
        # Tracked on every block, speech or not: otherwise steady noise above the threshold would
        # count as speech for ever.
        if level < self.floor:
            self.floor = max(_FLOOR_MIN, self.floor + (level - self.floor) * _FLOOR_FALL)
        else:
            self.floor = min(_FLOOR_MAX, level, self.floor * (1 + _FLOOR_RISE))
        return speech

    def block_is_speech(self, block: bytes) -> bool:
        return self.is_speech(rms(block))


class Phase(StrEnum):
    WAITING = "waiting"  # nothing said yet
    SPEAKING = "speaking"
    ENDED = "ended"  # speech followed by enough silence


@dataclass
class UtteranceDetector:
    """Turns a stream of per-block speech flags into onset / end-of-utterance decisions.

    Time is counted in audio blocks, not wall-clock, so behaviour is identical whether blocks
    arrive in real time or (in tests) much faster.
    """

    silence_ms: int
    block_ms: int = FRAME_MS
    min_speech_ms: int = MIN_SPEECH_MS
    phase: Phase = Phase.WAITING
    speech_ms: int = 0  # total speech heard in this utterance
    _run_ms: int = 0  # consecutive speech before onset
    _silence_run_ms: int = 0
    waited_ms: int = 0  # audio time spent in WAITING (for no-speech timeouts)

    def update(self, speech: bool) -> Phase:
        if self.phase == Phase.ENDED:
            return self.phase
        if self.phase == Phase.WAITING:
            self.waited_ms += self.block_ms
            self._run_ms = self._run_ms + self.block_ms if speech else 0
            if self._run_ms >= _ONSET_MS:
                self.phase = Phase.SPEAKING
                self.speech_ms = self._run_ms
                self._silence_run_ms = 0
            return self.phase
        # SPEAKING
        if speech:
            self.speech_ms += self.block_ms
            self._silence_run_ms = 0
        else:
            self._silence_run_ms += self.block_ms
            if self._silence_run_ms >= self.silence_ms:
                if self.speech_ms >= self.min_speech_ms:
                    self.phase = Phase.ENDED
                else:  # a blip, not an utterance: start over
                    self.reset()
        return self.phase

    def reset(self) -> None:
        self.phase = Phase.WAITING
        self.speech_ms = 0
        self._run_ms = 0
        self._silence_run_ms = 0

    @property
    def onset_ms(self) -> int:
        return _ONSET_MS
