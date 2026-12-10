"""Level-lock music and effects to the gated RMS of the voice."""

import wave
from dataclasses import dataclass

import numpy as np

from .synths import SR


def gated_rms(samples, floor_db=-40, sample_rate=SR):
    """Measure RMS across active 50 ms blocks relative to the loudest block."""
    samples = np.asarray(samples, dtype=np.float64)
    if not samples.size:
        return 0.0
    block = max(1, round(0.05 * sample_rate))
    padded = np.pad(samples, (0, -len(samples) % block))
    levels = np.sqrt(np.mean(padded.reshape(-1, block) ** 2, axis=1))
    active = levels[levels > levels.max() * 10 ** (floor_db / 20)]
    return float(np.sqrt(np.mean(active ** 2))) if active.size else 0.0


@dataclass(frozen=True)
class Mix:
    samples: np.ndarray
    voice: np.ndarray
    music: np.ndarray
    effects: np.ndarray


def mix(voice, music, effects, *, music_under_db=16, effects_rms_ratio=0.5, effects_peak_ratio=0.7):
    """Apply fixed gains and a common clipping-prevention gain."""
    voice = np.asarray(voice, dtype=np.float64)
    voice_rms = gated_rms(voice)
    voice_peak = float(np.max(np.abs(voice), initial=0))

    def fit_and_scale(stem, rms_target, peak_cap=float("inf")):
        stem = np.asarray(stem, dtype=np.float64)[:len(voice)]
        stem = np.pad(stem, (0, len(voice) - len(stem)))
        rms = gated_rms(stem)
        peak = float(np.max(np.abs(stem), initial=0))
        return stem * min(rms_target / rms, peak_cap / peak) if rms and peak else stem

    music = fit_and_scale(music, voice_rms * 10 ** (-music_under_db / 20))
    effects = fit_and_scale(effects, voice_rms * effects_rms_ratio, voice_peak * effects_peak_ratio)
    samples = voice + music + effects
    gain = max(1, float(np.max(np.abs(samples), initial=0)))
    return Mix(samples / gain, voice / gain, music / gain, effects / gain)


def write_wave(path, samples):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, SR, 0, "NONE", "not compressed"))
        stream.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def read_wave(path):
    with wave.open(str(path), "rb") as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, SR):
            raise ValueError("Expected a 48 kHz mono 16-bit PCM wave file")
        return np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(np.float64) / 32767
