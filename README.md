<p align="center"><img src="docs/assets/banner.svg" alt="AI Media Automation Pipeline" width="100%"></p>

# AI Media Automation Pipeline

A local-first Python 3.12 pipeline for **checkpointed short-video production, procedural audio mixing, automated QA, and
adaptive slot planning**, backed by SQLite state, SHA-256 artifact verification, and private-first publishing safeguards.

![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Dependency](https://img.shields.io/badge/dependency-numpy-013243?logo=numpy&logoColor=white)
![Tests](https://img.shields.io/badge/tests-unittest-informational)
![Media](https://img.shields.io/badge/media-FFmpeg%20%2F%20FFprobe-007808)

## Overview

The pipeline coordinates short-video jobs from immutable story registration through six sequential stages
(`lint → voice → audio → render → qa → queue_upload`), running only inside configured local operating windows and
recording a SHA-256 manifest after every stage. If a run is interrupted or an upstream artifact changes, the next run
resumes cleanly from the first invalid stage without repeating sound checkpoints.

Once a project passes quality checks, the publication planner assigns it to a daily time slot selected by rotation and
upper-confidence-bound (UCB1) learning, re-verifies rendered media digests, and dispatches an idempotent private upload.
In this public edition, external services are isolated behind Python protocols and demonstrated offline using synthetic
stories, procedural audio, an FFmpeg `testsrc2` render, and local mock adapters.

## Core engineering features

| Feature | Module | What it does |
|---|---|---|
| Configuration loader | `media_pipeline/config.py` | Loads `config/pipeline.example.json` or an explicit JSON configuration file. |
| SQLite state store | `media_pipeline/store.py` | Creates the SQLite schema (`projects`, `jobs`, `stages`, `slots`, `uploads`, `slot_results`), enforces unique immutable slugs, and manages per-project directories. |
| Operating windows | `media_pipeline/windows.py` | Evaluates local operating windows (including overnight intervals), minimum remaining-time gates, and UTC/IANA time zone conversions. |
| Checkpointed stage scheduler | `media_pipeline/stages.py`, `media_pipeline/scheduler.py` | Acquires a SQLite writer lock (`run_lock`), runs stages in order, persists SHA-256 artifact manifests, invalidates downstream stages on drift, and manages retries, `NeedsReview`, and `StageSkipped`. |
| Procedural audio & mixing | `media_pipeline/audio/synths.py`, `media_pipeline/audio/stems.py`, `media_pipeline/audio/mix.py` | Synthesizes 48 kHz music across six styles, drama drones, and sound effects; places cues from scene and word timing; level-locks music and effects to gated voice RMS. |
| Story & variety QA | `media_pipeline/quality/lint.py`, `media_pipeline/quality/text.py`, `media_pipeline/quality/variety.py` | Checks story schema, titles, word counts, cue indices, and motion names; normalizes text; rejects overly similar recent hooks, scripts, titles, or opening visuals using n-gram Jaccard similarity. |
| Voice & video QA | `media_pipeline/quality/voice_qa.py`, `media_pipeline/quality/video_qa.py` | Computes word recall against a `Transcriber` interface (`MockTranscriber` included); verifies video dimensions, duration, black frames, frozen frames, and EBU R128 loudness via FFprobe/FFmpeg. |
| Adaptive slot planning | `media_pipeline/slots.py` | Plans daily slots respecting `per_day` and `min_gap_hours`, selects windows via initial seeds, least-used rotation, and UCB1, and scores uploads from earliest eligible view snapshots. |
| Safe publication planner | `media_pipeline/publishing/base.py`, `media_pipeline/publishing/mock.py`, `media_pipeline/publishing/planner.py` | Reconciles interrupted uploads, closes missed slots, extends horizons for backlogs, re-checks render/QA digests, enforces channel allowlists and quota caps, and atomically writes `uploads.json`. |
| Offline demonstration | `media_pipeline/demo.py` | Runs two synthetic projects end-to-end with `MockVoice`, `MockTranscriber`, FFmpeg `testsrc2` rendering, and `MockPublisher` (pausing cleanly at `render` if FFmpeg is absent). |

## Architecture

```mermaid
flowchart LR
    Config[config/pipeline.example.json<br/>config.py] --> Sched[scheduler.py<br/>run_lock + retries]
    Store[(store.py<br/>pipeline.sqlite3)] <--> Sched
    Win[windows.py<br/>operating windows] --> Sched
    Win --> Pub[publishing/planner.py<br/>PublicationPlanner]

    Sched --> Stages[stages.py<br/>lint → voice → audio → render → qa → queue_upload]
    Stages --> Quality[quality/<br/>lint · variety · voice_qa · video_qa]
    Stages --> Audio[audio/<br/>synths · stems · mix]
    Stages --> FFmpeg[FFmpeg / FFprobe<br/>testsrc2 render + EBU R128]
    Stages -->|SHA-256 manifests| Store

    Store <--> Pub
    Pub --> Slots[slots.py<br/>SlotPlanner + UCB1]
    Pub --> MockPub[publishing/mock.py<br/>MockPublisher]
    MockPub --> Ledger[(uploads.json<br/>atomic JSON ledger)]
```

### System workflow

```mermaid
sequenceDiagram
    participant Sch as Scheduler.run
    participant W as windows.can_start
    participant S as Store / SQLite
    participant H as Stage Handlers
    participant P as PublicationPlanner.dispatch
    participant M as Publisher (MockPublisher)

    Sch->>W: Check auto_produce & production window
    Sch->>S: Acquire run_lock (BEGIN IMMEDIATE)
    loop Pending/retryable projects up to max_productions_per_run
        Sch->>S: Verify stage SHA-256 manifests
        alt Missing or changed artifact
            Sch->>S: Delete downstream stage checkpoints
            Sch->>H: Execute stage handler with retry backoff
            H-->>Sch: Relative output paths (or NeedsReview / StageSkipped)
            Sch->>S: Commit SHA-256 manifest & job status
        end
    end
    P->>S: Acquire run_lock
    P->>M: _recover(): lookup assigned slots
    P->>S: Plan slots, close expired slots, assign ready projects
    loop Assigned slots within upload window & quota
        P->>S: Verify render & qa SHA-256 digests
        P->>M: upload(slug, video, privacy="private")
        M-->>P: Upload receipt
        P->>S: Record upload & mark slot/job uploaded
    end
```

More detail: [docs/architecture.md](docs/architecture.md).

## Technology stack

- **Python 3.12** standard library (`sqlite3`, `zoneinfo`, `hashlib`, `json`, `wave`, `subprocess`, `dataclasses`, `typing.Protocol`).
- **NumPy** (`requirements.txt`) for 48 kHz waveform synthesis, FFT filtering, and RMS-gated audio mixing.
- **FFmpeg & FFprobe** (`libx264`, `aac`, `loudnorm`, `freezedetect`, `blackdetect`, `ebur128`) for test-pattern video rendering and media QA.
- **`unittest`** and **GitHub Actions** ([.github/workflows/tests.yml](.github/workflows/tests.yml)) running on `ubuntu-latest`.

## Demonstration

The demo registers two synthetic projects (`example-project-one` and `example-project-two`), runs all six production stages using `MockVoice`, procedural audio, an FFmpeg 3-second `testsrc2` render, and `MockTranscriber`, then plans slots and records private mock uploads:

```powershell
python -m media_pipeline.demo --out demo-output
```

Output observed on Windows with Python 3.12 and FFmpeg installed:

```text
example-project-one: uploaded
example-project-two: uploaded
Projects: 2 | Slots: 6 | Mock uploads: 2
```

Artifacts written under `demo-output/` include `pipeline.sqlite3`, `uploads.json`, and per-project outputs (`story.json`, `voice.wav`, `timing.json`, `music.wav`, `effects.wav`, `mix.wav`, `video.mp4`, `qa.json`). If `ffmpeg` is unavailable, both projects pause at `render` (`skipped`); if `ffmpeg` is present while `ffprobe` is unavailable, rendering completes and the projects pause at `qa` (`skipped`). In either case `uploads.json` is left absent (`Mock uploads: 0`).

## Installation and quick start

```powershell
git clone https://github.com/mohammedazzouzi1/ai-media-automation-pipeline.git
cd ai-media-automation-pipeline
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m unittest discover -s tests -t .
python -m media_pipeline.demo --out demo-output
```

Ensure `ffmpeg` and `ffprobe` are available on `PATH` to exercise the `render` and `qa` stages.

## Configuration

[config/pipeline.example.json](config/pipeline.example.json) holds non-secret example defaults loaded by `media_pipeline.config.load_config(path=None)`:

- `video`: target dimensions (`1080x1920`), frame rate (`12`), duration bounds (`2`–`6` s for the demo), and target loudness (`-18` LUFS).
- `voice` & `whisper`: placeholder voice profile (`mock-tone`) and minimum word-recall threshold (`0.75`).
- `autonomy`: `auto_produce` (`true`), `auto_upload_private` (`false` by default; the offline demo explicitly enables it for `MockPublisher`), `produce_days_ahead`, `max_productions_per_run`, `stage_retries`, `max_total_attempts`, and reference `daily_time`.
- `pc`: local operating windows (`[["09:00", "17:00"]]`) and `min_minutes_left` thresholds (`production`, `upload`).
- `publishing`: `per_day`, `timezone`, `quota_timezone`, `min_gap_hours`, `lead_minutes`, `plan_days_ahead`, candidate `windows`, `initial_slots`, `measure_after_hours`, `min_obs_per_window`, and quota-day bounds.
- `safety`: `only_upload_to_channel_id` (`"demo-channel"`), `default_privacy` (`"private"`), `allow_public` (`false`), `allow_scheduled_public` (`false`), and `never_modify_or_delete_existing_videos` (`true`).

## Testing and quality assurance

```powershell
python -m unittest discover -s tests -t .
```

The test suite runs offline using temporary directories, mocked subprocess outputs for `video_qa` unit checks, and `MockVoice` / `MockTranscriber` / `MockPublisher`:

- `tests/test_audio_quality.py`: gated RMS mixing, peak caps, deterministic stems, all 6 music styles, story lint, variety Jaccard checks, voice recall, FFmpeg/FFprobe QA checks, and demo execution (both without FFmpeg and full end-to-end when FFmpeg is present).
- `tests/test_scheduler.py`: checkpoint resumption after interruption, downstream invalidation on artifact modification, `NeedsReview` handling, retry/attempt caps, `StageSkipped` recovery, `run_lock` exclusivity and stale PID cleanup, and operating-window / due-day filtering.
- `tests/test_windows_slots.py`: operating-window boundaries, overnight windows, IANA DST gap/fold handling, slot gap constraints, rotation-to-UCB1 progression, and observation snapshot deduplication.
- `tests/test_publishing.py`: channel allowlist and privacy guards, quota-day reset boundaries, ready-only assignment, missed-slot reassignment, backlog horizon extension, interrupted upload recovery, and tampered-video parking.

GitHub Actions ([.github/workflows/tests.yml](.github/workflows/tests.yml)) installs FFmpeg and NumPy and runs both the full `unittest` suite and `python -m media_pipeline.demo --out demo-output` on every push and pull request.

## Security considerations

- No credentials, tokens, `.env` files, or production databases are stored in the repository; example configuration files use placeholder values only.
- `MockPublisher` refuses uploads outside `only_upload_to_channel_id`, blocks `public` uploads unless `allow_public` is `true`, and blocks `publish_at` scheduling unless `allow_scheduled_public` is `true`.
- `PublicationPlanner` keeps `auto_upload_private` disabled in the default example configuration, avoids calling `Publisher.lookup` when uploads are disabled or outside the upload window, re-validates both `render` and non-empty passing `qa` SHA-256 manifests before dispatching an upload, and parks mismatches in `needs_review`.
- `artifact_manifest` and the demo reject absolute paths, `..` traversal segments, and symbolic links / Windows junctions.
- See [SECURITY.md](SECURITY.md) for vulnerability reporting and repository security policy.

## Limitations and roadmap

**Implemented:** everything listed in the Core engineering features table above.

**Current limitations:**

- External integrations (voice synthesis, speech-to-text transcription, full visual rendering, and platform upload APIs) are represented by protocol contracts and offline mock/test-pattern implementations.
- Coordination uses local SQLite files and a single-machine interprocess writer lock (`run_lock`).
- Full rendering and video QA require `ffmpeg` (`libx264` + `aac`) and `ffprobe` installed on `PATH`; if IANA time zone data is unavailable on the host, the demo falls back to `UTC`.

**Planned (not implemented):**

- Production voice synthesis adapter implementing `VoiceGenerator`.
- Speech-to-text transcription backend implementing `Transcriber` in place of `MockTranscriber`.
- Full scene-based video renderer replacing the FFmpeg `testsrc2` placeholder.
- External platform `Publisher` adapter, live analytics ingestion for `SlotPlanner.learn`, account monitoring, and report delivery.

## License

No license has been selected yet. All rights reserved until a license file is added.
