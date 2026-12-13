from __future__ import annotations

import os
import secrets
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


def session_secret() -> str:
    if SESSION_SECRET:
        if len(SESSION_SECRET) < 32:
            raise RuntimeError("APP_SECRET precisa ter pelo menos 32 caracteres.")
        return SESSION_SECRET
    ensure_directories()
    path = DATA_DIR / "session.key"
    if not path.exists():
        try:
            with path.open("x", encoding="ascii") as handle:
                handle.write(secrets.token_urlsafe(48))
        except FileExistsError:
            pass
    return path.read_text(encoding="ascii").strip()
