"""Durable checkpoints, content failures and scheduler exclusivity."""

from datetime import timedelta

from media_pipeline.scheduler import Scheduler, run_lock
from media_pipeline.stages import STAGES, NeedsReview, StageSkipped

from .support import NOW, STORY, StoreTestCase


class Interrupted(BaseException):
    pass


class SchedulerTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.store.add_project("example-project", STORY)
        self.calls = []
        self.handlers = {stage: self.handler(stage) for stage in STAGES}

    def handler(self, stage, error=None):
        def run(project):
            self.calls.append(stage)
            if error:
                raise error
            name = stage + ".txt"
            (project.directory / name).write_text(stage, encoding="utf-8")
            return (name,)
        return run

    def run_scheduler(self, instant=NOW):
        scheduler = Scheduler(self.store, self.cfg, self.handlers, clock=lambda: instant,
                              sleep=lambda seconds: None)
        return scheduler.run()

    def test_resume_after_interruption(self):
        self.handlers["render"] = self.handler("render", Interrupted())
        with self.assertRaises(Interrupted):
            self.run_scheduler()
        self.assertEqual(self.store.job(self.project.slug)["status"], "running")
        self.handlers["render"] = self.handler("render")
        self.assertEqual(self.run_scheduler(), {self.project.slug: "ready"})
        self.assertEqual(self.calls, list(STAGES[:4]) + list(STAGES[3:]))
        self.assertEqual(self.run_scheduler(), {})

    def test_rebuilds_invalidated_checkpoint(self):
        self.handlers["render"] = self.handler("render", Interrupted())
        with self.assertRaises(Interrupted):
            self.run_scheduler()
        (self.project.directory / "voice.txt").write_text("changed", encoding="utf-8")
        self.calls.clear()
        self.handlers["render"] = self.handler("render")
        self.run_scheduler()
        self.assertEqual(self.calls, list(STAGES[1:]))

    def test_lint_failure_stops_job_for_review(self):
        self.handlers["lint"] = self.handler("lint", NeedsReview("Missing opening"))
        self.assertEqual(self.run_scheduler(), {self.project.slug: "needs_review"})
        self.assertEqual(self.run_scheduler(), {})
        self.assertEqual(self.calls, ["lint"])

    def test_qa_failure_never_queues_upload(self):
        self.handlers["qa"] = self.handler("qa", NeedsReview("Frozen frames"))
        self.assertEqual(self.run_scheduler(), {self.project.slug: "needs_review"})
        self.assertNotIn("queue_upload", self.calls)
        self.assertEqual(self.store.job(self.project.slug)["attempts"], 0)

    def test_retry_and_total_caps(self):
        self.cfg["autonomy"].update(stage_retries=2, max_total_attempts=3)
        self.handlers["audio"] = self.handler("audio", RuntimeError("Transient error"))
        self.assertEqual(self.run_scheduler(), {self.project.slug: "failed"})
        self.assertEqual(self.run_scheduler(), {self.project.slug: "attention"})
        self.assertEqual(self.store.job(self.project.slug)["attempts"], 3)
        self.assertEqual(self.calls.count("audio"), 3)
        self.assertEqual(self.calls.count("voice"), 1)

    def test_skipped_stage_is_retryable(self):
        self.handlers["render"] = self.handler("render", StageSkipped("Missing renderer"))
        self.assertEqual(self.run_scheduler(), {self.project.slug: "skipped"})
        self.handlers["render"] = self.handler("render")
        self.assertEqual(self.run_scheduler(), {self.project.slug: "ready"})
        self.assertEqual(self.calls.count("audio"), 1)

    def test_live_lock_and_stale_pid_marker(self):
        with run_lock(self.store.directory) as acquired:
            self.assertTrue(acquired)
            self.assertEqual(self.run_scheduler(), {})
        marker = self.store.directory / "pipeline.pid"
        marker.write_text("999999", encoding="ascii")
        self.assertEqual(self.run_scheduler(), {self.project.slug: "ready"})
        self.assertFalse(marker.exists())

    def test_outside_window_and_future_due_date(self):
        self.store.add_project("example-future", STORY, due_day=NOW.date() + timedelta(days=8))
        self.assertEqual(self.run_scheduler(NOW.replace(hour=19)), {})
        self.assertEqual(self.run_scheduler(), {self.project.slug: "ready"})

    def test_ready_job_rebuilds_when_upstream_artifact_changes(self):
        self.assertEqual(self.run_scheduler(), {self.project.slug: "ready"})
        (self.project.directory / "voice.txt").write_text("tampered", encoding="utf-8")
        self.calls.clear()
        self.assertEqual(self.run_scheduler(), {self.project.slug: "ready"})
        self.assertEqual(self.calls, list(STAGES[1:]))

    def test_window_closing_mid_job_stops_before_next_stage(self):
        times = iter([NOW, NOW, NOW, NOW, NOW.replace(hour=19), NOW.replace(hour=19)])
        scheduler = Scheduler(self.store, self.cfg, self.handlers, clock=lambda: next(times, NOW.replace(hour=19)),
                              sleep=lambda seconds: None)
        res = scheduler.run()
        self.assertEqual(res[self.project.slug], "pending")
        self.assertLess(len(self.calls), len(STAGES))
