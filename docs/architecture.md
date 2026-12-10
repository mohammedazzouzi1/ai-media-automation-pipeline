# System Architecture

This document describes the internal design of `media_pipeline`: component responsibilities, end-to-end data flow,
SQLite and filesystem state, and failure recovery semantics.

## 1. Design Goals

- **Local-first durability:** All project definitions, stage checkpoints, slot plans, and upload records live in a single
  SQLite database (`pipeline.sqlite3`) and deterministic per-project directories, requiring no external broker or server.
- **Idempotency and crash safety:** Interrupted production runs resume from the last valid SHA-256 checkpoint, and
  interrupted uploads reconcile against the `Publisher` before closing missed slots or re-dispatching.
- **Strict boundary enforcement:** Operating windows, minimum remaining time, channel allowlists, private-by-default
  upload flags, and daily quota caps are enforced in code rather than assumed by callers.
- **Pluggable external edges:** Voice synthesis (`VoiceGenerator`), transcription (`Transcriber`), and publishing
  (`Publisher`) are typed `Protocol` boundaries with offline implementations in the public edition.

## 2. Components

| Component | Module(s) | Key Symbols & Responsibilities |
|---|---|---|
| Configuration | `media_pipeline/config.py` | `load_config(path=None)` loads `config/pipeline.example.json` or an explicit JSON file. |
| State store | `media_pipeline/store.py` | `Store`, `Project`, `SCHEMA`, `timestamp()`. Manages SQLite connections (`PRAGMA foreign_keys=ON`, `BEGIN IMMEDIATE` for writes), validates slug format (`[a-z0-9]+(?:-[a-z0-9]+)*`), prevents mutating a registered story under an existing slug, and provisions `projects/<slug>/`. |
| Operating windows | `media_pipeline/windows.py` | `time_zone()`, `utc_time()`, `local_to_utc()`, `windows_between()`, `minutes_left()`, `in_window()`, `can_start()`, `next_start()`. Evaluates local wall-clock intervals (including overnight windows where `closing < opening`) and ensures enough time remains (`min_minutes_left`) before starting production or upload work. |
| Stage contracts | `media_pipeline/stages.py` | `STAGES = ("lint", "voice", "audio", "render", "qa", "queue_upload")`, `NeedsReview`, `StageSkipped`, `file_digest()`, `artifact_manifest()`, `checkpoint_valid()`. Enforces relative, non-empty stage outputs and verifies SHA-256 digests. |
| Production scheduler | `media_pipeline/scheduler.py` | `run_lock()`, `Scheduler`. Acquires an exclusive SQLite lock file, selects eligible jobs within `produce_days_ahead`, verifies or invalidates stage manifests, executes handlers with exponential backoff, and updates `jobs` and `stages`. |
| Audio synthesis & mixing | `media_pipeline/audio/synths.py`, `stems.py`, `mix.py` | Synthesizes 48 kHz mono cues (`STYLES`: `groove`, `aqua`, `baroque`, `mech`, `modal`, `synthwave`; `drone`, `effect`), arranges music/SFX stems from beat and word timings (`build_stems`), and mixes stems using gated voice RMS (`gated_rms`, `mix`, `read_wave`, `write_wave`). |
| Editorial & media QA | `media_pipeline/quality/` (`lint.py`, `text.py`, `variety.py`, `voice_qa.py`, `video_qa.py`) | `lint()` validates schema, title, motions (`MOTIONS`), cue indices, and word bounds; `text.py` normalizes Unicode diacritics and Arabic/Persian digits; `variety.check()` compares recent projects via 3-gram Jaccard thresholds; `check_voice()` computes word recall via `Transcriber`; `check_video()` inspects resolution, duration, `blackdetect`, `freezedetect`, and `ebur128` LUFS via FFprobe/FFmpeg. |
| Slot planner & learner | `media_pipeline/slots.py` | `Observation`, `SlotPlanner`. Plans `per_day` slots per local day while preserving `min_gap_hours` across day boundaries. Chooses windows using `initial_slots`, then least-used rotation until `min_obs_per_window` is met, then UCB1 (`mean + sqrt(2 * ln(max(2, total)) / count)`). Ingests earliest eligible view snapshots (`observed_at >= published_at + measure_after_hours`) normalized by the same-day upper median. |
| Publishing & planner | `media_pipeline/publishing/` (`base.py`, `mock.py`, `planner.py`) | `Publisher`, `Upload`, `QuotaExceeded`, `MockPublisher`, `PublicationPlanner`. Reconciles assigned slots, expires missed/open slots inside `lead_minutes`, assigns `ready` jobs (extending the planning horizon if needed), verifies `render` and `qa` SHA-256 digests, and records uploads atomically. |
| Public demo | `media_pipeline/demo.py` | `VoiceGenerator`, `MockVoice`, `main()`. Wires all modules together on two synthetic 3-second projects using FFmpeg `testsrc2` and `MockPublisher`. |

## 3. Data Flow

```mermaid
flowchart TD
    Story[Story JSON + slug] -->|Store.add_project| DB[(pipeline.sqlite3<br/>projects + jobs: pending)]
    DB -->|Scheduler.run| Check{can_start production<br/>& run_lock?}
    Check -->|No| Stop[Return without changes]
    Check -->|Yes| Stages[lint → voice → audio → render → qa → queue_upload]
    Stages -->|Each stage| Digest[Compute SHA-256 manifest<br/>Commit to stages table]
    Digest -->|All 6 complete| Ready[jobs.status = ready]

    Ready -->|PublicationPlanner.dispatch| Rec[_recover: lookup existing uploads]
    Rec --> Plan[SlotPlanner.plan + close past lead_minutes]
    Plan --> Assign[Assign ready jobs to open slots]
    Assign --> Gate{can_start upload<br/>& quota available<br/>& render/qa digests valid?}
    Gate -->|Yes| Upload[Publisher.upload private]
    Upload --> Record[Insert uploads + mark slot/job uploaded]
    Gate -->|Tampered digest| Park[slot: attention, job: needs_review]

    Obs[Timestamped view snapshots] -->|SlotPlanner.learn| Scores[Normalize by daily upper median<br/>Update slot_results]
    Scores -->|Next SlotPlanner.plan| Assign
```

### Phase 1: Registration and Stage Execution

1. `Store.add_project(slug, story, due_day)` canonicalizes `story` JSON (`sort_keys=True`) and inserts a `projects`
   row plus a `pending` `jobs` row. Re-registering the identical story is a no-op; changing the story under the same
   slug raises `ValueError`.
2. `Scheduler.run()` verifies `autonomy.auto_produce` and `windows.can_start("production", ...)`, acquires `run_lock`,
   and queries up to `max_productions_per_run` jobs in `('pending', 'running', 'failed', 'skipped')` whose `due_day` is
   `NULL` or within `produce_days_ahead`, ordered by `due_day IS NULL, due_day, updated_at, slug`.
3. For each selected project, `_produce()` iterates through `STAGES` in order:
   - `lint`: validates story structure and checks recent `ready`/`uploaded` projects for n-gram similarity.
   - `voice`: writes `voice.wav` and `timing.json` (duration, scene beat starts, per-scene word starts).
   - `audio`: synthesizes `music.wav` and `effects.wav` (`build_stems`) and writes level-locked `mix.wav` (`mix`).
   - `render`: renders `video.mp4` (in `demo.py`, a 3-second FFmpeg `testsrc2` stream with `loudnorm`).
   - `qa`: runs `check_voice` and `check_video`, writing `qa.json`.
   - `queue_upload`: terminal stage marker before setting `jobs.status = 'ready'`.

### Phase 2: Artifact Checkpoints

After each stage handler returns relative file paths, `artifact_manifest()` verifies that every path is relative
(no `..` segments), exists as a non-empty file inside `project.directory`, and records its SHA-256 hex digest in the
`stages` table. On any subsequent run, `checkpoint_valid()` re-hashes those files. As soon as a stage is missing or its
digest no longer matches, `Scheduler._produce()` deletes the `stages` rows for that stage and all later stages so
downstream artifacts are rebuilt consistently.

### Phase 3: Slot Planning and Upload Dispatch

`PublicationPlanner.dispatch()` acquires `run_lock` and runs five steps in order:

1. `_recover()`: checks every slot in `assigned` (joined to `ready` jobs) against `publisher.lookup(slug)` so an
   upload that succeeded right before a crash is recorded before slots expire or quota checks run.
2. `SlotPlanner.plan()`: populates `per_day` slots for today through `today + plan_days_ahead` without altering days
   already present in `slots`.
3. `_close(cutoff)`: marks `open` slots before `now + lead_minutes` as `shortfall` and `assigned` slots before the
   cutoff as `missed` (clearing `slots.slug` so missed jobs become eligible for reassignment).
4. `_assign(now, cutoff)`: finds `ready` jobs that have neither an active slot nor an upload row, extends `SlotPlanner`
   by extra days if ready jobs exceed open future slots, and assigns jobs in `(updated_at, slug)` order.
5. `_upload()` (when `autonomy.auto_upload_private` is true): checks `can_start("upload", ...)`, lead-time cutoff, and
   `max_uploads_per_quota_day`, re-verifies both `render` (`video.mp4`) and `qa` SHA-256 digests (`_video_ready`), calls
   `publisher.upload(..., privacy="private")`, and inserts the receipt into `uploads`.

### Phase 4: Slot Learning

`SlotPlanner.learn(observations, now)` sorts incoming `Observation` records by `observed_at`, ignores unknown windows,
negative view counts, future observations (`observed_at > now`), and early snapshots
(`observed_at < published_at + measure_after_hours`), and uses `INSERT OR IGNORE INTO slot_results` so each `upload_id`
is scored once using its earliest eligible snapshot. For each affected local publication day, `score` is updated to
`views / upper_median(views)` (with a floor divisor of `1` if the median is `0`).

## 4. State Model

### SQLite Schema (`pipeline.sqlite3`)

- `projects(slug PRIMARY KEY, story, due_day)`: immutable story JSON and optional ISO due date.
- `jobs(slug PRIMARY KEY, stage, status, attempts, last_error, updated_at)`: current execution state.
  - `status` values: `pending`, `running`, `failed`, `skipped`, `needs_review`, `attention`, `ready`, `uploaded`.
- `stages(slug, name, artifacts, PRIMARY KEY(slug, name))`: JSON map of `{relative_path: sha256_hex}` per stage.
- `slots(id PRIMARY KEY, day, position, window, utc UNIQUE, reason, status, slug UNIQUE)`: planned publication slots.
  - `status` values: `open`, `assigned`, `private_planned`, `scheduled`, `shortfall`, `missed`, `attention`.
- `uploads(slug PRIMARY KEY, slot_id UNIQUE, upload_id UNIQUE, uploaded_at, privacy)`: committed upload receipts.
- `slot_results(upload_id PRIMARY KEY, day, window, views, score)`: measured performance inputs for rotation and UCB1.

### Data Directory Layout

```text
<data_dir>/
├── pipeline.sqlite3               # Canonical SQLite state
├── pipeline.lock.sqlite3          # Interprocess writer lock database
├── pipeline.pid                   # Active lock holder PID (diagnostic marker)
├── mock-publisher.lock.sqlite3    # Lock protecting uploads.json updates
├── uploads.json                   # MockPublisher atomic JSON ledger
└── projects/
    └── <slug>/
        ├── story.json
        ├── voice.wav
        ├── timing.json
        ├── music.wav
        ├── effects.wav
        ├── mix.wav
        ├── video.mp4
        └── qa.json
```

## 5. Failure Handling & Recovery

- **Interprocess locking (`run_lock`):** Both `Scheduler.run()` and `PublicationPlanner.dispatch()` open
  `<name>.lock.sqlite3` and issue `BEGIN IMMEDIATE` with `timeout=0`. If another process holds the lock, SQLite
  returns `SQLITE_BUSY` and the caller returns cleanly without blocking. If a holder crashes, the OS closes the file
  descriptor and releases the SQLite lock automatically; the next holder overwrites any leftover `<name>.pid` marker
  regardless of PID reuse.
- **Content & QA rejections (`NeedsReview`):** Raised by `lint` or `qa` (e.g., invalid story bounds, high similarity,
  low word recall, black/frozen frames, wrong loudness). The job transitions immediately to `needs_review` with zero
  retry attempts consumed; no upload is queued.
- **Missing local capabilities (`StageSkipped`):** Raised when `ffmpeg` or `ffprobe` is unavailable. The job status is
  set to `skipped` without incrementing `attempts`, remaining eligible for subsequent runs once the dependency is
  available.
- **Transient exceptions:** Increment `attempts`, record `type(error).__name__: message`, and retry up to
  `autonomy.stage_retries` per run with exponential backoff `min(120, 10 * 3 ** retry)` seconds. Reaching
  `autonomy.max_total_attempts` moves the job to `attention` to halt automatic retries.
- **Tampered or mismatched uploads:** If `video.mp4` or `qa.json` fails SHA-256 verification at upload time, or if an
  existing `Publisher` receipt differs from `(slug, only_upload_to_channel_id, "private", publish_at)`,
  `PublicationPlanner._park()` marks the slot `attention` and the job `needs_review` rather than overwriting or
  re-uploading.
- **Quota & operating-window limits:** When `can_start("upload")` becomes false or `QuotaExceeded` /
  `max_uploads_per_quota_day` is reached, `_upload()` stops cleanly; assigned slots beyond `lead_minutes` remain intact
  or are reassigned on the next dispatch if their cutoff passes.
- **Atomic ledger persistence:** `MockPublisher` writes `uploads.json` via `NamedTemporaryFile` in the target directory,
  flushes and calls `os.fsync()`, and swaps it into place with `os.replace()` while holding `mock-publisher.lock.sqlite3`.
