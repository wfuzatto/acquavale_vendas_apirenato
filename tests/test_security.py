import pytest

from app.security import RateLimitExceeded, enforce_rate_limit


def test_sqlite_rate_limit_enforces_window_and_separates_scope(db_path, monkeypatch):
    monkeypatch.setattr("app.security.time.time", lambda: 120.0)

    enforce_rate_limit("lookup", "operator-1", 2, window_seconds=60)
    enforce_rate_limit("lookup", "operator-1", 2, window_seconds=60)
    with pytest.raises(RateLimitExceeded):
        enforce_rate_limit("lookup", "operator-1", 2, window_seconds=60)

    # Different actions use independent buckets.
    enforce_rate_limit("login", "operator-1", 1, window_seconds=60)

    # The next time bucket opens without waiting for a cleanup job.
    monkeypatch.setattr("app.security.time.time", lambda: 180.0)
    enforce_rate_limit("lookup", "operator-1", 2, window_seconds=60)
