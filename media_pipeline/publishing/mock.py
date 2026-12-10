"""Offline Publisher implementation backed by an atomic JSON ledger."""

import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..scheduler import run_lock
from ..store import timestamp
from ..windows import time_zone, utc_time
from .base import QuotaExceeded, Upload


class MockPublisher:
    """Record upload metadata locally with no external service or credentials."""

    def __init__(self, directory, config):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "uploads.json"
        self.settings = config["publishing"]
        self.safety = config["safety"]
        self.zone = time_zone(self.settings.get("quota_timezone", "UTC"))

    def _read(self):
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    @staticmethod
    def _receipt(record):
        return Upload(**{
            **record,
            "uploaded_at": datetime.fromisoformat(record["uploaded_at"]),
            "publish_at": datetime.fromisoformat(record["publish_at"]) if record["publish_at"] else None,
        })

    def lookup(self, slug):
        record = self._read().get(slug)
        return self._receipt(record) if record else None

    def upload(self, slug, video, *, now, privacy=None, publish_at=None, channel_id=None):
        now = utc_time(now)
        channel_id = self.safety["only_upload_to_channel_id"] if channel_id is None else channel_id
        privacy = self.safety["default_privacy"] if privacy is None else privacy
        if channel_id != self.safety["only_upload_to_channel_id"]:
            raise PermissionError("Upload destination is outside the channel allowlist")
        if privacy not in {"private", "public"} or (privacy == "public" and not self.safety["allow_public"]):
            raise PermissionError("Upload privacy is not allowed")
        if publish_at is not None:
            publish_at = utc_time(publish_at)
            if privacy != "private" or not self.safety["allow_scheduled_public"]:
                raise PermissionError("Scheduled publication is disabled")

        with run_lock(self.directory, "mock-publisher", timeout=15) as acquired:
            if not acquired:
                raise TimeoutError("Mock publisher is busy")
            records = self._read()
            if slug in records:
                existing = self._receipt(records[slug])
                if (existing.privacy, existing.publish_at, existing.channel_id) != (privacy, publish_at, channel_id):
                    raise ValueError("An upload already exists with different metadata")
                return existing

            if publish_at is not None and publish_at <= now:
                raise ValueError("Scheduled publication must be in the future")
            video = Path(video)
            if not video.is_file() or video.stat().st_size == 0:
                raise ValueError("Upload requires a nonempty video")
            quota_day = now.astimezone(self.zone).date()
            count = sum(self._receipt(record).uploaded_at.astimezone(self.zone).date() == quota_day
                        for record in records.values())
            if count >= self.settings["max_uploads_per_quota_day"]:
                raise QuotaExceeded("Daily mock upload limit reached")

            receipt = Upload(f"mock-{len(records) + 1:04}", slug, channel_id, privacy, now, publish_at)
            records[slug] = {
                **asdict(receipt), "uploaded_at": timestamp(now),
                "publish_at": timestamp(publish_at) if publish_at is not None else None,
            }
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    json.dump(records, stream, indent=2, sort_keys=True)
                    stream.flush()
                    os.fsync(stream.fileno())
                except BaseException:
                    stream.close()
                    temporary.unlink(missing_ok=True)
                    raise
            try:
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return receipt
