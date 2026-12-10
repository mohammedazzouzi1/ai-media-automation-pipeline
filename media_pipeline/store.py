"""On-demand SQLite state and project storage."""

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .windows import utc_time

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    slug TEXT PRIMARY KEY, story TEXT NOT NULL, due_day TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    slug TEXT PRIMARY KEY REFERENCES projects(slug), stage TEXT, status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stages (
    slug TEXT NOT NULL REFERENCES projects(slug), name TEXT NOT NULL,
    artifacts TEXT NOT NULL, PRIMARY KEY (slug, name)
);
CREATE TABLE IF NOT EXISTS slots (
    id INTEGER PRIMARY KEY, day TEXT NOT NULL, position INTEGER NOT NULL,
    window TEXT NOT NULL, utc TEXT NOT NULL UNIQUE, reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', slug TEXT UNIQUE REFERENCES projects(slug),
    UNIQUE (day, position)
);
CREATE TABLE IF NOT EXISTS uploads (
    slug TEXT PRIMARY KEY REFERENCES projects(slug), slot_id INTEGER NOT NULL UNIQUE REFERENCES slots(id),
    upload_id TEXT NOT NULL UNIQUE, uploaded_at TEXT NOT NULL, privacy TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slot_results (
    upload_id TEXT PRIMARY KEY, day TEXT NOT NULL, window TEXT NOT NULL,
    views INTEGER NOT NULL, score REAL
);
"""


def timestamp(value=None):
    return utc_time(value).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class Project:
    slug: str
    story: dict
    directory: Path


class Store:
    def __init__(self, data_dir):
        self.directory = Path(data_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "pipeline.sqlite3"
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self, *, write=False):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                yield conn
        finally:
            conn.close()

    def add_project(self, slug, story, due_day=None):
        """Register a story once. Repeating the identical registration is safe."""
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ValueError("Use lowercase letters, digits and hyphens for a project slug")
        body = json.dumps(story, ensure_ascii=False, sort_keys=True)
        with self.connect(write=True) as conn:
            existing = conn.execute("SELECT story FROM projects WHERE slug=?", (slug,)).fetchone()
            if existing and existing["story"] != body:
                raise ValueError("Use a new slug for a revised story")
            conn.execute("INSERT OR IGNORE INTO projects VALUES (?, ?, ?)",
                         (slug, body, None if due_day is None else due_day.isoformat()))
            conn.execute("INSERT OR IGNORE INTO jobs (slug, status, updated_at) VALUES (?, 'pending', ?)",
                         (slug, timestamp()))
        return self.project(slug)

    def project(self, slug):
        with self.connect() as conn:
            row = conn.execute("SELECT story FROM projects WHERE slug=?", (slug,)).fetchone()
        if row is None:
            raise KeyError(slug)
        directory = self.directory / "projects" / slug
        directory.mkdir(parents=True, exist_ok=True)
        return Project(slug, json.loads(row["story"]), directory)

    def job(self, slug):
        with self.connect() as conn:
            return conn.execute("SELECT * FROM jobs WHERE slug=?", (slug,)).fetchone()
