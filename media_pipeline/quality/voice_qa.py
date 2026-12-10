"""Word recall with an injectable transcription backend."""

from collections import Counter
import re
from pathlib import Path
from typing import Protocol

from .text import words

ARABIC = re.compile(r"[ء-ي]+")
ARABIC_FORMS = str.maketrans("أإآةى", "اااهي")


class Transcriber(Protocol):
    def transcribe(self, audio: Path) -> str:
        """Return the words heard in the audio file."""


class MockTranscriber:
    """Return a supplied transcript in offline examples and tests."""

    def __init__(self, transcript):
        self.transcript = transcript

    def transcribe(self, audio):
        return self.transcript


def word_recall(script, transcript):
    reference = [word.translate(ARABIC_FORMS) for word in words(script)]
    heard_counts = Counter(word.translate(ARABIC_FORMS) for word in words(transcript))
    hits = 0
    unmatched = []
    # Match exact occurrences first so one spoken word cannot satisfy repeated reference occurrences.
    for word in reference:
        if heard_counts[word] > 0:
            heard_counts[word] -= 1
            hits += 1
        else:
            unmatched.append(word)
    # Match remaining Arabic words allowing a single-letter prefix difference while still consuming counts.
    for word in unmatched:
        if len(word) < 2 or ARABIC.fullmatch(word) is None:
            continue
        matched_key = None
        if len(word) >= 3 and heard_counts[word[1:]] > 0:
            matched_key = word[1:]
        else:
            for candidate, count in heard_counts.items():
                if count > 0 and len(candidate) >= 3 and ARABIC.fullmatch(candidate) and candidate[1:] == word:
                    matched_key = candidate
                    break
        if matched_key is not None:
            heard_counts[matched_key] -= 1
            hits += 1
    return hits / max(1, len(reference))


def check_voice(script, audio, transcriber: Transcriber, *, min_recall=0.75):
    recall = word_recall(script, transcriber.transcribe(audio))
    return {"recall": recall, "ok": recall >= min_recall}
