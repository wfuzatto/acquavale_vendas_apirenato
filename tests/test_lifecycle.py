import base64

import pytest

from app.database import get_record, list_records
from app.database import connect
from app.flows import (FlowError, cancel_reservation, create_registration, edit_profile,
                       replace_reservation, validate_registration, apply_validity_times)
from tests.fakes import FakeHikCentral


def form(**overrides):
    data = {"first_name": "QA", "last_name": "Visitante", "gender": 1,
            "visitor_group": "Hospedes Vale", "level_id": "level-1",
            "level_name": "VISITANTE_VALE", "card_number": "QATEST123",
            "apartment": "QA-101", "reservation_code": "", "entry_date": "2026-12-20",
            "exit_date": "2026-12-22", "photo_bytes": b""}
    data.update(overrides)
    return data


def test_full_lifecycle_create_edit_replace_cancel_and_search(db_path):
    hcp = FakeHikCentral()
    actor = "qa-admin"
    data = validate_registration(form(photo_bytes=b"\xff\xd8\xffinitial-face"))

    created = create_registration(hcp, data, actor)
    record = get_record(created["record_id"])
    assert record["visitor_id"] == created["visitor_id"]
    assert record["appointment_id"] == created["appointment_id"]
    assert record["status"] == "confirmed"
    assert hcp.find_appointment(record["appointment_id"], record["entry_at"],
                                record["exit_at"], record["visitor_id"])
    created_profile = hcp.visitor_details(record["visitor_id"])
    assert created_profile["cards"] == [{"cardNo": "QATEST123"}]
    assert base64.b64decode(created_profile["faces"][0]["faceData"]) == b"\xff\xd8\xffinitial-face"

    # Basic profile edit remains independent of a reservation and updates Visitor Information.
    edited = edit_profile(hcp, record, "QA-TROCA", "Visitante-TROCA", "QA-101-TROCA")
    assert hcp.visitor_details(record["visitor_id"])["visitorGivenName"] == "QA-TROCA"
    assert hcp.visitor_details(record["visitor_id"])["remark"] == "QA-101-TROCA"
    assert edited["first_name"] == "QA-TROCA"
    record = get_record(record["id"])

    replaced = replace_reservation(hcp, record, "2026-12-21", "2026-12-23", "QA-102", actor,
                                   visitor_group="Hospedes Serra", level_id="level-2",
                                   level_name="VISITANTE_SERRA")
    assert replaced["visitor_id"] == record["visitor_id"]
    assert replaced["visitor_group"] == "Hospedes Serra"
    assert hcp.visitor_details(record["visitor_id"])["visitorGroupName"] == "Hospedes Serra"
    assert hcp.bookings[replaced["appointment_id"]]["level"] == {
        "id": "level-2", "name": "VISITANTE_SERRA"}
    assert replaced["appointment_id"] != record["appointment_id"]
    assert record["appointment_id"] not in hcp.bookings
    assert replaced["appointment_id"] in hcp.bookings
    assert hcp.calls.count("update_appointment") == 1
    assert hcp.calls.count("delete_appointment") == 0
    saved = get_record(record["id"])
    assert saved["appointment_id"] == replaced["appointment_id"]
    assert saved["apartment"] == "QA-102"

    # Entry and exit filters constrain their respective dates, not period overlap.
    assert list_records(start="2026-12-21")
    assert list_records(start="2026-12-22") == []
    assert list_records(end="2026-12-23")
    assert list_records(end="2026-12-22") == []

    cancel_reservation(hcp, saved, actor)
    assert replaced["appointment_id"] not in hcp.bookings
    after = get_record(record["id"])
    assert after["status"] == "cancelled"
    assert record["visitor_id"] in hcp.profiles

    # Profile editing remains available after cancelling its only appointment.
    edited_without_reservation = edit_profile(hcp, after, "QA-Sem", "Reserva", "QA-101-final")
    assert edited_without_reservation["status"] == "cancelled"
    assert edited_without_reservation["appointment_id"] not in hcp.bookings
    assert hcp.visitor_details(record["visitor_id"])["visitorGivenName"] == "QA-Sem"
    assert get_record(record["id"])["apartment"] == "QA-101-final"
    with connect() as db:
        operation = db.execute("SELECT stage FROM operations WHERE action='edit_profile' ORDER BY created_at DESC LIMIT 1").fetchone()
    assert operation["stage"] == "confirmed"


def test_registration_requires_credential_and_valid_period():
    with pytest.raises(FlowError, match="pulseira ou uma foto"):
        validate_registration(form(card_number=""))
    with pytest.raises(FlowError, match="saída não pode"):
        validate_registration(form(exit_date="2026-12-19"))


def test_ticket_duration_is_one_to_nine_inclusive_calendar_days():
    one_day = validate_registration(form(entry_date="2026-12-20", exit_date="2026-12-20"))
    nine_days = validate_registration(form(entry_date="2026-12-20", exit_date="2026-12-28"))
    assert one_day["entry_at"][:10] == one_day["exit_at"][:10]
    assert nine_days["exit_at"][:10] == "2026-12-28"
    with pytest.raises(FlowError, match="1 a 9 dias"):
        validate_registration(form(entry_date="2026-12-20", exit_date="2026-12-29"))


def test_nfc_reader_value_is_sent_as_text_without_numeric_conversion(db_path):
    hcp = FakeHikCentral()
    reader_value = "001234567890"
    data = validate_registration(form(card_number=reader_value))
    assert data["card_number"] == reader_value
    created = create_registration(hcp, data, "qa")
    assert hcp.person_info(created["visitor_id"])["cards"] == [{"cardNo": reader_value}]


def test_reservation_replacement_rejects_more_than_nine_days_without_remote_writes(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    original_appointments = dict(hcp.bookings)
    with pytest.raises(FlowError, match="1 a 9 dias"):
        replace_reservation(hcp, record, "2026-12-21", "2026-12-30", "QA-102", "qa")
    assert hcp.bookings == original_appointments
    assert "delete_appointment" not in hcp.calls


def test_create_response_lost_is_reconciled_without_duplicate(db_path):
    hcp = FakeHikCentral()
    hcp.create_mode = "response_lost"
    created = create_registration(hcp, validate_registration(form()), "qa")
    assert created["appointment_id"] in hcp.bookings
    assert len(hcp.bookings) == 1
    assert len(hcp.profiles) == 1


def test_create_journals_recovery_if_local_save_fails(db_path, monkeypatch):
    import app.flows as flows

    hcp = FakeHikCentral()
    monkeypatch.setattr(flows, "save_record", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("disk full")))
    with pytest.raises(FlowError, match="Não repita o cadastro"):
        create_registration(hcp, validate_registration(form()), "qa")
    assert len(hcp.bookings) == 1
    with connect() as db:
        operation = db.execute("SELECT stage,visitor_id,appointment_id FROM operations WHERE action='create'").fetchone()
    assert operation["stage"] == "recovery_required"
    assert operation["visitor_id"] in hcp.profiles
    assert operation["appointment_id"] in hcp.bookings


def test_profile_update_timeout_is_journaled_uncertain_without_blind_retry(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    calls_before = hcp.calls.count("update_person")
    hcp.profile_update_mode = "response_lost"

    with pytest.raises(FlowError, match="não foi confirmada"):
        edit_profile(hcp, record, "QA-Novo", "Visitante", "QA-101", "qa")

    assert hcp.calls.count("update_person") == calls_before + 1
    assert hcp.visitor_details(record["visitor_id"])["visitorGivenName"] == "QA-Novo"
    assert get_record(record["id"])["first_name"] == "QA"
    with connect() as db:
        operation = db.execute("SELECT stage FROM operations WHERE action='edit_profile' ORDER BY created_at DESC LIMIT 1").fetchone()
    assert operation["stage"] == "uncertain"


@pytest.mark.parametrize(
    ("hidden_field", "overrides", "error_text", "operation_error"),
    [
        ("hide_cards_in_readback", {}, "não confirmou o cartão", "visitor_card_readback_mismatch"),
        ("hide_faces_in_readback", {"card_number": "", "photo_bytes": b"\xff\xd8\xffqa-face"},
         "não confirmou a foto facial", "visitor_face_readback_mismatch"),
    ],
)
def test_create_does_not_confirm_when_hikcentral_omits_credentials(
        db_path, hidden_field, overrides, error_text, operation_error):
    hcp = FakeHikCentral()
    setattr(hcp, hidden_field, True)
    data = validate_registration(form(**overrides))

    with pytest.raises(FlowError, match=error_text):
        create_registration(hcp, data, "qa")

    assert list_records() == []
    with connect() as db:
        operation = db.execute(
            "SELECT stage,error FROM operations WHERE action='create' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert operation["stage"] == "uncertain"
    assert operation["error"] == operation_error


def test_profile_update_can_replace_card_and_face_without_touching_reservation(db_path):
    import base64
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form(card_number="NFCOLD")), "qa")
    record = get_record(created["record_id"])
    appointment_id = record["appointment_id"]
    face = b"\xff\xd8\xffqa-face"
    edit_profile(hcp, record, "QA", "Visitante", "QA-101", "qa",
                 card_number="NFCNEW", photo_bytes=face)
    profile = hcp.visitor_details(record["visitor_id"])
    assert profile["cards"] == [{"cardNo": "NFCNEW"}]
    assert base64.b64decode(profile["faces"][0]["faceData"]) == face
    assert appointment_id in hcp.bookings
    assert hcp.calls.count("delete_appointment") == 0


def test_configured_daily_access_window_is_used_for_both_dates():
    data = validate_registration(form(entry_date="2026-12-20", exit_date="2026-12-22"))
    configured = apply_validity_times(data, "07:30", "18:15")
    assert configured["entry_at"] == "2026-12-20T07:30:00-03:00"
    assert configured["exit_at"] == "2026-12-22T18:15:00-03:00"


def test_replacement_uses_configured_ticket_window(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    replaced = replace_reservation(
        hcp, record, "2026-12-23", "2026-12-24", "QA-102", "qa",
        ticket_rules=[{"days": 2, "start": "09:00", "end": "17:00"}],
    )
    booking = hcp.bookings[replaced["appointment_id"]]
    assert booking["start"] == "2026-12-23T09:00:00-03:00"
    assert booking["end"] == "2026-12-24T17:00:00-03:00"


def test_validity_window_rejects_timezone_and_fractional_seconds():
    data = validate_registration(form())
    with pytest.raises(FlowError, match="horários válidos"):
        apply_validity_times(data, "07:30:00+03:00", "18:15:00")
    with pytest.raises(FlowError, match="horários válidos"):
        apply_validity_times(data, "07:30:00.5", "18:15:00")


def test_cancel_refuses_when_reservation_cannot_be_confirmed(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    hcp.bookings.clear()
    with pytest.raises(FlowError, match="não foi confirmada"):
        cancel_reservation(hcp, get_record(created["record_id"]), "qa")


@pytest.mark.parametrize("action", ["cancel", "replace"])
def test_cancel_and_replace_fail_closed_when_appointment_precheck_is_unavailable(db_path, action):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])

    def fail_to_read(*_args):
        raise TimeoutError("simulated HikCentral outage")

    hcp.find_appointment = fail_to_read
    if action == "cancel":
        with pytest.raises(FlowError, match="nenhuma alteração foi feita"):
            cancel_reservation(hcp, record, "qa")
        operation_action = "cancel_reservation"
    else:
        with pytest.raises(FlowError, match="nada foi alterado"):
            replace_reservation(hcp, record, "2026-12-21", "2026-12-23", "QA-102", "qa")
        operation_action = "replace_reservation"

    assert record["appointment_id"] in hcp.bookings
    assert "delete_appointment" not in hcp.calls
    assert "update_appointment" not in hcp.calls
    assert "create_reservation_for_visitor" not in hcp.calls
    with connect() as db:
        operation = db.execute("SELECT stage,error FROM operations WHERE action=? ORDER BY created_at DESC LIMIT 1",
                               (operation_action,)).fetchone()
    assert operation["stage"] == "blocked"
    assert operation["error"] in {"appointment_precheck_failed", "old_appointment_precheck_failed"}


def test_cancel_and_replace_refuse_hikcentral_checkin_or_nonpending_status(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    hcp.visitor_status_code = "3"
    with pytest.raises(FlowError, match="check-in efetuado"):
        cancel_reservation(hcp, record, "qa")
    with pytest.raises(FlowError, match="check-in efetuado"):
        replace_reservation(hcp, record, "2026-12-21", "2026-12-23", "QA-102", "qa")
    assert record["appointment_id"] in hcp.bookings
    assert len([call for call in hcp.calls if call == "delete_appointment"]) == 0
    assert hcp.calls.count("update_appointment") == 0
    with connect() as db:
        operation = db.execute("SELECT stage FROM operations WHERE action='replace_reservation' ORDER BY created_at DESC LIMIT 1").fetchone()
    assert operation["stage"] == "blocked"


def test_cancel_blocks_when_hikcentral_status_is_not_reserved(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    hcp.visitor_status_code = "8"
    with pytest.raises(FlowError, match="aguardando aprovação"):
        cancel_reservation(hcp, record, "qa")
    assert record["appointment_id"] in hcp.bookings


def test_cancel_fails_closed_when_hikcentral_status_cannot_be_read(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    hcp.bookings[record["appointment_id"]].pop("appointStatus")
    with pytest.raises(FlowError, match="estado da reserva"):
        cancel_reservation(hcp, record, "qa")
    assert record["appointment_id"] in hcp.bookings


def test_future_reservation_can_be_cancelled_when_point_in_time_status_is_minus_one(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    hcp.visitor_status_code = "-1"
    cancel_reservation(hcp, record, "qa")
    assert record["appointment_id"] not in hcp.bookings
    assert record["visitor_id"] in hcp.profiles
    assert hcp.calls.count("delete_appointment") == 1


def test_cancel_requires_exact_visitor_profile_readback(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    hcp.profiles[record["visitor_id"]]["remark"] = "ALTERADO NO HIKCENTRAL"

    with pytest.raises(FlowError, match="Visitor Information"):
        cancel_reservation(hcp, record, "qa")

    assert record["appointment_id"] not in hcp.bookings
    assert get_record(record["id"])["status"] == "confirmed"
    with connect() as db:
        operation = db.execute("SELECT stage FROM operations WHERE action='cancel_reservation'").fetchone()
    assert operation["stage"] == "cancelled_profile_unverified"


def test_cancel_journals_recovery_if_local_status_save_fails(db_path, monkeypatch):
    from contextlib import contextmanager
    import app.flows as flows

    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])

    @contextmanager
    def failed_transaction():
        raise RuntimeError("database unavailable")
        yield

    monkeypatch.setattr(flows, "transaction", failed_transaction)
    with pytest.raises(FlowError, match="Não repita o cancelamento"):
        cancel_reservation(hcp, record, "qa")

    assert record["appointment_id"] not in hcp.bookings
    assert record["visitor_id"] in hcp.profiles
    assert get_record(record["id"])["status"] == "confirmed"
    with connect() as db:
        operation = db.execute("SELECT stage FROM operations WHERE action='cancel_reservation'").fetchone()
    assert operation["stage"] == "recovery_required"


def test_lost_replacement_response_is_reconciled_without_duplicate(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    hcp.replacement_mode = "response_lost"
    replaced = replace_reservation(hcp, record, "2026-12-21", "2026-12-23", "QA-102", "qa")
    assert replaced["appointment_id"] in hcp.bookings
    assert record["appointment_id"] not in hcp.bookings
    assert len(hcp.bookings) == 1
    with connect() as db:
        op = db.execute("SELECT stage FROM operations WHERE action='replace_reservation' ORDER BY created_at DESC LIMIT 1").fetchone()
    assert op["stage"] == "confirmed"


def test_replacement_journals_recovery_if_local_save_fails(db_path, monkeypatch):
    import app.flows as flows

    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    monkeypatch.setattr(flows, "save_record", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("disk full")))

    with pytest.raises(FlowError, match="Não repita; reconcilie"):
        replace_reservation(hcp, record, "2026-12-21", "2026-12-23", "QA-102", "qa")

    assert record["appointment_id"] not in hcp.bookings
    assert len(hcp.bookings) == 1
    with connect() as db:
        operation = db.execute("SELECT stage,appointment_id FROM operations WHERE action='replace_reservation'").fetchone()
    assert operation["stage"] == "recovery_required"
    assert operation["appointment_id"] in hcp.bookings
    assert get_record(record["id"])["appointment_id"] == record["appointment_id"]


def test_operation_journal_never_stores_card_or_photo_bytes(db_path):
    hcp = FakeHikCentral()
    data = validate_registration(form(photo_bytes=b"\xff\xd8\xff" + b"x" * 20,
                                      reservation_code="PRIVATE-CODE"))
    created = create_registration(hcp, data, "qa")
    with connect() as db:
        row = db.execute("SELECT requested_json FROM operations WHERE action='create'").fetchone()
    assert "QATEST123" not in row["requested_json"]
    assert "faceData" not in row["requested_json"]
    assert "binary omitted" not in row["requested_json"]
    assert "PRIVATE-CODE" not in row["requested_json"]


def test_failed_replacement_keeps_original_reservation_active(db_path):
    hcp = FakeHikCentral()
    created = create_registration(hcp, validate_registration(form()), "qa")
    record = get_record(created["record_id"])
    hcp.replacement_mode = "fail_before_create"
    with pytest.raises(FlowError, match="reserva original continua ativa"):
        replace_reservation(hcp, record, "2026-12-21", "2026-12-23", "QA-102", "qa")
    restored = get_record(record["id"])
    assert restored["status"] == "confirmed"
    assert restored["appointment_id"] == record["appointment_id"]
    assert restored["appointment_id"] in hcp.bookings
    assert len(hcp.bookings) == 1
