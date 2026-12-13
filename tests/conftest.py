import os
from pathlib import Path

os.environ.setdefault("APP_SECRET", "test-only-secret-do-not-use-in-production-0123456789")
os.environ.setdefault("APP_SECURE_COOKIES", "false")
os.environ.setdefault("APP_ENCRYPTION_KEY", "")

import pytest
from cryptography.fernet import Fernet

from app import config
from app.database import init_db


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.sqlite3")
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    init_db()
    return config.DB_PATH
