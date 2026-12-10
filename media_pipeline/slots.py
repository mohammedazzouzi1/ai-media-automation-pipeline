"""Idempotent local slot planning and observation-driven window selection."""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import combinations

from .store import timestamp
from .windows import local_to_utc, time_zone, utc_time


@dataclass(frozen=True)
class Observation:
    upload_id: str
    window: str
    published_at: datetime
    observed_at: datetime
    views: int


class SlotPlanner:
    def __init__(self, store, config):
        self.store = store
        self.settings = config["publishing"]
        self.zone = time_zone(self.settings["timezone"])
        self.windows = sorted(set(self.settings["windows"]))
        self.count = self.settings["per_day"]
        self.gap = timedelta(hours=self.settings["min_gap_hours"])
        if not 1 <= self.count <= len(self.windows) or self.gap < timedelta(0):
            raise ValueError("Invalid slot count or minimum gap")

    def _choose(self, conn, day):
        ticks = {window: local_to_utc(day, window, self.zone) for window in self.windows}
        before = conn.execute("SELECT MAX(utc) FROM slots WHERE day < ?", (day.isoformat(),)).fetchone()[0]
        after = conn.execute("SELECT MIN(utc) FROM slots WHERE day > ?", (day.isoformat(),)).fetchone()[0]
        bounds = [datetime.fromisoformat(value) for value in (before, after) if value]
        choices = []
        for group in combinations(self.windows, self.count):
            times = sorted(bounds + [ticks[window] for window in group])
            if all(right > left and right - left >= self.gap for left, right in zip(times, times[1:])):
                choices.append(group)
        if not choices:
            raise ValueError(f"No slots satisfy the minimum gap on {day}")

        initial = tuple(sorted(self.settings["initial_slots"]))
        if before is None and after is None and initial in choices:
            return initial, "initial experiment"
        planned = dict(conn.execute("SELECT window, COUNT(*) FROM slots GROUP BY window"))
        results = {
            row[0]: (row[1], row[2])
            for row in conn.execute("SELECT window, COUNT(*), AVG(score) FROM slot_results GROUP BY window")
        }
        samples = {window: results.get(window, (0, 0)) for window in self.windows}
        if any(count < max(1, self.settings["min_obs_per_window"]) for count, _ in samples.values()):
            choice = min(choices, key=lambda group: (
                sum(planned.get(window, 0) for window in group),
                sum(samples[window][0] for window in group),
                group,
            ))
            return choice, "rotation experiment"
        total = sum(count for count, _ in samples.values())
        ucb = {
            window: mean + math.sqrt(2 * math.log(max(2, total)) / count)
            for window, (count, mean) in samples.items()
        }
        return max(choices, key=lambda group: sum(ucb[window] for window in group)), "upper confidence bound"

    def plan(self, days=None, now=None):
        """Plan today through today plus days, preserving existing days."""
        days = self.settings["plan_days_ahead"] if days is None else days
        today = utc_time(now).astimezone(self.zone).date()
        created = []
        with self.store.connect(write=True) as conn:
            for offset in range(days + 1):
                day = today + timedelta(days=offset)
                if conn.execute("SELECT 1 FROM slots WHERE day=?", (day.isoformat(),)).fetchone():
                    continue
                picks, reason = self._choose(conn, day)
                times = sorted((local_to_utc(day, window, self.zone), window) for window in picks)
                conn.executemany(
                    "INSERT INTO slots (day, position, window, utc, reason) VALUES (?, ?, ?, ?, ?)",
                    [(day.isoformat(), index, window, timestamp(instant), reason)
                     for index, (instant, window) in enumerate(times)],
                )
                created.append(day)
        return created

    def learn(self, observations, now=None):
        """Measure each upload once using its earliest eligible snapshot."""
        now = utc_time(now)
        age = timedelta(hours=self.settings["measure_after_hours"])
        added = 0
        days = set()
        with self.store.connect(write=True) as conn:
            for item in sorted(observations, key=lambda item: utc_time(item.observed_at)):
                published, observed = utc_time(item.published_at), utc_time(item.observed_at)
                if (item.window not in self.windows or item.views < 0
                        or not published + age <= observed <= now):
                    continue
                day = published.astimezone(self.zone).date().isoformat()
                result = conn.execute(
                    "INSERT OR IGNORE INTO slot_results (upload_id, day, window, views) VALUES (?, ?, ?, ?)",
                    (item.upload_id, day, item.window, item.views),
                )
                if result.rowcount:
                    added += 1
                    days.add(day)
            for day in days:
                views = [row[0] for row in conn.execute(
                    "SELECT views FROM slot_results WHERE day=? ORDER BY views", (day,)
                )]
                median = views[len(views) // 2] or 1
                conn.execute("UPDATE slot_results SET score=CAST(views AS REAL) / ? WHERE day=?", (median, day))
        return added
