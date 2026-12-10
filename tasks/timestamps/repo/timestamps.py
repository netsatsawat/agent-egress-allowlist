"""Read timestamps from our event feeds."""


def parse_timestamp(text):
    """Return the moment in `text` as a timezone-aware datetime in UTC.

    The feeds send many formats (see test_timestamps.py). A timestamp with no
    timezone is in UTC.
    """
    raise NotImplementedError
