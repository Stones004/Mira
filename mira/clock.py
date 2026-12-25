"""One place to ask the time, so tests can pin it."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


class Clock:
    def __init__(self, tz: str = "Asia/Calcutta"):
        self.tz = ZoneInfo(tz)

    def now(self) -> datetime:
        return datetime.now(self.tz)


class FixedClock(Clock):
    """A clock that moves only when told to."""

    def __init__(self, at: str, tz: str = "Asia/Calcutta"):
        super().__init__(tz)
        self._now = datetime.fromisoformat(at).replace(tzinfo=self.tz)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kw) -> None:
        self._now += timedelta(**kw)


def to_db(dt: datetime) -> str:
    """UTC text with fixed width, so string order equals time order."""
    if dt.tzinfo is None:
        raise ValueError("naive datetime")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def from_db(text: str, tz) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).astimezone(tz)


def nice(dt: datetime, now: datetime) -> str:
    clock = dt.strftime("%I:%M %p").lstrip("0").lower()
    days = (dt.date() - now.date()).days
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"tomorrow {clock}"
    if days == -1:
        return f"yesterday {clock}"
    year = f" {dt.year}" if dt.year != now.year else ""
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}{year}, {clock}"
