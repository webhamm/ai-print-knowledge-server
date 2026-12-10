"""Times are stored in UTC; people are told them, and ask for days, by the
clock of the machine this runs on (the TZ setting)."""
import pytest

from ai_print_knowledge_server import localtime


@pytest.mark.parametrize("stamp, shown", [
    ("2026-12-06T05:34:17Z", "2026-12-06 00:34 EST"),      # just after midnight, not half past five
    ("2026-12-06T03:30:00Z", "2026-12-05 22:30 EST"),      # still the evening before
    ("2026-07-01T16:00:00Z", "2026-07-01 12:00 EDT"),      # summer time
])
def test_a_stored_time_is_told_on_the_local_clock_with_its_zone(eastern, stamp, shown):
    assert localtime.to_local(stamp) == shown


def test_without_a_time_zone_setting_the_time_is_labelled_utc(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        assert localtime.to_local("2026-12-06T05:34:17Z") == "2026-12-06 05:34 UTC"
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("value", ["", "not a time", None, "2026-13-45T99:00:00Z"])
def test_something_that_is_not_a_time_is_passed_on_unchanged(eastern, value):
    assert localtime.to_local(value) == value


def test_a_day_starts_at_local_midnight(eastern):
    assert localtime.day_start("2026-12-06") == "2026-12-06T05:00:00Z"
    assert localtime.day_start("2026-12-06", after=1) == "2026-12-07T05:00:00Z"
    assert localtime.day_start("2026-07-01") == "2026-07-01T04:00:00Z"
    assert localtime.day_start("2026-12-06T18:00:00") == "2026-12-06T05:00:00Z"     # only the day counts


def test_a_day_that_cannot_be_read_is_passed_on_as_text(eastern):
    assert localtime.day_start("garbage") == "garbage"
    assert localtime.day_start("2026-12") == "2026-12"


def test_stamps_to_the_microsecond_are_told_too(eastern):
    assert localtime.to_local("2026-12-06T05:34:17.123456Z") == "2026-12-06 00:34 EST"
