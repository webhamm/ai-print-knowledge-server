"""Times are stored in UTC. People are told them, and ask for days, by the
clock of the machine this runs on: the TZ setting, UTC when it is not set."""
from datetime import date, datetime, time, timedelta, timezone

_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def to_local(stamp):
    """'2026-12-06T05:34:17Z' as '2026-12-06 00:34 EST'. Anything that is not a
    stored time is passed on unchanged."""
    try:
        then = datetime.strptime(stamp, _STAMP).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return stamp
    return then.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def day_start(day: str, *, after: int = 0) -> str:
    """The stored time at which the local day `day` starts, or the day `after`
    days later. A day that cannot be read is passed on as text."""
    try:
        local = datetime.combine(date.fromisoformat(str(day)[:10]) + timedelta(days=after), time())
    except ValueError:
        return str(day)[:10]
    return local.astimezone().astimezone(timezone.utc).strftime(_STAMP)
