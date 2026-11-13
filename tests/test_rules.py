"""Pure unit tests for app.rules (no database)."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app import rules
from app.errors import RuleViolation

DUBAI = "Asia/Dubai"  # UTC+4, no DST


def test_naive_datetime_is_interpreted_in_event_timezone() -> None:
    dt = rules.to_event_tz(datetime(2027, 3, 10, 9, 0), DUBAI)
    assert dt.tzinfo == ZoneInfo(DUBAI)
    assert dt.astimezone(timezone.utc).hour == 5


def test_aware_datetime_is_converted_not_relabelled() -> None:
    dt = rules.to_event_tz(datetime(2027, 3, 10, 22, 0, tzinfo=timezone.utc), DUBAI)
    assert (dt.day, dt.hour) == (11, 2)


def test_date_range() -> None:
    rules.check_date_range(date(2027, 3, 10), date(2027, 3, 10))  # same day is fine
    with pytest.raises(RuleViolation) as exc:
        rules.check_date_range(date(2027, 3, 11), date(2027, 3, 10))
    assert exc.value.error == "invalid_date_range"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (datetime(2027, 3, 10, 10), datetime(2027, 3, 10, 10)),  # zero length
        (datetime(2027, 3, 10, 11), datetime(2027, 3, 10, 10)),  # reversed
    ],
)
def test_time_range_rejects_empty_or_reversed(start: datetime, end: datetime) -> None:
    with pytest.raises(RuleViolation) as exc:
        rules.check_time_range(start, end)
    assert exc.value.error == "invalid_time_range"


def test_within_event_uses_event_local_date() -> None:
    # 21:00 UTC on the 11th is 01:00 on the 12th in Dubai -> outside a 10th–11th event.
    start = datetime(2027, 3, 11, 20, 0, tzinfo=timezone.utc)
    end = datetime(2027, 3, 11, 21, 0, tzinfo=timezone.utc)
    with pytest.raises(RuleViolation) as exc:
        rules.check_within_event(start, end, date(2027, 3, 10), date(2027, 3, 11), DUBAI)
    assert exc.value.error == "session_outside_event_dates"
    # The same instants are fine for a UTC event.
    rules.check_within_event(start, end, date(2027, 3, 10), date(2027, 3, 11), "UTC")
