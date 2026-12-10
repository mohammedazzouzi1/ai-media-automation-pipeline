"""Run two synthetic projects through the offline public pipeline."""

import argparse
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfoNotFoundError

import numpy as np

from .audio.mix import mix, read_wave, write_wave
from .audio.stems import build_stems
from .audio.synths import timeline, tone
from .config import load_config
from .publishing.planner import PublicationPlanner
from .quality.lint import lint
from .quality.variety import check as check_variety
from .quality.video_qa import check_video
from .quality.voice_qa import MockTranscriber, check_voice
from .scheduler import Scheduler
from .stages import NeedsReview, StageSkipped, assert_regular_subpath, is_link_or_junction
from .store import Store
from .windows import local_to_utc, time_zone

DURATION = 3.0
STORIES = {
    "example-project-one": {
        "schema": 2, "music": "groove", "seo": {"title": "A folded sail"},
        "scenes": [
            {"text": "Paper can carry a breeze.", "set": "desk", "shot": "wide"},
            {"text": "Which fold makes a steadier sail?", "set": "window", "shot": "side",
             "props": [{"at": 2, "anim": "grow", "emoji": "⛵"}]},
        ],
    },
    "example-project-two": {
        "schema": 2, "music": "aqua", "seo": {"title": "Rain under glass"},
        "scenes": [
            {"text": "Cold glass collects tiny droplets.", "set": "shelf", "shot": "close"},
            {"text": "Where did that water come from?", "set": "table", "shot": "overhead",
             "card": {"at": 2, "type": "label", "text": "Condensation"}},
        ],
    },
}


class VoiceGenerator(Protocol):
    def generate(self, lines: list[str], target: Path) -> dict:
        """Write a voice track and return its timing data."""


class MockVoice:
    """Write a sine-tone placeholder through the voice generator interface."""

    def generate(self, lines, target):
        time = timeline(DURATION)
        envelope = 0.7 + 0.3 * tone(4, time) ** 2
        wave = 0.24 * tone(220, time) * envelope + 0.06 * tone(440, time)
        write_wave(target, wave)
        step = DURATION / len(lines)
        beats = [step * index for index in range(len(lines))]
        words = [[start + step * index / len(line.split()) for index, _ in enumerate(line.split())]
                 for line, start in zip(lines, beats)]
        return {"duration": DURATION, "beats": beats, "words": words}


def _ensure_safe_output_dir(out_dir: Path):
    """Reject symlinks and Windows junctions on the output directory and any existing children."""
    target = Path(out_dir)
    for ancestor in (target, *target.parents):
        if ancestor.exists() and is_link_or_junction(ancestor):
            raise ValueError(f"Refusing symlink or junction in output path: {ancestor}")
    if target.exists():
        if not target.is_dir():
            raise ValueError(f"Output path exists and is not a directory: {target}")
        for entry in target.rglob("*"):
            if is_link_or_junction(entry):
                raise ValueError(f"Refusing symlink or junction inside output directory: {entry}")


def _write_json(path, data, *, root=None):
    target = Path(path)
    if root is not None:
        assert_regular_subpath(Path(root), target.relative_to(Path(root)))
    elif target.exists() and is_link_or_junction(target):
        raise ValueError(f"Refusing symlink or junction write target: {target}")
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _script(project):
    return [scene["text"] for scene in project.story["scenes"]]


def _handlers(store, config, ffmpeg, ffprobe, voice: VoiceGenerator):
    video = config["video"]

    def lint_stage(project):
        problems = lint(project.story, word_range=(4, 28))
        if not problems:
            with store.connect() as conn:
                recent = [(row[0], json.loads(row[1])) for row in conn.execute("""
                    SELECT slug, story FROM projects JOIN jobs USING (slug)
                    WHERE slug<>? AND status IN ('ready', 'uploaded') ORDER BY updated_at DESC, slug LIMIT 10
                    """, (project.slug,))]
            _, problems = check_variety(project.story, reversed(recent))
        if problems:
            raise NeedsReview(" | ".join(problems))
        return ()

    def voice_stage(project):
        root = project.directory
        timing = voice.generate(_script(project), root / "voice.wav")
        _write_json(root / "timing.json", timing)
        return "voice.wav", "timing.json"

    def audio_stage(project):
        root = project.directory
        timing = json.loads((root / "timing.json").read_text(encoding="utf-8"))
        music, effects = build_stems(project.story, timing["duration"], timing["beats"], timing["words"],
                                     fps=video["fps"])
        write_wave(root / "music.wav", music)
        write_wave(root / "effects.wav", effects)
        combined = mix(read_wave(root / "voice.wav"), music, effects)
        write_wave(root / "mix.wav", combined.samples)
        return "music.wav", "effects.wav", "mix.wav"

    def render_stage(project):
        if ffmpeg is None:
            raise StageSkipped("FFmpeg is unavailable")
        root = project.directory
        pattern = f"testsrc2=size={video['width']}x{video['height']}:rate={video['fps']}"
        loudness = f"loudnorm=I={video['loudness_lufs']}:TP=-1.5:LRA=7"
        subprocess.run([
            ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-filter_threads", "1", "-f", "lavfi", "-i", pattern, "-i", "mix.wav",
            "-t", str(DURATION), "-map", "0:v:0", "-map", "1:a:0", "-af", loudness, "-ar", "48000",
            "-c:v", "libx264", "-threads:v", "2", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-movflags", "+faststart", "video.mp4",
        ], cwd=root, check=True, capture_output=True, timeout=120)
        return ("video.mp4",)

    def qa_stage(project):
        if ffmpeg is None or ffprobe is None:
            raise StageSkipped("Video QA requires FFmpeg and FFprobe")
        root = project.directory
        script = " ".join(_script(project))
        voice_report = check_voice(script, root / "voice.wav", MockTranscriber(script),
                                   min_recall=config["whisper"]["min_recall"])
        report = check_video(root / "video.mp4", video, ffmpeg=ffmpeg, ffprobe=ffprobe)
        _write_json(root / "qa.json", {"voice": voice_report, "video": report})
        if not voice_report["ok"] or not report["ok"]:
            raise NeedsReview("Voice or video QA failed")
        return ("qa.json",)

    return {
        "lint": lint_stage, "voice": voice_stage, "audio": audio_stage, "render": render_stage,
        "qa": qa_stage, "queue_upload": lambda project: (),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Directory for local demo artifacts")
    args = parser.parse_args(argv)
    config = load_config()
    # The shipped example config keeps auto_upload_private=false by default; the offline demo explicitly opts in
    # because it uses MockPublisher against a local ledger only.
    config["autonomy"]["auto_upload_private"] = True
    zone_name = config["publishing"]["timezone"]
    try:
        zone = time_zone(zone_name)
    except ZoneInfoNotFoundError:
        print(f"Time zone data unavailable for {zone_name}; using UTC for the demo.")
        config["publishing"]["timezone"] = "UTC"
        config["publishing"]["quota_timezone"] = "UTC"
        zone = time_zone("UTC")
    _ensure_safe_output_dir(args.out)
    instant = local_to_utc(date(2030, 1, 15), "09:15", zone)
    store = Store(args.out)
    for slug, story in STORIES.items():
        project = store.add_project(slug, story)
        _write_json(project.directory / "story.json", story, root=project.directory)

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    handlers = _handlers(store, config, ffmpeg, ffprobe, MockVoice())
    Scheduler(store, config, handlers, clock=lambda: instant, sleep=lambda seconds: None).run()
    summary = PublicationPlanner(store, config).dispatch(instant)
    jobs = [store.job(slug) for slug in STORIES]
    with store.connect() as conn:
        slot_count = conn.execute("SELECT COUNT(*) FROM slots").fetchone()[0]

    for job in jobs:
        reason = f" ({job['last_error']})" if job["last_error"] else ""
        print(f"{job['slug']}: {job['status']}{reason}")
    print(f"Projects: {len(jobs)} | Slots: {slot_count} | Mock uploads: "
          f"{sum(job['status'] == 'uploaded' for job in jobs)}")
    return int(bool(summary["issues"]) or any(job["status"] not in {"uploaded", "skipped"} for job in jobs))


if __name__ == "__main__":
    raise SystemExit(main())
