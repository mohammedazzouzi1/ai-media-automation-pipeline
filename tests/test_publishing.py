"""Ready-only assignment, missed-slot recovery, quotas and safety."""

from datetime import timedelta
from unittest.mock import patch

from media_pipeline.publishing.base import QuotaExceeded
from media_pipeline.publishing.mock import MockPublisher
from media_pipeline.publishing.planner import PublicationPlanner
from media_pipeline.scheduler import Scheduler
from media_pipeline.stages import STAGES

from .support import NOW, STORY, StoreTestCase


class PublisherTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.publisher = MockPublisher(self.store.directory, self.cfg)
        self.video = self.store.directory / "fixture.mp4"
        self.video.write_bytes(b"synthetic asset")

    def upload(self, slug="example-project", **options):
        return self.publisher.upload(slug, self.video, **({"now": NOW} | options))

    def test_private_default_and_idempotency(self):
        receipt = self.upload()
        self.assertEqual(receipt.privacy, "private")
        self.assertIsNone(receipt.publish_at)
        self.assertEqual(self.upload(), receipt)
        self.assertEqual(self.publisher.lookup(receipt.slug), receipt)

    def test_public_wrong_destination_and_scheduling_refused(self):
        for options in ({"privacy": "public"}, {"channel_id": "other-channel"},
                        {"publish_at": NOW + timedelta(hours=1)}):
            with self.subTest(options=options), self.assertRaises(PermissionError):
                self.upload(**options)
        self.assertFalse(self.publisher.path.exists())

    def test_public_and_scheduled_privacy_flags(self):
        self.cfg["safety"].update(allow_public=True, allow_scheduled_public=True)
        self.assertEqual(self.upload(privacy="public").privacy, "public")
        planned = NOW + timedelta(hours=1)
        receipt = self.upload("example-scheduled", publish_at=planned)
        self.assertEqual((receipt.privacy, receipt.publish_at), ("private", planned))
        with self.assertRaises(ValueError):
            self.upload("example-scheduled", publish_at=planned + timedelta(hours=1))
        with self.assertRaises(ValueError):
            self.upload("example-expired", publish_at=NOW)

    def test_quota_is_reset_at_configured_midnight(self):
        self.cfg["publishing"]["max_uploads_per_quota_day"] = 1
        receipt = self.upload(now=NOW.replace(hour=23, minute=59))
        with self.assertRaises(QuotaExceeded):
            self.upload("example-next", now=receipt.uploaded_at)
        next_midnight = (NOW + timedelta(days=1)).replace(hour=0, minute=0)
        self.assertEqual(self.upload("example-next", now=next_midnight).uploaded_at, next_midnight)

    def test_empty_video_refused(self):
        self.video.write_bytes(b"")
        with self.assertRaises(ValueError):
            self.upload()


class PlannerTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.cfg["autonomy"]["auto_upload_private"] = True
        self.planner = PublicationPlanner(self.store, self.cfg)

    def produce(self, *slugs):
        for slug in slugs:
            self.store.add_project(slug, STORY)

        def render(project):
            (project.directory / "video.mp4").write_bytes(b"synthetic video")
            return ("video.mp4",)

        def qa(project):
            (project.directory / "qa.json").write_text('{"ok": true}', encoding="utf-8")
            return ("qa.json",)

        handlers = dict.fromkeys(STAGES, lambda project: ())
        handlers.update(render=render, qa=qa)
        Scheduler(self.store, self.cfg, handlers, clock=lambda: NOW).run()

    def slot_rows(self):
        with self.store.connect() as conn:
            return conn.execute("SELECT * FROM slots ORDER BY utc").fetchall()

    def test_assign_ready_projects_only_and_never_duplicate(self):
        self.produce("example-one", "example-two")
        self.store.add_project("example-pending", STORY)
        result = self.planner.dispatch(NOW)
        self.assertEqual(result["uploaded"], ["example-one", "example-two"])
        self.assertEqual(len({slot_id for _, slot_id in result["assigned"]}), 2)
        self.assertEqual(self.planner.dispatch(NOW)["assigned"], [])
        self.assertEqual(self.planner.uploads_this_quota_day(NOW), 2)
        self.assertEqual(self.planner.uploads_this_quota_day(NOW + timedelta(days=1)), 0)
        self.assertEqual(self.store.job("example-pending")["status"], "pending")
        self.assertEqual(self.slot_rows()[0]["status"], "private_planned")
        self.assertIsNone(self.planner.publisher.lookup("example-one").publish_at)

    def test_missed_slot_reassigned_with_lead_time(self):
        self.produce("example-one")
        self.cfg["autonomy"]["auto_upload_private"] = False
        old = self.planner.dispatch(NOW)["assigned"][0][1]
        later = NOW + timedelta(minutes=2)
        updated = self.planner.dispatch(later)
        self.assertIn(old, updated["closed"])
        self.assertNotEqual(updated["assigned"][0][1], old)
        self.assertEqual(self.slot_rows()[0]["status"], "missed")

    def test_window_and_quota_deferral(self):
        self.produce("example-one", "example-two")
        self.cfg["publishing"]["max_uploads_per_quota_day"] = 1
        self.cfg["pc"]["windows"] = [["09:30", "17:00"]]
        self.assertEqual(self.planner.dispatch(NOW)["uploaded"], [])
        self.assertEqual(self.planner.dispatch(NOW.replace(minute=30))["uploaded"], ["example-two"])
        self.assertEqual(self.planner.dispatch(NOW + timedelta(days=1, minutes=15))["uploaded"], ["example-one"])

    def test_changed_video_is_parked(self):
        self.produce("example-one")
        project = self.store.project("example-one")
        (project.directory / "video.mp4").write_bytes(b"changed")
        self.assertEqual(self.planner.dispatch(NOW)["uploaded"], [])
        self.assertEqual(self.store.job(project.slug)["status"], "needs_review")

    def test_recovery_precedes_slot_expiry_and_cap(self):
        self.produce("example-one")
        with patch.object(self.planner, "_record", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.planner.dispatch(NOW)
        self.cfg["publishing"]["max_uploads_per_quota_day"] = 0
        recovered = self.planner.dispatch(NOW + timedelta(hours=5))
        self.assertEqual(recovered["uploaded"], ["example-one"])
        self.assertEqual(self.slot_rows()[0]["status"], "private_planned")
        self.assertEqual(self.planner.uploads_this_quota_day(NOW), 1)

    def test_metadata_mismatch_is_not_adopted(self):
        self.produce("example-one")
        self.cfg["autonomy"]["auto_upload_private"] = False
        self.planner.dispatch(NOW)
        self.cfg["safety"]["allow_public"] = True
        project = self.store.project("example-one")
        self.planner.publisher.upload(project.slug, project.directory / "video.mp4", now=NOW, privacy="public")
        self.cfg["autonomy"]["auto_upload_private"] = True
        result = self.planner.dispatch(NOW)
        self.assertEqual(result["uploaded"], [])
        self.assertEqual(self.store.job(project.slug)["status"], "needs_review")

    def test_default_config_disables_auto_upload_and_skips_publisher_lookup(self):
        from media_pipeline.config import load_config
        self.assertFalse(load_config()["autonomy"]["auto_upload_private"])
        self.produce("example-one")
        self.cfg["autonomy"]["auto_upload_private"] = False
        with patch.object(self.planner.publisher, "lookup", side_effect=AssertionError("lookup should not run")) as lookup:
            result = self.planner.dispatch(NOW)
            self.assertEqual(result["uploaded"], [])
            # Even with an assigned slot, lookup must not be called while uploads are disabled.
            result2 = self.planner.dispatch(NOW)
            self.assertEqual(result2["uploaded"], [])
            lookup.assert_not_called()

    def test_empty_or_failed_qa_manifest_is_parked(self):
        self.produce("example-one", "example-two")
        # Tamper example-one to have an empty QA manifest.
        with self.store.connect(write=True) as conn:
            conn.execute("UPDATE stages SET artifacts='{}' WHERE slug='example-one' AND name='qa'")
        # Tamper example-two to have a failing QA report whose digest still matches its manifest.
        p2 = self.store.project("example-two")
        (p2.directory / "qa.json").write_text('{"ok": false}', encoding="utf-8")
        from media_pipeline.stages import artifact_manifest
        with self.store.connect(write=True) as conn:
            conn.execute("UPDATE stages SET artifacts=? WHERE slug='example-two' AND name='qa'",
                         (artifact_manifest(p2, ("qa.json",)),))
        result = self.planner.dispatch(NOW)
        self.assertEqual(result["uploaded"], [])
        self.assertEqual(self.store.job("example-one")["status"], "needs_review")
        self.assertEqual(self.store.job("example-two")["status"], "needs_review")

    def test_horizon_extends_for_ready_backlog(self):
        self.cfg["publishing"]["plan_days_ahead"] = 0
        self.cfg["autonomy"]["auto_upload_private"] = False
        self.produce("example-one", "example-two", "example-three")
        result = self.planner.dispatch(NOW)
        self.assertEqual(len(result["assigned"]), 3)
        self.assertEqual(len(self.slot_rows()), 4)
