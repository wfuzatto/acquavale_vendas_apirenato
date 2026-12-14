import pytest

from app.flows import apply_validity_times
from app.visitor_config import parse_group_level_map, parse_ticket_rules


def test_group_level_map_matches_the_synced_hikcentral_catalog():
    mapping = parse_group_level_map(
        "Day use=DAY_USE\n"
        "Hóspedes Serra=VISITANTE_SERRA\n"
        "Hóspedes Vale=VISITANTE_VALE\n"
        "Visitors=LOJA ACQUAVALE"
    )
    assert mapping["Hóspedes Vale"] == "VISITANTE_VALE"
    assert mapping["Visitors"] == "LOJA ACQUAVALE"


def test_ticket_rules_parse_three_durations_and_apply_their_time_window():
    rules = parse_ticket_rules(
        "1 dia;1;09:00;17:00\n"
        "2 dias;2;09:00;17:00\n"
        "3 dias;3;09:00;17:00"
    )
    data = {"entry_at": "2026-12-14T00:00:00-03:00",
            "exit_at": "2026-12-16T00:00:00-03:00"}

    result = apply_validity_times(data, "00:00:00", "23:59:59", rules)

    assert result["entry_at"] == "2026-12-14T09:00:00-03:00"
    assert result["exit_at"] == "2026-12-16T17:00:00-03:00"


def test_unconfigured_ticket_duration_uses_the_default_all_day_window():
    rules = parse_ticket_rules("1 dia;1;09:00;17:00")
    data = {"entry_at": "2026-12-14T00:00:00-03:00",
            "exit_at": "2026-12-17T00:00:00-03:00"}

    result = apply_validity_times(data, "00:00:00", "23:59:59", rules)

    assert result["entry_at"] == "2026-12-14T00:00:00-03:00"
    assert result["exit_at"] == "2026-12-17T23:59:59-03:00"


@pytest.mark.parametrize("raw", [
    "Day use=DAY_USE\nDay use=VISITANTE_VALE",
    "Hóspedes Vale=",
])
def test_invalid_group_level_map_is_rejected(raw):
    with pytest.raises(ValueError):
        parse_group_level_map(raw)


@pytest.mark.parametrize("raw", [
    "ingresso;1;18:00;09:00",
    "1 dia;1;09:00",
    "1 dia;1;09:00;17:00\noutro;1;09:00;17:00",
])
def test_invalid_ticket_rules_are_rejected(raw):
    with pytest.raises(ValueError):
        parse_ticket_rules(raw)
