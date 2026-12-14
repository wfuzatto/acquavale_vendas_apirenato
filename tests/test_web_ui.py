import re
import json
import base64

from fastapi.testclient import TestClient

from app import config
from app import main
from app.main import app, remote_rows
from app.database import get_record
from tests.fakes import FakeHikCentral


def csrf_from(response):
    match = re.search(r'name="csrf" value="([^"]+)"', response.text)
    assert match, response.text[:500]
    return match.group(1)


def hidden_value(response, name):
    match = re.search(r'name="' + re.escape(name) + r'" value="([^"]+)"', response.text)
    assert match, response.text[:500]
    return match.group(1)


def test_remote_search_rows_support_nested_hikcentral_visitor_info():
    rows = remote_rows({"list": [{"appointRecordId": "ap-8", "appointStartTime": "2026-12-20T00:00:00-03:00",
        "appointEndTime": "2026-12-21T23:59:59-03:00", "VisitorInfoList": [{"VisitorInfo": {
            "visitorId": "visitor-8", "visitorGivenName": "QA", "visitorFamilyName": "Hóspede",
            "visitorGroupName": "Hospedes Vale", "remark": "UH-808"}}]}]})

    assert rows == [{"appointment_id": "ap-8", "visitor_id": "visitor-8", "reservation_code": "",
        "first_name": "QA", "last_name": "Hóspede", "apartment": "UH-808",
        "visitor_group": "Hospedes Vale", "entry_at": "2026-12-20T00:00:00-03:00",
        "exit_at": "2026-12-21T23:59:59-03:00", "checkin_id": "", "status": ""}]


def test_first_setup_login_and_configuration_screen(db_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "test-session-key-long-enough-123456789")
    with TestClient(app) as client:
        page = client.get("/setup")
        assert page.status_code == 200
        response = client.post("/setup", data={"csrf": csrf_from(page),
            "username": "qa-admin", "password": "long-test-password"}, follow_redirects=False)
        assert response.status_code == 303
        settings = client.get("/settings")
        assert settings.status_code == 200
        assert "qa-secret" not in settings.text
        assert "qa-password" not in settings.text
        assert "HikCentral OpenAPI" in settings.text
        assert "API Renato / Expresso" in settings.text
        csrf = csrf_from(settings)
        saved = client.post("/settings", data={"csrf": csrf,
            "hik_url": "https://hik.example", "hik_key": "qa-key",
            "hik_secret": "qa-secret", "renato_cpf": "12345678900",
            "renato_password": "qa-password", "validity_start": "00:00:00",
            "validity_end": "23:59:59"}, follow_redirects=False)
        assert saved.status_code == 303
        settings = client.get("/settings")
        assert settings.status_code == 200
        monkeypatch.setattr(main, "renato", lambda: type("Lookup", (), {
            "lookup_code": lambda _self, code: {"reservation_code": code, "guest_name": "QA Teste",
                "guest_names": ["QA Teste"], "guest_count": 1, "apartment": "B-204",
                "checkin_date": "2026-12-20", "checkout_date": "2026-12-21", "nights": 1}})())
        lookup = client.post("/reservation/lookup", data={"csrf": csrf_from(settings),
            "reservation_code": "RSV-QA"})
        assert lookup.status_code == 200
        assert lookup.json()["guest_name"] == "QA Teste"


def test_default_visitor_group_is_selected_from_synced_hikcentral_groups(db_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "test-session-key-long-enough-123456789")
    from app.settings_store import get_values, set_values
    with TestClient(app) as client:
        setup = client.get("/setup")
        client.post("/setup", data={"csrf": csrf_from(setup), "username": "qa-groups",
                                     "password": "long-test-password"})
        set_values({"group:group-1": "Hóspedes Vale", "group:group-2": "Hóspedes Serra",
                    "preferred_group": "Hóspedes Serra"})

        settings = client.get("/settings")
        assert '<select name="preferred_group">' in settings.text
        assert 'value="Hóspedes Vale"' in settings.text
        assert 'value="Hóspedes Serra" selected' in settings.text
        assert '<input name="preferred_group"' not in settings.text

        saved = client.post("/settings", data={"csrf": csrf_from(settings),
            "preferred_group": "Hóspedes Vale"}, follow_redirects=False)
        assert saved.status_code == 303
        assert get_values()["preferred_group"] == "Hóspedes Vale"

        settings = client.get("/settings")
        rejected = client.post("/settings", data={"csrf": csrf_from(settings),
            "preferred_group": "Grupo que não veio do HikCentral"}, follow_redirects=False)
        assert rejected.status_code == 303
        assert get_values()["preferred_group"] == "Hóspedes Vale"

        settings = client.get("/settings")
        cleared = client.post("/settings", data={"csrf": csrf_from(settings),
            "preferred_group": ""}, follow_redirects=False)
        assert cleared.status_code == 303
        assert get_values()["preferred_group"] == ""


def test_settings_show_global_hikcentral_visitor_application_status(db_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "test-session-key-long-enough-123456789")
    fake = type("Hik", (), {"visitor_application_status": lambda _self: {
        "unapplied": 3, "failed": 2, "edited_unapplied": 1}})()
    monkeypatch.setattr(main, "hcp", lambda: fake)
    with TestClient(app) as client:
        setup = client.get("/setup")
        client.post("/setup", data={"csrf": csrf_from(setup), "username": "qa-status",
                                     "password": "test-password-123"})
        settings = client.get("/settings")
        assert "Verificar fila global de aplicação Visitor" in settings.text
        result = client.post("/settings/check-hikcentral-application",
                             data={"csrf": csrf_from(settings)}, follow_redirects=False)
        assert result.status_code == 303
        settings = client.get("/settings")
        assert "3 não aplicada(s)" in settings.text
        assert "2 falha(s)" in settings.text
        assert "1 editada(s) ainda não aplicada(s)" in settings.text
        assert "Não é o status de um visitante específico" in settings.text


def test_web_manual_registration_edit_replace_cancel_and_date_search(db_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "test-session-key-long-enough-123456789")
    hcp = FakeHikCentral()
    monkeypatch.setattr(main, "hcp", lambda: hcp)
    with TestClient(app) as client:
        setup = client.get("/setup")
        client.post("/setup", data={"csrf": csrf_from(setup), "username": "qa", "password": "test-password-123"})
        from app.settings_store import set_values
        set_values({"group:group-1": "Hospedes Vale",
                    "group:group-2": "Hospedes Serra",
                    "level:level-1": json.dumps({"id": "level-1", "name": "VISITANTE_VALE"}),
                    "validity_start": "08:00:00", "validity_end": "18:00:00"})
        register = client.get("/register")
        assert 'id="ticketDays"' in register.text
        assert 'id="openCamera"' in register.text and "getUserMedia" in register.text
        created_response = client.post("/register", data={
            "csrf": csrf_from(register), "submission_token": hidden_value(register, "submission_token"),
            "first_name": "QA", "last_name": "Hospede",
            "gender": "1",
            "visitor_group": "Hospedes Vale", "level_id": "level-1", "level_name": "VISITANTE_VALE",
            "apartment": "QA-201", "reservation_code": "QA-CODE", "entry_date": "2026-12-20",
            "exit_date": "2026-12-22", "card_number": "QA201"}, follow_redirects=False)
        assert created_response.status_code == 303
        record = get_record(1)
        assert record["visitor_id"] in hcp.profiles
        assert hcp.bookings[record["appointment_id"]]["start"] == "2026-12-20T08:00:00-03:00"
        assert hcp.bookings[record["appointment_id"]]["end"] == "2026-12-22T18:00:00-03:00"
        hcp.bookings["qa-before-entry"] = {"visitor_id": "qa-outsider-1",
            "start": "2026-12-19T08:00:00-03:00", "end": "2026-12-21T18:00:00-03:00",
            "visitor_info": {"visitorId": "qa-outsider-1", "visitorGivenName": "Fora",
                             "visitorFamilyName": "Entrada"}}
        hcp.bookings["qa-after-exit"] = {"visitor_id": "qa-outsider-2",
            "start": "2026-12-21T08:00:00-03:00", "end": "2026-12-23T18:00:00-03:00",
            "visitor_info": {"visitorId": "qa-outsider-2", "visitorGivenName": "Fora",
                             "visitorFamilyName": "Saida"}}

        edit = client.get("/records/1/edit")
        profile = client.post("/records/1/profile", data={"csrf": csrf_from(edit),
            "first_name": "QA-teste", "last_name": "Hospede-teste", "apartment": "QA-201-teste",
            "card_number": "QA201NEW"}, files={"photo": ("face.jpg", b"\xff\xd8\xffqa-face", "image/jpeg")},
            follow_redirects=False)
        assert profile.status_code == 303
        assert hcp.visitor_details(record["visitor_id"])["visitorGivenName"] == "QA-teste"
        assert hcp.visitor_details(record["visitor_id"])["remark"] == "QA-201-teste"
        assert hcp.visitor_details(record["visitor_id"])["cards"] == [{"cardNo": "QA201NEW"}]

        before_search = client.get("/records", params={"entry_from": "2026-12-20", "exit_to": "2026-12-22"})
        assert "QA-teste Hospede-teste" in before_search.text
        assert "Fora Entrada" not in before_search.text and "Fora Saida" not in before_search.text
        entry_search = client.get("/records", params={"entry_from": "2026-12-20"})
        assert "QA-teste Hospede-teste" in entry_search.text
        assert "Fora Entrada" not in entry_search.text
        assert hcp.calls[-1] == ("appointments", "2026-12-20T00:00:00-03:00",
                                 "2027-01-19T23:59:59-03:00")
        exit_search = client.get("/records", params={"exit_to": "2026-12-22"})
        assert "QA-teste Hospede-teste" in exit_search.text
        assert "Fora Saida" not in exit_search.text
        assert hcp.calls[-1] == ("appointments", "2026-11-22T00:00:00-03:00",
                                 "2026-12-22T23:59:59-03:00")
        edit = client.get("/records/1/edit")
        replacement = client.post("/records/1/reservation", data={"csrf": csrf_from(edit),
            "entry_date": "2026-12-21", "exit_date": "2026-12-23", "apartment": "QA-202",
            "visitor_group": "Hospedes Serra"},
            follow_redirects=False)
        assert replacement.status_code == 303
        record = get_record(1)
        assert record["appointment_id"] in hcp.bookings
        assert hcp.bookings[record["appointment_id"]]["start"] == "2026-12-21T08:00:00-03:00"
        assert hcp.bookings[record["appointment_id"]]["end"] == "2026-12-23T18:00:00-03:00"
        assert record["visitor_id"] in hcp.profiles
        assert record["visitor_group"] == "Hospedes Serra"
        assert hcp.visitor_details(record["visitor_id"])["visitorGroupName"] == "Hospedes Serra"
        assert client.get("/records", params={"entry_from": "2026-12-21", "exit_to": "2026-12-23"}).status_code == 200

        edit = client.get("/records/1/edit")
        cancelled = client.post("/records/1/cancel", data={"csrf": csrf_from(edit)}, follow_redirects=False)
        assert cancelled.status_code == 303
        assert get_record(1)["status"] == "cancelled"
        assert record["appointment_id"] not in hcp.bookings
        assert record["visitor_id"] in hcp.profiles


def test_web_registration_accepts_facial_photo_without_card(db_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "test-session-key-long-enough-123456789")
    hcp = FakeHikCentral()
    monkeypatch.setattr(main, "hcp", lambda: hcp)
    face = b"\xff\xd8\xff" + b"synthetic-face-jpeg"
    with TestClient(app) as client:
        setup = client.get("/setup")
        client.post("/setup", data={"csrf": csrf_from(setup), "username": "qa-face",
                                    "password": "test-password-123"})
        from app.settings_store import set_values
        set_values({"group:group-1": "Hospedes Vale",
                    "level:level-1": json.dumps({"id": "level-1", "name": "VISITANTE_VALE"})})
        register = client.get("/register")
        response = client.post("/register", data={
            "csrf": csrf_from(register), "submission_token": hidden_value(register, "submission_token"),
            "first_name": "QA", "last_name": "Facial",
            "gender": "2",
            "visitor_group": "Hospedes Vale", "level_id": "level-1", "level_name": "VISITANTE_VALE",
            "apartment": "QA-FACE", "entry_date": "2026-12-20", "exit_date": "2026-12-21",
            "card_number": ""}, files={"photo": ("face.jpg", face, "image/jpeg")}, follow_redirects=False)

        assert response.status_code == 303
        record = get_record(1)
        stored = hcp.visitor_details(record["visitor_id"])
        assert base64.b64decode(stored["faces"][0]["faceData"]) == face


def test_web_registration_replay_with_same_submission_token_creates_only_once(db_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "test-session-key-long-enough-123456789")
    hcp = FakeHikCentral()
    monkeypatch.setattr(main, "hcp", lambda: hcp)
    from app.settings_store import set_values
    set_values({"group:group-1": "Hospedes Vale",
                "level:level-1": json.dumps({"id": "level-1", "name": "VISITANTE_VALE"})})
    with TestClient(app) as client:
        setup = client.get("/setup")
        client.post("/setup", data={"csrf": csrf_from(setup), "username": "qa-replay",
                                     "password": "test-password-123"})
        register = client.get("/register")
        payload = {"csrf": csrf_from(register),
            "submission_token": hidden_value(register, "submission_token"),
            "first_name": "QA", "last_name": "Replay", "visitor_group": "Hospedes Vale",
            "gender": "1",
            "level_id": "level-1", "level_name": "VISITANTE_VALE", "apartment": "QA-REPLAY",
            "entry_date": "2026-12-20", "exit_date": "2026-12-20", "card_number": "QAREPLAY1"}

        first = client.post("/register", data=payload, follow_redirects=False)
        replay = client.post("/register", data=payload, follow_redirects=False)

        assert first.status_code == replay.status_code == 303
        assert first.headers["location"] == "/records"
        assert replay.headers["location"] == "/register"
        assert hcp.calls.count("create_appointment") == 1
        assert len(hcp.bookings) == 1
        warning = client.get("/register")
        assert "já foi enviado ou está em andamento" in warning.text
