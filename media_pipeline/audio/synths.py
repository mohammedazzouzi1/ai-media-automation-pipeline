"""Sample-free instruments and effects at 48 kHz."""

import numpy as np

SR = 48_000
STYLES = frozenset({"groove", "aqua", "baroque", "mech", "modal", "synthwave"})


def timeline(duration):
    return np.arange(round(duration * SR)) / SR


def midi(note):
    return 440 * 2 ** ((note - 69) / 12)


def tone(frequency, time):
    return np.sin(2 * np.pi * frequency * time)


def filtered(samples, cutoff, *, high=False):
    if not len(samples):
        return samples
    frequencies = np.fft.rfftfreq(len(samples), 1 / SR)
    response = 1 / (1 + (frequencies / cutoff) ** 4)
    return np.fft.irfft(np.fft.rfft(samples) * (1 - response if high else response), len(samples))


def place(buffer, signal, start, gain=1):
    """Add a cue, trimming portions outside the destination."""
    index = round(start * SR)
    if index < 0:
        signal = signal[-index:]
        index = 0
    end = min(len(buffer), index + len(signal))
    if end > index:
        buffer[index:end] += gain * signal[:end - index]


def string_pluck(note, duration, style):
    time = timeline(duration)
    frequency = midi(note)
    if style == "baroque":
        signal = sum(0.75 ** harmonic * np.sin(2 * np.pi * frequency * (harmonic + 1) * time + harmonic)
                     for harmonic in range(10))
        return filtered(signal * np.minimum(1, time / 0.001) * np.exp(-time * 7), 200, high=True)
    if style == "modal":
        signal = sum(0.6 ** harmonic * tone(frequency * (harmonic + 1), time) / (1 + harmonic * 0.3)
                     for harmonic in range(9))
        return filtered(signal * np.minimum(1, time / 0.003) * np.exp(-time * 4.5), 2600)
    brightness, detune, decay, attack, harmonics = {
        "groove": (0.55, 0.0015, 6, 0.002, 7),
        "mech": (0.62, 0.001, 6.5, 0.0015, 8),
    }[style]
    signal = sum(brightness ** harmonic * tone(frequency * (harmonic + 1) * (1 + detune * harmonic), time)
                 for harmonic in range(harmonics))
    return signal * np.minimum(1, time / attack) * np.exp(-time * decay)


def hand_drum(low, rng):
    time = timeline(0.25)
    if low:
        return tone(80 + 60 * np.exp(-time * 40), time) * np.exp(-time * 12)
    noise = filtered(rng.standard_normal(len(time)), 1200, high=True)
    return 0.7 * noise * np.exp(-time * 35) + 0.3 * tone(420, time) * np.exp(-time * 30)


def kick():
    time = timeline(0.35)
    phase = np.cumsum(50 + 90 * np.exp(-time * 30)) / SR
    return tone(1, phase) * np.exp(-time * 9)


def clap(rng):
    time = timeline(0.2)
    noise = filtered(rng.standard_normal(len(time)), 900, high=True)
    return 0.7 * noise * (np.exp(-time * 40) + 0.5 * np.exp(-abs(time - 0.012) * 300))


def tick(rng):
    time = timeline(0.03)
    noise = filtered(rng.standard_normal(len(time)), 3000, high=True)
    return noise * np.exp(-time * 200) + 0.5 * tone(2400, time) * np.exp(-time * 150)


def marimba(note):
    time = timeline(0.45)
    frequency = midi(note)
    partials = tone(frequency, time) + 0.25 * tone(frequency * 4, time) * np.exp(-time * 30)
    return partials * np.exp(-time * 7) * np.minimum(1, time / 0.002)


def effect(name, rng):
    """Synthesize one transient or transition cue."""
    if name == "pop":
        time = timeline(0.12)
        return tone(500 + 900 * time / 0.12, time) * np.exp(-time * 30)
    if name == "chime":
        time = timeline(1.2)
        return 0.3 * sum(tone(freq, time) * np.exp(-decay * time)
                         for freq, decay in ((2093, 4), (3136, 6), (4186, 8)))
    if name == "shimmer":
        time = timeline(0.9)
        result = np.zeros(len(time))
        for index, note in enumerate((84, 88, 91, 96, 100)):
            delay = np.maximum(0, time - index * 0.12)
            result += tone(midi(note), time) * np.sqrt(delay) * np.exp(-delay * 2.5)
        return result * 0.25
    if name == "whoosh":
        time = timeline(0.5)
        return filtered(rng.standard_normal(len(time)), 2500) * np.sin(np.pi * time / 0.5) ** 2
    time = timeline(0.4)
    noise = filtered(rng.standard_normal(len(time)), 1200)
    return tone(75 * (1 + 0.6 * np.exp(-time * 40)), time) * np.exp(-time * 14) + 0.5 * noise * np.exp(-time * 30)


def drone(duration, rng):
    time = timeline(duration)
    result = sum(gain * tone(midi(38 + note), time)
                 for note, gain in ((0, 1), (7, 0.5), (12, 0.35), (13, 0.15)))
    result *= np.minimum(1, time / 0.6) * np.clip((duration - time) / 0.3, 0, 1)
    result = filtered(result, 900)
    roll_duration = min(1.4, duration)
    start = 0.0
    while start < roll_duration - 0.03:
        fraction = start / roll_duration
        place(result, hand_drum(False, rng), start, 0.25 + 0.45 * fraction)
        start += max(0.035, 0.11 - 0.08 * fraction)
    return result


def music_piece(style, duration, rng):
    """Synthesize one continuous arrangement, faded at its boundary."""
    result = np.zeros(len(timeline(duration)), dtype=np.float32)
    root = (38, 38, 41, 36)
    if style == "groove":
        scale, melody = (60, 62, 64, 67, 69, 72, 74, 76), (4, 5, 4, 3, 2, 3, 4, 2, 0, 2, 3, 4, 5, 7, 6, 4)
        beat = 60 / 116
        for index, start in enumerate(np.arange(0, duration, beat)):
            low = index % 2 == 0
            place(result, hand_drum(low, rng), start, 0.55 if low else 0.3)
            place(result, hand_drum(False, rng), start + beat / 2, 0.18)
            if index % 4 == 0:
                place(result, string_pluck((48, 48, 43, 45)[index // 4 % 4], 0.9, style), start, 0.32)
            offset = beat / 2 if index % 3 == 2 else 0
            place(result, string_pluck(scale[melody[index % 16]], 0.4, style), start + offset, 0.2)
    elif style == "baroque":
        chords = ((50, 57, 62, 65), (46, 53, 58, 62), (48, 55, 60, 64), (45, 52, 57, 61))
        for index, start in enumerate(np.arange(0, duration, 30 / 108)):
            chord = chords[index // 8 % 4]
            note = chord[(1, 2, 3, 2)[index % 4]] + 12
            place(result, string_pluck(note, 0.35, style), start, 0.22)
            if index % 4 == 0:
                place(result, string_pluck(chord[0] - 12, 0.8, style), start, 0.3)
            place(result, tick(rng), start, 0.18)
    else:
        _rhythmic_piece(result, style, duration, root, rng)
    fade = min(len(result), round(0.12 * SR))
    if fade:
        result[-fade:] *= np.linspace(1, 0, fade) ** 2
    return result


def _rhythmic_piece(result, style, duration, root, rng):
    tempo = {"aqua": 122, "mech": 112, "modal": 116 / 2.6, "synthwave": 112}[style]
    low_beats = (0, 4) if style == "synthwave" else (0, 3, 6)
    high_beats = (2, 5, 7) if style == "mech" else (2, 6)
    scale, melody = {
        "aqua": ((62, 65, 67, 69, 72, 74, 77, 79), (0, 2, 4, 2, 5, 4, 2, 1, 0, 3, 5, 7, 6, 4, 2, 4)),
        "mech": ((74, 75.5, 77, 79, 81, 82, 84, 86), (0, 1, 2, 3, 2, 1, 0, 1, 2, 4, 3, 2, 1, 2, 1, 0)),
        "modal": ((50, 51, 54, 55, 57, 58, 60, 62), (0, 1, 2, 1, 3, 4, 3, 2, 1, 2, 3, 5, 4, 3, 1, 0)),
        "synthwave": ((), ()),
    }[style]
    for index, start in enumerate(np.arange(0, duration, 30 / tempo)):
        step = index % 8
        if style == "modal":
            place(result, hand_drum(step % 2 == 0, rng), start, 0.35 if step % 2 == 0 else 0.2)
            place(result, string_pluck(scale[melody[index % 16]], 0.7, style), start, 0.32)
            if step % 4 == 0:
                place(result, string_pluck(38, 1.2, style), start, 0.25)
            continue
        if step in low_beats:
            place(result, hand_drum(True, rng) if style == "mech" else kick(), start, 0.45)
        if step in high_beats:
            place(result, hand_drum(False, rng) if style == "mech" else clap(rng), start, 0.3)
        offset = 15 / tempo
        place(result, hand_drum(False, rng) if style == "aqua" else tick(rng), start + offset, 0.1)
        if style == "synthwave" or (style == "aqua" and step % 2 == 0):
            time = timeline((27 if style == "synthwave" else 54) / tempo)
            bass = tone(midi(root[index // 8 % 4]), time) * np.minimum(1, time / 0.01) * np.exp(-time * 2.5)
            place(result, bass, start, 0.45)
        if style == "aqua":
            place(result, marimba(scale[melody[index % 16]]), start + (offset if index % 3 == 1 else 0), 0.24)
        if style == "mech":
            place(result, string_pluck(scale[melody[index % 16]], 0.4, style), start, 0.2)
            if step == 0:
                place(result, string_pluck(50, 0.9, style), start, 0.25)
