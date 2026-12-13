import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.backup import backup_database


def test_backup_creates_valid_snapshot_and_expires_only_its_own_files(tmp_path):
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE sample(value TEXT)")
        db.execute("INSERT INTO sample VALUES('snapshot-ok')")

    backup_dir = tmp_path / "backups"
    expired = backup_dir / "catraca-old.sqlite3"
    unrelated = backup_dir / "keep-me.sqlite3"
    backup_dir.mkdir()
    expired.touch()
    unrelated.touch()
    old_epoch = (datetime.now(timezone.utc) - timedelta(days=45)).timestamp()
    os.utime(expired, (old_epoch, old_epoch))

    created = backup_database(source, backup_dir, keep_days=30)
    with sqlite3.connect(created) as db:
        assert db.execute("SELECT value FROM sample").fetchone()[0] == "snapshot-ok"
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not expired.exists()
    assert unrelated.exists()


def test_backup_refuses_missing_database_and_negative_retention(tmp_path):
    with pytest.raises(FileNotFoundError):
        backup_database(tmp_path / "missing.sqlite3", tmp_path / "backups")
    source = tmp_path / "source.sqlite3"
    source.touch()
    with pytest.raises(ValueError, match="retenção"):
        backup_database(source, tmp_path / "backups", keep_days=-1)
