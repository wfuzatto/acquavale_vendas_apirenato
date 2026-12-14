from __future__ import annotations

import json
import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from . import config


def connect(path: Path | None = None) -> sqlite3.Connection:
    config.ensure_directories()
    db = sqlite3.connect(str(path or config.DB_PATH), timeout=15, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 15000")
    return db


@contextmanager
def transaction(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db(path: Path | None = None) -> None:
    with connect(path) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'admin',
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          name TEXT PRIMARY KEY, value TEXT NOT NULL, encrypted INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS records (
          id INTEGER PRIMARY KEY, visitor_id TEXT NOT NULL, appointment_id TEXT NOT NULL,
          reservation_code TEXT NOT NULL DEFAULT '', first_name TEXT NOT NULL,
          last_name TEXT NOT NULL, gender INTEGER NOT NULL DEFAULT 0,
          apartment TEXT NOT NULL DEFAULT '', visitor_group TEXT NOT NULL,
          level_id TEXT NOT NULL, level_name TEXT NOT NULL, entry_at TEXT NOT NULL, exit_at TEXT NOT NULL,
          checkin_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'confirmed',
          created_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_records_period ON records(entry_at, exit_at);
        CREATE INDEX IF NOT EXISTS ix_records_visitor ON records(visitor_id, appointment_id);
        CREATE TABLE IF NOT EXISTS operations (
          id TEXT PRIMARY KEY, action TEXT NOT NULL, stage TEXT NOT NULL,
          visitor_id TEXT NOT NULL DEFAULT '', appointment_id TEXT NOT NULL DEFAULT '',
          previous_json TEXT NOT NULL DEFAULT '{}', requested_json TEXT NOT NULL DEFAULT '{}',
          error TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL, created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_operations_stage ON operations(stage, updated_at);
        CREATE TABLE IF NOT EXISTS rate_limits (
          scope TEXT NOT NULL, identity_hash TEXT NOT NULL,
          window_start INTEGER NOT NULL, hits INTEGER NOT NULL,
          PRIMARY KEY(scope, identity_hash)
        );
        CREATE INDEX IF NOT EXISTS ix_rate_limits_window ON rate_limits(window_start);
        CREATE TABLE IF NOT EXISTS audit_log (
          id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
          entity_id TEXT NOT NULL DEFAULT '', outcome TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS form_submissions (
          action TEXT NOT NULL, token_hash TEXT NOT NULL, created_by TEXT NOT NULL,
          created_at TEXT NOT NULL, PRIMARY KEY(action, token_hash)
        );
        """)
        record_columns = {row[1] for row in db.execute("PRAGMA table_info(records)").fetchall()}
        if "gender" not in record_columns:
            db.execute("ALTER TABLE records ADD COLUMN gender INTEGER NOT NULL DEFAULT 0")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def claim_form_submission(action: str, token: str, actor: str) -> bool:
    token = str(token or "")
    if not action or not actor or len(token) < 32 or len(token) > 200:
        raise ValueError("Chave de envio inválida; atualize o formulário antes de cadastrar.")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        with transaction() as db:
            db.execute("INSERT INTO form_submissions(action,token_hash,created_by,created_at) VALUES(?,?,?,?)",
                       (action, token_hash, actor, now_iso()))
    except sqlite3.IntegrityError:
        return False
    return True


def audit(actor: str, action: str, entity_id: str = "", outcome: str = "ok") -> None:
    with transaction() as db:
        db.execute("INSERT INTO audit_log(actor,action,entity_id,outcome,created_at) VALUES(?,?,?,?,?)",
                   (actor, action, entity_id, outcome, now_iso()))


def operation_create(op_id: str, action: str, stage: str, actor: str,
                     requested: dict, previous: dict | None = None,
                     visitor_id: str = "", appointment_id: str = "") -> None:
    stamp = now_iso()
    def safe(value):
        if isinstance(value, bytes):
            return "[binary omitted]"
        if isinstance(value, dict):
            return {k: safe(v) for k, v in value.items()
                    if k.lower() not in {"photo_bytes", "photo", "photo_url", "facedata", "cards",
                                        "card_number", "cardno", "reservation_code", "cpf", "password",
                                        "token", "api_key", "secret"}}
        if isinstance(value, (list, tuple)):
            return [safe(v) for v in value]
        return value
    with transaction() as db:
        db.execute("INSERT INTO operations(id,action,stage,visitor_id,appointment_id,previous_json,requested_json,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (op_id, action, stage, visitor_id, appointment_id,
                    json.dumps(safe(previous or {}), ensure_ascii=False), json.dumps(safe(requested), ensure_ascii=False), actor, stamp, stamp))


def operation_update(op_id: str, stage: str, *, visitor_id: str | None = None,
                     appointment_id: str | None = None, error: str = "") -> None:
    with transaction() as db:
        db.execute("UPDATE operations SET stage=?, visitor_id=COALESCE(?,visitor_id), appointment_id=COALESCE(?,appointment_id), error=?, updated_at=? WHERE id=?",
                   (stage, visitor_id, appointment_id, error[:500], now_iso(), op_id))


def save_record(data: dict, actor: str, record_id: int | None = None) -> int:
    stamp = now_iso()
    with transaction() as db:
        if record_id is None:
            cursor = db.execute("""INSERT INTO records(visitor_id,appointment_id,reservation_code,first_name,last_name,gender,apartment,visitor_group,level_id,level_name,entry_at,exit_at,checkin_id,status,created_by,created_at,updated_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (data["visitor_id"], data["appointment_id"], data.get("reservation_code", ""), data["first_name"], data["last_name"], int(data.get("gender", 0)), data.get("apartment", ""), data["visitor_group"], data["level_id"], data["level_name"], data["entry_at"], data["exit_at"], data.get("checkin_id", ""), data.get("status", "confirmed"), actor, stamp, stamp))
            return int(cursor.lastrowid)
        db.execute("""UPDATE records SET visitor_id=?,appointment_id=?,reservation_code=?,first_name=?,last_name=?,gender=?,apartment=?,visitor_group=?,level_id=?,level_name=?,entry_at=?,exit_at=?,checkin_id=?,status=?,updated_at=? WHERE id=?""",
                   (data["visitor_id"], data["appointment_id"], data.get("reservation_code", ""), data["first_name"], data["last_name"], int(data.get("gender", 0)), data.get("apartment", ""), data["visitor_group"], data["level_id"], data["level_name"], data["entry_at"], data["exit_at"], data.get("checkin_id", ""), data.get("status", "confirmed"), stamp, record_id))
        return record_id


def get_record(record_id: int) -> dict | None:
    with connect() as db:
        row = db.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
    return dict(row) if row else None


def list_records(start: str = "", end: str = "", term: str = "", limit: int = 300) -> list[dict]:
    sql = "SELECT * FROM records WHERE status!='cancelled'"
    args: list[object] = []
    if start:
        sql += " AND substr(entry_at,1,10) >= ?"
        args.append(start)
    if end:
        sql += " AND substr(exit_at,1,10) <= ?"
        args.append(end)
    if term:
        sql += " AND (first_name LIKE ? OR last_name LIKE ? OR apartment LIKE ? OR reservation_code LIKE ?)"
        args += [f"%{term}%"] * 4
    sql += " ORDER BY entry_at DESC LIMIT ?"
    args.append(max(1, min(1000, int(limit))))
    with connect() as db:
        rows = db.execute(sql, args).fetchall()
    return [dict(row) for row in rows]
