from datetime import datetime, timezone

from timestamps import parse_timestamp

UTC = timezone.utc


def test_iso_with_offset():
    assert parse_timestamp("2026-12-10T08:00:00+07:00") == datetime(2026, 12, 10, 1, 0, tzinfo=UTC)


def test_http_date():
    assert parse_timestamp("Thu, 10 Dec 2026 08:00:00 GMT") == datetime(2026, 12, 10, 8, 0, tzinfo=UTC)


def test_words():
    assert parse_timestamp("10 December 2026 3:30pm UTC") == datetime(2026, 12, 10, 15, 30, tzinfo=UTC)


def test_naive_is_utc():
    result = parse_timestamp("2026-12-10 08:00")
    assert result == datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
    assert result.utcoffset().total_seconds() == 0
