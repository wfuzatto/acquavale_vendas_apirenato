from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
DATA_DIR = Path(os.getenv("APP_DATA_DIR", ROOT / "data")).resolve()
DB_PATH = Path(os.getenv("APP_DB_PATH", DATA_DIR / "catraca.sqlite3")).resolve()
TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"
SESSION_SECRET = os.getenv("APP_SECRET", "")
ENCRYPTION_KEY = os.getenv("APP_ENCRYPTION_KEY", "")
ADMIN_USER = os.getenv("APP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.getenv("APP_ADMIN_PASSWORD", "")
SECURE_COOKIES = os.getenv("APP_SECURE_COOKIES", "true").lower() not in {"0", "false", "no"}


def ensure_directories() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "private" / "photos").mkdir(parents=True, exist_ok=True)
