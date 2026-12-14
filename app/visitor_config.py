from __future__ import annotations

from datetime import time


def parse_group_level_map(raw: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line_number, line in enumerate(str(raw or "").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        group, separator, level = line.partition("=")
        group, level = group.strip(), level.strip()
        if not separator or not group or not level:
            raise ValueError(f"Vínculo grupo=nível inválido na linha {line_number}.")
        if group in mapping:
            raise ValueError(f"Grupo Visitor repetido na linha {line_number}: {group}.")
        mapping[group] = level
    return mapping


def parse_ticket_rules(raw: str) -> list[dict[str, str | int]]:
    rules: list[dict[str, str | int]] = []
    seen_days: set[int] = set()
    for line_number, line in enumerate(str(raw or "").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split(";")]
        if len(parts) != 4 or not all(parts):
            raise ValueError(f"Ingresso inválido na linha {line_number}; use Nome;Dias;Abertura;Fechamento.")
        label, days_text, start_text, end_text = parts
        try:
            days = int(days_text)
            start, end = time.fromisoformat(start_text), time.fromisoformat(end_text)
        except ValueError as exc:
            raise ValueError(f"Dias ou horário inválido na linha {line_number}.") from exc
        if (not 1 <= days <= 9 or start.tzinfo or end.tzinfo or start.microsecond
                or end.microsecond or end <= start):
            raise ValueError(f"Use de 1 a 9 dias e horários locais HH:MM na linha {line_number}.")
        if days in seen_days:
            raise ValueError(f"Já existe um ingresso configurado para {days} dia(s).")
        seen_days.add(days)
        rules.append({"label": label, "days": days, "start": start.isoformat(), "end": end.isoformat()})
    return rules
