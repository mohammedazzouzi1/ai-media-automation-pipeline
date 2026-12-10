"""Operating boundaries and the slot learning algorithm."""

from datetime import UTC, date, datetime, timedelta
from unittest import TestCase
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from media_pipeline.slots import Observation, SlotPlanner
from media_pipeline.windows import can_start, in_window, local_to_utc, minutes_left, next_start

from .support import NOW, StoreTestCase


class WindowsTests(TestCase):
    def setUp(self):
        self.cfg = {
            "publishing": {"timezone": "UTC"},
            "pc": {"windows": [("09:00", "10:00"), ("16:00", "17:30")],
                   "min_minutes_left": {"render": 15}},
        }

    @staticmethod
    def at(hour, minute, second=0, *, day=15):
        return datetime(2030, 1, day, hour, minute, second, tzinfo=UTC)

    def test_minutes_left(self):
        for now, expected in (
            (self.at(8, 59, 59), 0), (self.at(9, 0), 60),
            (self.at(9, 59, 30), 0.5), (self.at(10, 0), 0), (self.at(16, 30), 60),
        ):
            with self.subTest(now=now):
                self.assertEqual(minutes_left(now, self.cfg), expected)

    def test_in_window_boundaries(self):
        self.assertFalse(in_window(self.at(8, 59, 59), self.cfg))
        self.assertTrue(in_window(self.at(9, 0), self.cfg))
        self.assertTrue(in_window(self.at(9, 59, 59), self.cfg))
        self.assertFalse(in_window(self.at(10, 0), self.cfg))

    def test_minimum_time_to_start(self):
        self.assertTrue(can_start("render", self.at(9, 45), self.cfg))
        self.assertFalse(can_start("render", self.at(9, 45, 1), self.cfg))
        self.assertTrue(can_start("task", self.at(9, 59, 59), self.cfg))
        self.assertFalse(can_start("task", self.at(10, 0), self.cfg))

    def test_next_start(self):
        for now, expected in (
            (self.at(8, 30), self.at(9, 0)), (self.at(9, 30), self.at(9, 30)),
            (self.at(10, 0), self.at(16, 0)), (self.at(17, 30), self.at(9, 0, day=16)),
        ):
            with self.subTest(now=now):
                self.assertEqual(next_start(now, self.cfg), expected)

    def test_no_windows(self):
        self.cfg["pc"]["windows"] = []
        self.assertIsNone(next_start(self.at(9, 0), self.cfg))

    def test_overnight_window(self):
        self.cfg["pc"]["windows"] = [["22:00", "02:00"]]
        self.assertEqual(minutes_left(self.at(1, 0), self.cfg), 60)

    def test_iana_gap_and_fold(self):
        try:
            zone = ZoneInfo("Europe/Paris")
        except ZoneInfoNotFoundError:
            self.skipTest("IANA time zone data unavailable")
        self.assertEqual(local_to_utc(date(2025, 3, 30), "02:30", zone),
                         datetime(2025, 3, 30, 1, 30, tzinfo=UTC))
        self.assertEqual(local_to_utc(date(2025, 10, 26), "02:30", zone),
                         datetime(2025, 10, 26, 0, 30, tzinfo=UTC))


class SlotTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.slots = SlotPlanner(self.store, self.cfg)

    def rows(self):
        with self.store.connect() as conn:
            return conn.execute("SELECT * FROM slots ORDER BY utc").fetchall()

    def test_count_gap_and_idempotency(self):
        self.assertEqual(len(self.slots.plan(2, NOW)), 3)
        self.assertEqual(self.slots.plan(2, NOW), [])
        rows = self.rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual([row["window"] for row in rows[:2]], ["10:00", "15:00"])
        moments = [datetime.fromisoformat(row["utc"]) for row in rows]
        self.assertTrue(all(b - a >= timedelta(hours=4) for a, b in zip(moments, moments[1:])))

    def test_insufficient_gap_does_not_leave_partial_slots(self):
        self.cfg["publishing"]["min_gap_hours"] = 12
        with self.assertRaises(ValueError):
            SlotPlanner(self.store, self.cfg).plan(0, NOW)
        self.assertEqual(self.rows(), [])

    def test_rotation_then_ucb(self):
        self.cfg["publishing"]["min_obs_per_window"] = 1
        self.slots.plan(1, NOW)
        self.assertEqual([row["window"] for row in self.rows()[2:]], ["12:00", "18:00"])
        published = NOW - timedelta(days=10)
        items = [Observation(str(i), window, published, NOW, views) for i, (window, views) in enumerate(
            zip(self.slots.windows, (10, 80, 20, 90))
        )]
        self.assertEqual(self.slots.learn(items, now=NOW), 4)
        self.slots.plan(2, NOW)
        self.assertEqual([row["window"] for row in self.rows()[4:]], ["12:00", "18:00"])
        self.assertEqual(self.rows()[4]["reason"], "upper confidence bound")

    def test_learning_waits_for_eligible_snapshot_and_deduplicates(self):
        published = NOW - timedelta(hours=75)
        early = Observation("one", "10:00", published, published + timedelta(hours=71), 5)
        eligible = Observation("one", "10:00", published, published + timedelta(hours=72), 20)
        late = Observation("one", "10:00", published, NOW, 40)
        future = Observation("two", "15:00", published, NOW + timedelta(hours=1), 30)
        self.assertEqual(self.slots.learn([early, future], NOW), 0)
        self.assertEqual(self.slots.learn([late, eligible], NOW), 1)
        self.assertEqual(self.slots.learn([late], NOW), 0)
        with self.store.connect() as conn:
            self.assertEqual(tuple(conn.execute("SELECT views, score FROM slot_results").fetchone()), (20, 1))
