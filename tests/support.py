"""Synthetic configuration and state shared by unittest cases."""

from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from unittest import TestCase

from media_pipeline.config import load_config
from media_pipeline.store import Store

NOW = datetime(2030, 1, 15, 9, 15, tzinfo=UTC)
STORY = {"seo": {"title": "Tiny clouds"}, "scenes": [{"text": "Warm air climbs above the table."}]}


class StoreTestCase(TestCase):
    def setUp(self):
        scratch = self.enterContext(TemporaryDirectory(dir="."))
        self.cfg = load_config()
        self.cfg["publishing"]["timezone"] = "UTC"
        self.store = Store(scratch)
