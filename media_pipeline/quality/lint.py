"""Check generic story structure, timing indices and editorial bounds."""

from ..audio.synths import STYLES

MOTIONS = frozenset({"pop", "grow", "swim", "swim_slow", "stomp", "fall", "drive", "spin", "float"})


def lint(story, *, word_range=None):
    if not isinstance(story, dict):
        return ["Story must be a JSON object"]
    scenes = story.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return ["Story requires a nonempty scenes list"]

    problems = []
    seo = story.get("seo")
    title = seo.get("title") if isinstance(seo, dict) else None
    if not isinstance(title, str) or not title.strip() or len(title) > 100:
        problems.append("Title must contain 1 to 100 characters")
    if story.get("music", "groove") not in tuple(STYLES):
        problems.append("Unknown music style")
    text = []
    for index, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict) or not isinstance(scene.get("text"), str) or not scene["text"].strip():
            problems.append(f"Scene {index} requires narration text")
            continue
        line = scene["text"].strip()
        text.append(line)
        if scene.get("music", "groove") not in tuple(STYLES):
            problems.append(f"Scene {index} has an unknown music style")
        for key in ("set", "shot"):
            if key in scene and (not isinstance(scene[key], str) or not scene[key].strip()):
                problems.append(f"Scene {index} has an invalid {key}")
        props = scene.get("props", [])
        if not isinstance(props, list):
            problems.append(f"Scene {index} props must be a list")
            props = []
        for prop in props:
            problems.extend(_cue_errors(prop, len(line.split()), index, "prop"))
        if scene.get("card") is not None:
            problems.extend(_cue_errors(scene["card"], len(line.split()), index, "card"))

    if len(text) == len(scenes):
        schema = story.get("schema", 1)
        if type(schema) is not int or schema < 1:
            problems.append("Story schema must be a positive integer")
        elif schema >= 2:
            if len(text[0].split()) > 12:
                problems.append("Opening hook exceeds 12 words")
            if not any("?" in line or "؟" in line for line in text[-2:]):
                problems.append("End with a question")
        lower, upper = word_range or ((52, 72) if story.get("format") == "short" else (78, 112))
        count = sum(len(line.split()) for line in text)
        if not lower <= count <= upper:
            problems.append(f"Narration has {count} words; expected {lower} to {upper}")
    return problems


def _cue_errors(cue, word_count, scene, kind):
    if not isinstance(cue, dict):
        return [f"Scene {scene} {kind} must be an object"]
    problems = []
    index = cue.get("at", 0)
    if type(index) is not int or not 0 <= index < word_count:
        problems.append(f"Scene {scene} {kind} word index is out of range")
    if kind == "prop":
        if cue.get("anim", "pop") not in tuple(MOTIONS):
            problems.append(f"Scene {scene} has an unknown prop motion")
        symbol = cue.get("emoji", "")
        if not isinstance(symbol, str) or "\u200d" in symbol:
            problems.append(f"Scene {scene} has an unsupported prop symbol")
    elif not isinstance(cue.get("type", ""), str):
        problems.append(f"Scene {scene} card type must be text")
    return problems
