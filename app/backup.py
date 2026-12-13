from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config


def backup_database(source: Path | None = None, destination_dir: Path | None = None,
                    keep_days: int = 30) -> Path:
    source = Path(source or config.DB_PATH).resolve()
    destination_dir = Path(destination_dir or config.DATA_DIR / "backups").resolve()
    if keep_days < 0:
        raise ValueError("O prazo de retenção não pode ser negativo.")
    if not source.is_file():
        raise FileNotFoundError(f"Banco SQLite não encontrado: {source}")

    destination_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    target = destination_dir / f"catraca-{stamp}.sqlite3"
    temporary = destination_dir / f".{target.name}.tmp"
    try:
        with closing(sqlite3.connect(str(source), timeout=30)) as source_db:
            with closing(sqlite3.connect(str(temporary), timeout=30)) as backup_db:
                source_db.backup(backup_db)
                result = backup_db.execute("PRAGMA integrity_check").fetchone()
                if not result or result[0] != "ok":
                    raise sqlite3.DatabaseError("A cópia de segurança não passou na verificação de integridade.")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)

    if keep_days:
        cutoff = now - timedelta(days=keep_days)
        for candidate in destination_dir.glob("catraca-*.sqlite3"):
            try:
                modified = datetime.fromtimestamp(candidate.stat().st_mtime, timezone.utc)
                if modified < cutoff:
                    candidate.unlink()
            except FileNotFoundError:
                continue
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Cria e verifica uma cópia consistente do banco APIRenato.")
    parser.add_argument("--destination", type=Path, help="Pasta de backups; padrão: data/backups")
    parser.add_argument("--keep-days", type=int, default=30, help="Dias para manter backups antigos; 0 desativa limpeza")
    args = parser.parse_args()
    print(backup_database(destination_dir=args.destination, keep_days=args.keep_days))


if __name__ == "__main__":
    main()
