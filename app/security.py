from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from . import config
from .database import transaction


class RateLimitExceeded(RuntimeError):
    pass


def enforce_rate_limit(scope: str, identity: str, limit: int, window_seconds: int = 60) -> None:
    if not scope or not identity or limit < 1 or window_seconds < 1:
        raise ValueError("Parâmetros inválidos para controle de frequência.")
    digest = hmac.new(config.session_secret().encode(),
                      f"{scope}:{identity}".encode(), hashlib.sha256).hexdigest()
    window = int(time.time()) // window_seconds
    with transaction() as db:
        row = db.execute("SELECT window_start,hits FROM rate_limits WHERE scope=? AND identity_hash=?",
                         (scope, digest)).fetchone()
        if row and row["window_start"] == window and row["hits"] >= limit:
            raise RateLimitExceeded("Muitas tentativas em pouco tempo. Aguarde um minuto e tente novamente.")
        hits = row["hits"] + 1 if row and row["window_start"] == window else 1
        db.execute("INSERT INTO rate_limits(scope,identity_hash,window_start,hits) VALUES(?,?,?,?) "
                   "ON CONFLICT(scope,identity_hash) DO UPDATE SET window_start=excluded.window_start,hits=excluded.hits",
                   (scope, digest, window, hits))
        db.execute("DELETE FROM rate_limits WHERE window_start < ?", (window - max(1, 86400 // window_seconds),))


def hash_password(password: str, salt: bytes | None = None) -> str:
    if len(password) < 12:
        raise ValueError("A senha precisa ter pelo menos 12 caracteres.")
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        _kind, salt_hex, digest_hex = encoded.split("$", 2)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def csrf_token(request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def require_csrf(request, token: str) -> None:
    expected = str(request.session.get("csrf") or "")
    if not expected or not token or not hmac.compare_digest(expected, token):
        raise ValueError("Sessão expirada. Atualize a página e tente novamente.")
