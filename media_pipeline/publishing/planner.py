"""Assign QA-passed projects to slots and dispatch authorized private uploads."""

import json
from datetime import datetime, timedelta

from ..scheduler import run_lock
from ..slots import SlotPlanner
from ..stages import assert_regular_subpath, checkpoint_valid
from ..store import timestamp
from ..windows import can_start, time_zone, utc_time
from .base import Publisher, QuotaExceeded
from .mock import MockPublisher


class PublicationPlanner:
    def __init__(self, store, config, publisher: Publisher | None = None, *, clock=utc_time):
        self.store, self.config, self.clock = store, config, clock
        self.settings = config["publishing"]
        self.safety = config["safety"]
        self.slots = SlotPlanner(store, config)
        self.quota_zone = time_zone(self.settings.get("quota_timezone", "UTC"))
        self.publisher = MockPublisher(store.directory, config) if publisher is None else publisher

    def uploads_this_quota_day(self, now):
        day = utc_time(now).astimezone(self.quota_zone).date()
        with self.store.connect() as conn:
            return sum(datetime.fromisoformat(row[0]).astimezone(self.quota_zone).date() == day
                       for row in conn.execute("SELECT uploaded_at FROM uploads"))

    def dispatch(self, now=None):
        fixed = utc_time(now) if now is not None else None
        clock = self.clock if fixed is None else lambda: fixed
        result = {"closed": [], "assigned": [], "uploaded": [], "issues": [], "locked": False}
        with run_lock(self.store.directory) as acquired:
            if not acquired:
                result["locked"] = True
                return result
            instant = utc_time(clock())
            uploads_enabled = bool(self.config["autonomy"]["auto_upload_private"])
            if uploads_enabled and can_start("upload", instant, self.config):
                self._recover(result)
            cutoff = timestamp(instant + timedelta(minutes=self.settings["lead_minutes"]))
            self.slots.plan(now=instant)
            result["closed"] = self._close(cutoff)
            result["assigned"] = self._assign(instant, cutoff)
            if uploads_enabled:
                self._upload(clock, result)
        return result

    def _assigned(self):
        with self.store.connect() as conn:
            return conn.execute("""
                SELECT slots.* FROM slots JOIN jobs USING (slug)
                WHERE slots.status='assigned' AND jobs.status='ready' ORDER BY utc
                """).fetchall()

    def _publish_at(self, slot):
        return datetime.fromisoformat(slot["utc"]) if self.safety["allow_scheduled_public"] else None

    def _record(self, slot, receipt, result):
        expected = (slot["slug"], self.safety["only_upload_to_channel_id"], "private", self._publish_at(slot))
        actual = (receipt.slug, receipt.channel_id, receipt.privacy, receipt.publish_at)
        if actual != expected:
            self._park(slot, result, "Upload metadata mismatch")
            return
        status = "scheduled" if receipt.publish_at is not None else "private_planned"
        with self.store.connect(write=True) as conn:
            conn.execute("INSERT INTO uploads VALUES (?, ?, ?, ?, ?)",
                         (receipt.slug, slot["id"], receipt.upload_id, timestamp(receipt.uploaded_at), receipt.privacy))
            conn.execute("UPDATE slots SET status=? WHERE id=?", (status, slot["id"]))
            conn.execute("UPDATE jobs SET status='uploaded', updated_at=? WHERE slug=?",
                         (timestamp(receipt.uploaded_at), receipt.slug))
        result["uploaded"].append(receipt.slug)

    def _park(self, slot, result, reason):
        with self.store.connect(write=True) as conn:
            conn.execute("UPDATE slots SET status='attention' WHERE id=?", (slot["id"],))
            conn.execute("UPDATE jobs SET status='needs_review', last_error=? WHERE slug=?", (reason, slot["slug"]))
        result["issues"].append((slot["slug"], reason))

    def _recover(self, result):
        for slot in self._assigned():
            receipt = self.publisher.lookup(slot["slug"])
            if receipt is not None:
                self._record(slot, receipt, result)

    def _close(self, cutoff):
        with self.store.connect(write=True) as conn:
            rows = conn.execute(
                "SELECT id FROM slots WHERE status IN ('open', 'assigned') AND utc < ? ORDER BY utc", (cutoff,)
            ).fetchall()
            conn.execute("""
                UPDATE slots SET status=CASE status WHEN 'open' THEN 'shortfall' ELSE 'missed' END,
                    slug=NULL WHERE status IN ('open', 'assigned') AND utc < ?
                """, (cutoff,))
        return [row["id"] for row in rows]

    def _assign(self, now, cutoff):
        with self.store.connect() as conn:
            ready = conn.execute("""
                SELECT slug FROM jobs WHERE status='ready'
                AND NOT EXISTS (SELECT 1 FROM slots WHERE slots.slug=jobs.slug)
                AND NOT EXISTS (SELECT 1 FROM uploads WHERE uploads.slug=jobs.slug)
                ORDER BY updated_at, slug
                """).fetchall()
            available = conn.execute("SELECT COUNT(*) FROM slots WHERE status='open' AND utc>=?", (cutoff,)).fetchone()[0]
        if len(ready) > available:
            extra_days = (len(ready) - available + self.slots.count - 1) // self.slots.count
            day = now.astimezone(self.slots.zone).date()
            with self.store.connect() as conn:
                latest = conn.execute("SELECT MAX(day) FROM slots").fetchone()[0]
            horizon = (datetime.fromisoformat(latest).date() - day).days if latest else 0
            self.slots.plan(days=horizon + extra_days, now=now)
        with self.store.connect(write=True) as conn:
            open_slots = conn.execute("SELECT id FROM slots WHERE status='open' AND utc>=? ORDER BY utc", (cutoff,))
            assigned = [(row["slug"], slot["id"]) for row, slot in zip(ready, open_slots)]
            conn.executemany("UPDATE slots SET slug=?, status='assigned' WHERE id=?", assigned)
        return assigned

    @staticmethod
    def _qa_report_passed(report):
        if not isinstance(report, dict):
            return False
        if report.get("ok") is True:
            return True
        voice = report.get("voice")
        video = report.get("video")
        return isinstance(voice, dict) and isinstance(video, dict) and voice.get("ok") is True and video.get("ok") is True

    def _video_ready(self, project):
        with self.store.connect() as conn:
            marks = dict(conn.execute("SELECT name, artifacts FROM stages WHERE slug=?", (project.slug,)))
        if "render" not in marks or "qa" not in marks:
            return False
        try:
            render_manifest = json.loads(marks["render"])
            qa_manifest = json.loads(marks["qa"])
        except (TypeError, ValueError):
            return False
        if not isinstance(render_manifest, dict) or "video.mp4" not in render_manifest:
            return False
        if not isinstance(qa_manifest, dict) or not qa_manifest:
            return False
        if not all(checkpoint_valid(project, marks[stage]) for stage in ("render", "qa")):
            return False
        json_reports = [name for name in qa_manifest if name.lower().endswith(".json")]
        if not json_reports:
            return False
        for rel in json_reports:
            try:
                report_path = assert_regular_subpath(project.directory, project.directory.joinpath(rel).relative_to(project.directory))
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            if not self._qa_report_passed(report):
                return False
        return True

    def _upload(self, clock, result):
        for slot in self._assigned():
            now = utc_time(clock())
            if not can_start("upload", now, self.config):
                break
            if slot["utc"] < timestamp(now + timedelta(minutes=self.settings["lead_minutes"])):
                continue
            if self.uploads_this_quota_day(now) >= self.settings["max_uploads_per_quota_day"]:
                break
            project = self.store.project(slot["slug"])
            if not self._video_ready(project):
                self._park(slot, result, "Video or QA checkpoint is missing or changed")
                continue
            try:
                receipt = self.publisher.upload(
                    project.slug, project.directory / "video.mp4", now=now, privacy="private",
                    publish_at=self._publish_at(slot), channel_id=self.safety["only_upload_to_channel_id"],
                )
            except QuotaExceeded:
                break
            except Exception as error:
                result["issues"].append((project.slug, type(error).__name__))
                continue
            self._record(slot, receipt, result)
