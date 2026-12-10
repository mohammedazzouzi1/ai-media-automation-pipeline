"""Detect similar openings, narration, titles and visual cues in recent stories."""

from .text import words


def grams(text, n=3):
    if n < 1:
        raise ValueError("Gram size must be positive")
    normalized = " ".join(words(text))
    if 0 < len(normalized) < n:
        return {normalized}
    return {normalized[index:index + n] for index in range(len(normalized) - n + 1)}


def jaccard(left, right):
    return len(left & right) / max(1, len(left | right))


def _visual(story):
    cues = set()
    for scene in story["scenes"]:
        if scene.get("set") or scene.get("shot"):
            cues.add((scene.get("set"), scene.get("shot")))
        cues.update(("prop", prop["emoji"]) for prop in scene.get("props", []) if prop.get("emoji"))
    return cues


def _opening(story):
    scene = story["scenes"][0]
    return scene.get("set"), scene.get("shot"), (scene.get("props") or [{}])[0].get("emoji")


def _features(story):
    return (
        grams(story["scenes"][0]["text"]),
        grams(" ".join(scene["text"] for scene in story["scenes"])),
        grams(story["seo"]["title"]),
        _visual(story),
    )


def check(story, recent):
    """Return the verdict and reasons. Pass (slug, story) pairs oldest first."""
    recent = list(recent)[-10:]
    reasons = []
    features = _features(story)
    for slug, other in recent:
        for name, limit, left, right in zip(
            ("hook", "script", "title", "visuals"), (0.45, 0.35, 0.45, 0.75), features, _features(other)
        ):
            score = jaccard(left, right)
            if score > limit:
                reasons.append(f"{name} too similar to {slug} ({score:.2f})")
    opening = _opening(story)
    if any(opening) and any(opening == _opening(other) for _, other in recent[-3:]):
        reasons.append("Opening visual cues repeat a recent story")
    return not reasons, reasons
