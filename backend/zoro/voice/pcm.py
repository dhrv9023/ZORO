"""Small PCM helpers on signed 16-bit little-endian mono bytes. Pure Python on purpose: the
capture path then needs no numpy, and a 20 ms block (320 samples) costs well under a millisecond."""

from __future__ import annotations

import math
import sys
from array import array

from zoro.voice.config import BYTES_PER_SAMPLE

_FULL_SCALE = 32768.0


def _samples(pcm: bytes) -> array[int]:
    usable = len(pcm) - (len(pcm) % BYTES_PER_SAMPLE)
    out: array[int] = array("h")
    out.frombytes(pcm[:usable])
    if sys.byteorder == "big":  # pragma: no cover - Windows and x86/ARM are little endian
        out.byteswap()
    return out


def _to_bytes(samples: array[int]) -> bytes:
    if sys.byteorder == "big":  # pragma: no cover
        samples = array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def sample_count(pcm: bytes) -> int:
    return len(pcm) // BYTES_PER_SAMPLE


def duration_s(pcm: bytes, sample_rate: int) -> float:
    return sample_count(pcm) / sample_rate if sample_rate > 0 else 0.0


def rms(pcm: bytes) -> float:
    """Root-mean-square level in 0..1 (1.0 = full scale)."""
    samples = _samples(pcm)
    if not samples:
        return 0.0
    total = sum(s * s for s in samples)
    return math.sqrt(total / len(samples)) / _FULL_SCALE


def peak(pcm: bytes) -> float:
    samples = _samples(pcm)
    return max((abs(s) for s in samples), default=0) / _FULL_SCALE


def decimate(pcm: bytes, factor: int) -> bytes:
    """Average every `factor` samples (box filter): brings 32/48 kHz capture down to 16 kHz."""
    if factor <= 1:
        return pcm
    samples = _samples(pcm)
    usable = len(samples) - (len(samples) % factor)
    out: array[int] = array(
        "h", (sum(samples[i : i + factor]) // factor for i in range(0, usable, factor))
    )
    return _to_bytes(out)


def scale(pcm: bytes, gain: float) -> bytes:
    """Multiply by `gain` with clipping. gain=1.0 returns the input unchanged."""
    if gain == 1.0 or not pcm:
        return pcm
    samples = _samples(pcm)
    out: array[int] = array("h", (max(-32768, min(32767, int(s * gain))) for s in samples))
    return _to_bytes(out)


def tone(freq_hz: float, seconds: float, sample_rate: int, amplitude: float = 0.3) -> bytes:
    """A sine tone. Used by the fake engines and by tests as 'speech'."""
    n = int(seconds * sample_rate)
    peak_value = amplitude * 32767
    out: array[int] = array(
        "h", (int(peak_value * math.sin(2 * math.pi * freq_hz * i / sample_rate)) for i in range(n))
    )
    return _to_bytes(out)


def silence(seconds: float, sample_rate: int) -> bytes:
    return bytes(int(seconds * sample_rate) * BYTES_PER_SAMPLE)
