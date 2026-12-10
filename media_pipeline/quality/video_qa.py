"""Probe rendered media and measure freeze, black frames and loudness."""

import json
import math
import re
import subprocess


def check_video(path, settings, *, ffmpeg="ffmpeg", ffprobe="ffprobe"):
    path = str(path)
    probe = subprocess.run([
        ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate",
        "-of", "json", path,
    ], capture_output=True, text=True, check=True, timeout=30)
    info = json.loads(probe.stdout)
    streams = info.get("streams", [])
    video = next((stream for stream in streams if stream["codec_type"] == "video"), {})
    duration = float(info.get("format", {}).get("duration", 0))
    width, height = video.get("width"), video.get("height")
    black = frozen = None
    loudness = None
    if video:
        detector = subprocess.run([
            ffmpeg, "-nostdin", "-hide_banner", "-threads", "1", "-filter_threads", "1", "-i", path,
            "-map", "0:v:0", "-vf", "freezedetect=n=0.0005:d=0.4,blackdetect=d=0.05", "-an",
            "-f", "null", "-",
        ], capture_output=True, text=True, check=True, timeout=120).stderr
        black, frozen = detector.count("black_start:"), detector.count("freeze_start:")
    if any(stream["codec_type"] == "audio" for stream in streams):
        report = subprocess.run([
            ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-threads", "1", "-i", path, "-vn",
            "-map", "0:a:0", "-af", "ebur128=framelog=verbose", "-f", "null", "-",
        ], capture_output=True, text=True, check=True, timeout=120).stderr
        values = re.findall(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s+LUFS", report, re.MULTILINE)
        if values:
            loudness = float(values[-1])
    loudness_ok = loudness is not None and abs(loudness - settings["loudness_lufs"]) <= 3
    ok = (
        (width, height) == (settings["width"], settings["height"]) and math.isfinite(duration)
        and settings["min_seconds"] <= duration <= settings["max_seconds"]
        and black == 0 and frozen == 0 and loudness_ok
    )
    return {"ok": ok, "size": [width, height], "duration": duration, "fps": video.get("r_frame_rate"),
            "black": black, "frozen": frozen, "lufs": loudness}
