"""Place procedural music and effects using scene and word timing."""

import numpy as np

from . import synths as synth

MOTION_EFFECTS = {
    "swim": ("whoosh", -0.3, 0.45), "swim_slow": ("whoosh", -0.3, 0.45),
    "drive": ("whoosh", -0.3, 0.45), "stomp": ("impact", 0, 0.8),
    "grow": ("shimmer", 0, 0.4), "fall": ("whoosh", -0.45, 0.5),
}


def build_stems(story, duration, beat_starts, word_starts, *, fps=30, seed=7):
    """Build mono float stems from scene starts and per-scene word starts."""
    scenes = story["scenes"]
    if not scenes or not len(scenes) == len(beat_starts) == len(word_starts):
        raise ValueError("Each scene needs a beat start and a word timing list")
    cuts = [0.0] + [max(0, min(duration, (round(start * fps) - 3) / fps))
                    for start in beat_starts[1:]] + [duration]
    if cuts != sorted(cuts) or duration <= 0:
        raise ValueError("Scene timing must be ordered within the stem")
    rng = np.random.default_rng(seed)
    music = np.zeros(round(duration * synth.SR), dtype=np.float32)
    effects = np.zeros_like(music)
    base = story.get("music", "groove")
    arrangement = [(scene.get("music", base), scene.get("mood")) for scene in scenes]
    first = 0
    while first < len(scenes):
        end = first + 1
        while end < len(scenes) and arrangement[end] == arrangement[first]:
            end += 1
        style, mood = arrangement[first]
        length = cuts[end] - cuts[first]
        piece = synth.drone(length, rng) if mood == "drama" else synth.music_piece(style, length, rng)
        synth.place(music, piece, cuts[first])
        first = end

    for index, scene in enumerate(scenes):
        def cue_time(word):
            times = word_starts[index]
            return (round(times[word] * fps) - 2) / fps if times else beat_starts[index]

        if index and scene.get("set") != scenes[index - 1].get("set"):
            synth.place(effects, synth.effect("whoosh", rng), cuts[index] - 0.15, 0.6)
        for prop in scene.get("props", []):
            motion = prop.get("anim", "pop")
            name, offset, gain = MOTION_EFFECTS.get(motion, ("pop", 0, 0.7))
            start = cue_time(prop.get("at", 0))
            synth.place(effects, synth.effect(name, rng), start + offset, gain)
            if motion == "fall":
                synth.place(effects, synth.effect("impact", rng), start, 0.8)
        if card := scene.get("card"):
            name = "impact" if card.get("type", "").startswith("stamp") else "chime"
            synth.place(effects, synth.effect(name, rng), cue_time(card.get("at", 0)), 0.5)
    fade = min(len(music), round(0.06 * synth.SR))
    if fade:
        music[-fade:] *= np.linspace(1, 0, fade)
    return _normalize(music), _normalize(effects)


def _normalize(stem):
    peak = float(np.max(np.abs(stem), initial=0))
    return stem * (0.9 / peak) if peak else stem
