"""Publisher contract for idempotent uploads and crash recovery."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol


class QuotaExceeded(Exception):
    """The current quota day has no upload capacity left."""


@dataclass(frozen=True)
class Upload:
    upload_id: str
    slug: str
    channel_id: str
    privacy: str
    uploaded_at: datetime
    publish_at: datetime | None = None


class Publisher(Protocol):
    def lookup(self, slug: str) -> Upload | None:
        """Return the upload previously stored under this project key."""

    def upload(self, slug: str, video: Path, *, now: datetime, privacy: str = "private",
               publish_at: datetime | None = None, channel_id: str | None = None) -> Upload:
        """Create an upload once per project key, with the requested safety constraints."""
