"""Times are stored in UTC. People are told them, and ask for days, by the
clock of the machine this runs on: the TZ setting, UTC when it is not set."""
from datetime import date, datetime, time, timedelta, timezone

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_FINE_STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"     # edits are stamped to the microsecond


def to_local(stamp):
    """'2026-12-06T05:34:17Z' as '2026-12-06 00:34 EST'. Anything that is not a
    stored time is passed on unchanged."""
    for shape in (_STAMP, _FINE_STAMP):
        try:
            then = datetime.strptime(stamp, shape).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        return then.astimezone().strftime("%Y-%m-%d %H:%M %Z")
    return stamp


def day_start(day: str, *, after: int = 0) -> str:
    """The stored time at which the local day `day` starts, or the day `after`
    days later. A day that cannot be read is passed on as text."""
    try:
        local = datetime.combine(date.fromisoformat(str(day)[:10]) + timedelta(days=after), time())
    except ValueError:
        return str(day)[:10]
    return local.astimezone().astimezone(timezone.utc).strftime(_STAMP)
