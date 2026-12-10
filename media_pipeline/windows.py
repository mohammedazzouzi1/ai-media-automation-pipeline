"""Operating windows in the configured local time zone."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .config import load_config


def time_zone(name):
    """Use the built-in UTC zone even on systems without an IANA database."""
    return UTC if name == "UTC" else ZoneInfo(name)


def utc_time(value=None):
    value = datetime.now(UTC) if value is None else value
    if value.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    return value.astimezone(UTC)


def local_to_utc(day, hhmm, zone):
    """Use the earlier fold and roll nonexistent wall times forward by the gap."""
    return datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time(), zone).astimezone(UTC)


def windows_between(now, until, cfg=None):
    """Yield operating intervals clipped to the requested UTC range."""
    cfg = load_config() if cfg is None else cfg
    now, until = utc_time(now), utc_time(until)
    zone = time_zone(cfg["publishing"]["timezone"])
    day = now.astimezone(zone).date() - timedelta(days=1)
    last = until.astimezone(zone).date()
    while day <= last:
        intervals = []
        for opening, closing in cfg["pc"]["windows"]:
            if opening == closing:
                continue
            end_day = day + timedelta(days=1) if closing < opening else day
            start = local_to_utc(day, opening, zone)
            end = local_to_utc(end_day, closing, zone)
            if max(start, now) < min(end, until):
                intervals.append((max(start, now), min(end, until)))
        yield from sorted(intervals)
        day += timedelta(days=1)


def minutes_left(now=None, cfg=None):
    now = utc_time(now)
    return max(
        ((end - now).total_seconds() / 60
         for start, end in windows_between(now, now + timedelta(days=2), cfg)
         if start == now),
        default=0,
    )


def in_window(now=None, cfg=None):
    return minutes_left(now, cfg) > 0


def can_start(kind="task", now=None, cfg=None):
    cfg = load_config() if cfg is None else cfg
    left = minutes_left(now, cfg)
    return left > 0 and left >= cfg["pc"]["min_minutes_left"].get(kind, 0)


def next_start(now=None, cfg=None):
    now = utc_time(now)
    return min((start for start, _ in windows_between(now, now + timedelta(days=3), cfg)), default=None)
