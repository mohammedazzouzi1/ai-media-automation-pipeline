# Technical notes

## Modules

| Module | Responsibility |
| --- | --- |
| `config.py` | Loads the example JSON or an explicit configuration file. |
| `store.py` | Creates SQLite tables and project directories under the selected data directory. |
| `windows.py` | Evaluates local operating windows and minimum remaining time. |
| `slots.py` | Applies the daily slot count and minimum gap, then selects windows by rotation or UCB1. |
| `stages.py`, `scheduler.py` | Run stages in order, verify artifact checkpoints, and record retries and review status. |
| `audio/synths.py`, `audio/stems.py`, `audio/mix.py` | Synthesize 48 kHz cues and music, place them using scene and word timing, and apply fixed gains. |
| `quality/lint.py`, `quality/variety.py`, `quality/text.py` | Check story structure and timing indices, normalize text, and compare recent stories by character n-gram Jaccard similarity. |
| `quality/voice_qa.py`, `quality/video_qa.py` | Score word recall through a transcriber interface and check video resolution, duration, frozen frames, black frames, and integrated loudness. |
| `publishing/base.py`, `publishing/mock.py`, `publishing/planner.py` | Define the publisher interface, store mock uploads in JSON, enforce privacy and quota, and assign ready projects to slots. |
| `demo.py` | Runs two synthetic projects with a sine-tone voice, a supplied transcript and a three-second test-pattern render. |

## Data flow

1. Register an immutable story in the data directory. The scheduler runs `lint → voice → audio → render → qa → queue_upload` during a configured operating window. Each handler returns its relative output paths. SQLite commits a checkpoint with the SHA-256 digest of each artifact after the handler completes.
2. A later run skips sound checkpoints and rebuilds from the first missing or changed artifact. A process exit releases the SQLite writer lock automatically. The next holder replaces any leftover PID marker. Transient errors retry with backoff up to the run and job limits. Lint and QA rejections leave the project in `needs_review`. A revised story uses a new project slug.
3. The planner reconciles interrupted uploads before closing missed slots. It assigns the earliest eligible slot to each ready project and extends the planning horizon for a backlog. Uploads require the operating window, the lead time, intact render and QA checkpoints, and an available quota-day upload. A planned slot and upload time are separate fields. By default, the JSON ledger records a private upload without a scheduled publication time.
4. The slot learner accepts timestamped observations. It takes the earliest supplied snapshot at or after the measurement age and normalizes views by the upper median of measured uploads on the same local day. Window selection starts with configured seed slots, rotates through less-used windows, and applies UCB1 once every window has enough observations.

## Public edition

The example replaces the production renderer with an FFmpeg test pattern and uses `MockVoice`, `MockTranscriber`, and `MockPublisher` for the external integration points. The supplied transcript demonstrates the recall calculation. Real voice transcription, platform scheduling, account monitoring, analytics collection, and report delivery require separate integrations. Publishing and production are invoked explicitly. The configuration retains the staged daily-time and minimum quota-day target fields as reference values. Generic lint rules retain word-count checks, with a shorter range for the demo.

Use Python 3.12 with NumPy. Rendering also needs FFmpeg with H.264 encoding and FFprobe for media QA. The demo falls back to UTC when the configured IANA time zone data is unavailable. If FFmpeg is unavailable, both projects still generate story and audio files and the planner creates slots. The jobs pause at render and the upload ledger stays empty until the media can pass QA.

## Commands and observed results

Run from the repository root.

```text
python -m unittest discover -s tests -t .
python -m media_pipeline.demo --out demo-output
```

Observed on Windows 11, Python 3.12, FFmpeg 9.0: the suite ran 41 tests (OK). The demo rendered two 3-second 1080x1920 test-pattern clips, passed voice and video QA, planned 6 slots and printed `Projects: 2 | Slots: 6 | Mock uploads: 2`; both mock uploads were recorded as private.
