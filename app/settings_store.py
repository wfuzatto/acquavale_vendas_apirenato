from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from . import config
from .database import connect, now_iso, transaction


SECRET_FIELDS = {"hik_secret", "renato_cpf", "renato_password"}


def _fernet() -> Fernet:
    if not config.ENCRYPTION_KEY:
        raise RuntimeError("APP_ENCRYPTION_KEY não foi configurada no servidor.")
    try:
        return Fernet(config.ENCRYPTION_KEY.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("APP_ENCRYPTION_KEY inválida; gere uma chave Fernet.") from exc


def set_values(values: dict[str, str]) -> None:
    crypt = _fernet()
    with transaction() as db:
        for name, value in values.items():
            value = str(value or "").strip()
            if not value and name in SECRET_FIELDS:
                continue
            secret = name in SECRET_FIELDS
            saved = crypt.encrypt(value.encode()).decode() if secret else value
            db.execute("INSERT INTO settings(name,value,encrypted,updated_at) VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value, encrypted=excluded.encrypted, updated_at=excluded.updated_at",
                       (name, saved, int(secret), now_iso()))


def get_values(*, reveal_secrets: bool = True) -> dict[str, str]:
    with connect() as db:
        rows = db.execute("SELECT name,value,encrypted FROM settings").fetchall()
    values: dict[str, str] = {}
    crypt = _fernet() if reveal_secrets and any(row["encrypted"] for row in rows) else None
    for row in rows:
        if row["encrypted"]:
            if not reveal_secrets:
                values[row["name"]] = ""
                continue
            try:
                values[row["name"]] = crypt.decrypt(row["value"].encode()).decode()
            except (InvalidToken, AttributeError) as exc:
                raise RuntimeError("Não foi possível abrir as credenciais salvas; confira APP_ENCRYPTION_KEY.") from exc
        else:
            values[row["name"]] = row["value"]
    return values
