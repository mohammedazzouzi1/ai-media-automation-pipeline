"""Run resumable production stages under an interprocess lock."""

import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import timedelta

from .stages import STAGES, NeedsReview, StageSkipped, artifact_manifest, checkpoint_valid
from .store import timestamp
from .windows import can_start, time_zone, utc_time


@contextmanager
def run_lock(directory, name="pipeline", timeout=0):
    """Acquire a SQLite writer lock. Process death releases the lock even if its PID is reused."""
    with closing(sqlite3.connect(directory / f"{name}.lock.sqlite3", timeout=timeout)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            yield False
            return
        marker = directory / f"{name}.pid"
        try:
            marker.write_text(str(os.getpid()), encoding="ascii")
            yield True
        finally:
            try:
                marker.unlink(missing_ok=True)
            finally:
                conn.rollback()


class Scheduler:
    def __init__(self, store, config, handlers, *, clock=utc_time, sleep=time.sleep):
        if set(handlers) != set(STAGES):
            raise ValueError("Provide one handler for every stage")
        self.store, self.config, self.handlers = store, config, handlers
        self.clock, self.sleep = clock, sleep

    def run(self):
        settings = self.config["autonomy"]
        if not settings["auto_produce"] or not can_start("production", self.clock(), self.config):
            return {}
        with run_lock(self.store.directory) as acquired:
            if not acquired:
                return {}
            zone = time_zone(self.config["publishing"]["timezone"])
            horizon = self.clock().astimezone(zone).date() + timedelta(days=settings["produce_days_ahead"])
            self._invalidate_drifted_ready_jobs()
            with self.store.connect() as conn:
                pending = [row[0] for row in conn.execute("""
                    SELECT j.slug FROM jobs j JOIN projects p USING (slug)
                    WHERE j.status IN ('pending', 'running', 'failed', 'skipped')
                      AND (p.due_day IS NULL OR p.due_day <= ?)
                    ORDER BY p.due_day IS NULL, p.due_day, j.updated_at, j.slug LIMIT ?
                    """, (horizon.isoformat(), settings["max_productions_per_run"]))]
            results = {}
            for slug in pending:
                if not can_start("production", self.clock(), self.config):
                    break
                results[slug] = self._produce(self.store.project(slug))
            return results

    def _invalidate_drifted_ready_jobs(self):
        """Re-open ready (not yet uploaded) jobs if any upstream stage checkpoint has drifted."""
        with self.store.connect() as conn:
            ready_slugs = [row[0] for row in conn.execute("SELECT slug FROM jobs WHERE status='ready'")]
        for slug in ready_slugs:
            project = self.store.project(slug)
            with self.store.connect() as conn:
                completed = dict(conn.execute("SELECT name, artifacts FROM stages WHERE slug=?", (slug,)))
            if any(stage not in completed or not checkpoint_valid(project, completed[stage]) for stage in STAGES):
                self._job(slug, STAGES[0], "pending", "Upstream checkpoint changed")

    def _produce(self, project):
        settings = self.config["autonomy"]
        attempts = self.store.job(project.slug)["attempts"]
        with self.store.connect() as conn:
            completed = dict(conn.execute("SELECT name, artifacts FROM stages WHERE slug=?", (project.slug,)))
        for index, stage in enumerate(STAGES):
            if stage in completed and checkpoint_valid(project, completed[stage]):
                continue
            if not can_start("production", self.clock(), self.config):
                return self._job(project.slug, stage, "pending", "Operating window closed")
            with self.store.connect(write=True) as conn:
                conn.executemany("DELETE FROM stages WHERE slug=? AND name=?",
                                 [(project.slug, name) for name in STAGES[index:]])
            completed.clear()
            for retry in range(max(1, settings["stage_retries"])):
                if not can_start("production", self.clock(), self.config):
                    return self._job(project.slug, stage, "pending", "Operating window closed")
                if attempts >= settings["max_total_attempts"]:
                    return self._job(project.slug, stage, "attention", "Attempt limit reached")
                self._job(project.slug, stage, "running")
                try:
                    manifest = artifact_manifest(project, self.handlers[stage](project))
                except NeedsReview as error:
                    return self._job(project.slug, stage, "needs_review", str(error))
                except StageSkipped as error:
                    return self._job(project.slug, stage, "skipped", str(error))
                except Exception as error:
                    attempts += 1
                    status = "attention" if attempts >= settings["max_total_attempts"] else "failed"
                    self._job(project.slug, stage, status, f"{type(error).__name__}: {error}", increment=1)
                    if status == "attention" or retry + 1 >= max(1, settings["stage_retries"]):
                        return status
                    self.sleep(min(120, 10 * 3 ** retry))
                else:
                    with self.store.connect(write=True) as conn:
                        conn.execute("INSERT INTO stages VALUES (?, ?, ?)", (project.slug, stage, manifest))
                    break
        return self._job(project.slug, STAGES[-1], "ready")

    def _job(self, slug, stage, status, error=None, increment=0):
        with self.store.connect(write=True) as conn:
            conn.execute("""
                UPDATE jobs SET stage=?, status=?, last_error=?, attempts=attempts+?, updated_at=?
                WHERE slug=?
                """, (stage, status, error, increment, timestamp(self.clock()), slug))
        return status
