from __future__ import annotations

import base64
import re
import uuid
from datetime import date, datetime, time, timezone

from .database import now_iso, operation_create, operation_update, save_record, transaction


class FlowError(RuntimeError):
    pass


VISITOR_STATUS_NAMES = {
    "-1": "indefinido", "0": "reservado", "1": "expirado", "2": "visitado",
    "3": "check-in efetuado", "4": "check-out efetuado", "5": "check-out automático",
    "6": "check-out por autoatendimento", "7": "fora do prazo sem check-out",
    "8": "aguardando aprovação", "9": "reserva recusada",
}


def parse_daily_time(value: str) -> time:
    parsed = time.fromisoformat(str(value))
    if parsed.tzinfo is not None or parsed.microsecond:
        raise ValueError("Use horário local HH:MM ou HH:MM:SS, sem fuso ou frações.")
    return parsed


def ensure_reservation_is_pending(hcp, record: dict) -> None:
    visit_time = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    try:
        status = str(hcp.visitor_status(record["visitor_id"], visit_time))
    except Exception as exc:
        raise FlowError("Não foi possível confirmar o status atual no HikCentral; a reserva não foi alterada.") from exc
    if status != "0":
        label = VISITOR_STATUS_NAMES.get(status, f"status {status}")
        raise FlowError(f"Só é possível alterar ou cancelar reserva pendente sem check-in. Status atual: {label}.")


def visitor_profile_matches(profile: dict, record: dict) -> bool:
    expected = (str(record.get("first_name") or "").strip(),
                str(record.get("last_name") or "").strip(),
                str(record.get("visitor_group") or "").strip(),
                str(record.get("apartment") or "").strip())
    actual = (str(profile.get("visitorGivenName") or "").strip(),
              str(profile.get("visitorFamilyName") or "").strip(),
              str(profile.get("visitorGroupName") or "").strip(),
              str(profile.get("remark") or "").strip())
    return str(profile.get("visitorId") or "") == str(record.get("visitor_id") or "") and actual == expected


def apply_validity_times(data: dict, start_time: str = "00:00:00",
                         end_time: str = "23:59:59") -> dict:
    try:
        start = parse_daily_time(start_time)
        end = parse_daily_time(end_time)
        entry_day = date.fromisoformat(data["entry_at"][:10])
        exit_day = date.fromisoformat(data["exit_at"][:10])
    except (ValueError, KeyError, TypeError) as exc:
        raise FlowError("Configure horários válidos de entrada e saída.") from exc
    return {**data,
            "entry_at": datetime.combine(entry_day, start).isoformat(timespec="seconds") + "-03:00",
            "exit_at": datetime.combine(exit_day, end).isoformat(timespec="seconds") + "-03:00"}


def validate_registration(form: dict) -> dict:
    first = str(form.get("first_name") or "").strip()
    last = str(form.get("last_name") or "").strip()
    group = str(form.get("visitor_group") or "").strip()
    level_id, level_name = str(form.get("level_id") or "").strip(), str(form.get("level_name") or "").strip()
    card = re.sub(r"\s+", "", str(form.get("card_number") or ""))
    apartment = str(form.get("apartment") or "").strip()
    code = str(form.get("reservation_code") or "").strip()
    start, end = str(form.get("entry_date") or ""), str(form.get("exit_date") or "")
    try:
        date.fromisoformat(start)
        date.fromisoformat(end)
    except ValueError as exc:
        raise FlowError("Informe as datas no formato AAAA-MM-DD.") from exc
    if end < start:
        raise FlowError("A saída não pode ser anterior à entrada.")
    access_days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if not 1 <= access_days <= 9:
        raise FlowError("O ingresso deve cobrir de 1 a 9 dias, contando as datas de entrada e saída.")
    if not first or not last or not group or not level_id or not level_name:
        raise FlowError("Preencha nome, sobrenome, grupo Visitor e nível de acesso.")
    if len(first) > 64 or len(last) > 64 or len(apartment) > 128 or len(code) > 100:
        raise FlowError("Um dos campos excedeu o tamanho permitido.")
    if card and not re.fullmatch(r"[A-Za-z0-9]{1,32}", card):
        raise FlowError("A pulseira deve ter de 1 a 32 caracteres alfanuméricos.")
    photo = form.get("photo_bytes") or b""
    if photo and len(photo) > 2_000_000:
        raise FlowError("A foto deve ter até 2 MB.")
    if not card and not photo:
        raise FlowError("Informe pulseira ou uma foto facial.")
    if photo and not photo.startswith(b"\xff\xd8\xff"):
        raise FlowError("Envie uma foto JPEG válida.")
    return {"first_name": first, "last_name": last, "visitor_group": group,
            "level_id": level_id, "level_name": level_name, "card_number": card,
            "apartment": apartment, "reservation_code": code,
            "entry_at": f"{start}T00:00:00-03:00",
            "exit_at": f"{end}T23:59:59-03:00", "photo_bytes": photo}


def visitor_info(data: dict, *, include_visitor_id: str = "") -> dict:
    result = {"visitorGivenName": data["first_name"], "visitorFamilyName": data["last_name"],
              "visitorGroupName": data["visitor_group"], "remark": data.get("apartment", ""),
              "gender": 0, "companyName": "Vale", "certificateType": 111,
              "certificateNo": "", "accessInfo": {"electrostaticDetectionType": 0,
                                                       "qrCodeValidNum": 0}}
    if include_visitor_id:
        result["visitorId"] = str(include_visitor_id)
    if data.get("card_number"):
        result["cards"] = [{"cardNo": data["card_number"]}]
    if data.get("photo_bytes"):
        result["faces"] = [{"faceData": base64.b64encode(data["photo_bytes"]).decode("ascii")}]
    return result


def create_registration(hcp, data: dict, actor: str) -> dict:
    op_id = uuid.uuid4().hex
    wire = {**data, "visitor_info": visitor_info(data)}
    operation_create(op_id, "create", "appointment_inflight", actor, wire)
    try:
        appointment_id, visitor_id = hcp.create_appointment(wire, {"id": data["level_id"], "name": data["level_name"]})
    except Exception as exc:
        operation_update(op_id, "uncertain", error=str(exc))
        raise FlowError("Criação não confirmada. Consulte o HikCentral antes de tentar novamente.") from exc
    operation_update(op_id, "appointment_created", visitor_id=visitor_id, appointment_id=appointment_id)
    try:
        observed = hcp.find_appointment(appointment_id, data["entry_at"], data["exit_at"], visitor_id)
    except Exception as exc:
        operation_update(op_id, "uncertain", error=str(exc))
        raise FlowError("HikCentral recebeu a solicitação, mas a conferência falhou. Não repita ainda.") from exc
    if not observed:
        operation_update(op_id, "uncertain", error="appointment_readback_missing")
        raise FlowError("A reserva não foi localizada na conferência do HikCentral. Não repita ainda.")
    try:
        profile = hcp.visitor_details(visitor_id)
    except Exception as exc:
        operation_update(op_id, "uncertain", error=f"visitor_readback_failed: {exc}")
        raise FlowError("A reserva foi localizada, mas Visitor Information não pôde ser conferido. Não repita ainda.") from exc
    expected_profile = data["first_name"], data["last_name"], data["visitor_group"], data["apartment"]
    actual_profile = (str(profile.get("visitorGivenName") or "").strip(),
                      str(profile.get("visitorFamilyName") or "").strip(),
                      str(profile.get("visitorGroupName") or "").strip(),
                      str(profile.get("remark") or "").strip())
    if (str(profile.get("visitorId") or "") != str(visitor_id)
            or actual_profile != expected_profile):
        operation_update(op_id, "uncertain", error="visitor_readback_mismatch")
        raise FlowError("Visitor Information não corresponde aos dados enviados. Não repita; revise no HikCentral.")
    expected_card = str(data.get("card_number") or "").strip()
    if expected_card:
        observed_cards = profile.get("cards") or []
        if not any(str(card.get("cardNo") or "").strip() == expected_card
                   for card in observed_cards if isinstance(card, dict)):
            operation_update(op_id, "uncertain", error="visitor_card_readback_mismatch")
            raise FlowError("O HikCentral não confirmou o cartão enviado. Não repita o cadastro; revise Visitor Information.")
    expected_face = (base64.b64encode(data["photo_bytes"]).decode("ascii")
                     if data.get("photo_bytes") else "")
    if expected_face:
        observed_faces = profile.get("faces") or []
        if not any(str(face.get("faceData") or "") == expected_face
                   for face in observed_faces if isinstance(face, dict)):
            operation_update(op_id, "uncertain", error="visitor_face_readback_mismatch")
            raise FlowError("O HikCentral não confirmou a foto facial enviada. Não repita o cadastro; revise Visitor Information.")
    saved = {**data, "visitor_id": visitor_id, "appointment_id": appointment_id,
             "status": "confirmed"}
    try:
        record_id = save_record(saved, actor)
    except Exception as exc:
        operation_update(op_id, "recovery_required", visitor_id=visitor_id,
                         appointment_id=appointment_id, error=f"local_persist_failed: {exc}")
        raise FlowError(f"HikCentral confirmou Visitor {visitor_id} e reserva {appointment_id}, mas o histórico local falhou. Não repita o cadastro; reconcilie a operação.") from exc
    operation_update(op_id, "confirmed")
    return {"record_id": record_id, **saved}


def edit_profile(hcp, record: dict, first: str, last: str, apartment: str | None = None,
                 actor: str = "system", *, card_number: str = "",
                 photo_bytes: bytes = b"") -> dict:
    first, last = first.strip(), last.strip()
    if not first or not last or len(first) > 64 or len(last) > 64:
        raise FlowError("Nome e sobrenome são obrigatórios (até 64 caracteres).")
    apartment = str(record.get("apartment", "") if apartment is None else apartment).strip()
    if len(apartment) > 128:
        raise FlowError("Apartamento/Remark aceita até 128 caracteres.")
    card_number = re.sub(r"\s+", "", str(card_number or ""))
    if card_number and not re.fullmatch(r"[A-Za-z0-9]{1,32}", card_number):
        raise FlowError("A pulseira deve ter de 1 a 32 caracteres alfanuméricos.")
    if photo_bytes and len(photo_bytes) > 2_000_000:
        raise FlowError("A foto deve ter até 2 MB.")
    if photo_bytes and not photo_bytes.startswith(b"\xff\xd8\xff"):
        raise FlowError("Envie uma foto JPEG válida.")
    # Person update is independent of any appointment. Journal before the remote write;
    # after a timeout, the operator must reconcile rather than blindly replay the POST.
    op_id = uuid.uuid4().hex
    requested = {"first_name": first, "last_name": last, "apartment": apartment}
    operation_create(op_id, "edit_profile", "profile_update_inflight", actor,
                     requested, previous=record, visitor_id=record["visitor_id"],
                     appointment_id=record.get("appointment_id", ""))
    try:
        hcp.update_person(record["visitor_id"], first, last, apartment,
                          card_number=card_number or None,
                          face_bytes=photo_bytes or None)
    except Exception as exc:
        operation_update(op_id, "uncertain", error=str(exc))
        raise FlowError("A edição foi enviada, mas não foi confirmada. Consulte Visitor Information antes de tentar novamente.") from exc
    operation_update(op_id, "profile_remote_confirmed")
    updated = {**record, "first_name": first, "last_name": last, "apartment": apartment}
    try:
        save_record(updated, actor, int(record["id"]))
    except Exception as exc:
        operation_update(op_id, "recovery_required", error=f"local_persist_failed: {exc}")
        raise FlowError("Visitor Information foi confirmado no HikCentral, mas o histórico local não foi atualizado.") from exc
    operation_update(op_id, "confirmed")
    return updated


def replace_reservation(hcp, record: dict, new_entry: str, new_exit: str,
                        apartment: str, actor: str, *, start_time: str = "00:00:00",
                        end_time: str = "23:59:59", visitor_group: str | None = None) -> dict:
    try:
        date.fromisoformat(new_entry)
        date.fromisoformat(new_exit)
    except ValueError as exc:
        raise FlowError("Informe datas válidas no formato AAAA-MM-DD.") from exc
    if new_exit < new_entry:
        raise FlowError("A saída não pode ser anterior à entrada.")
    access_days = (date.fromisoformat(new_exit) - date.fromisoformat(new_entry)).days + 1
    if not 1 <= access_days <= 9:
        raise FlowError("A nova reserva deve cobrir de 1 a 9 dias, contando as datas de entrada e saída.")
    if len(apartment.strip()) > 128:
        raise FlowError("Apartamento/Remark aceita até 128 caracteres.")
    visitor_group = str(visitor_group or record.get("visitor_group") or "").strip()
    if not visitor_group or len(visitor_group) > 64:
        raise FlowError("Selecione um grupo Visitor válido para a nova reserva.")
    old = dict(record)
    op_id = uuid.uuid4().hex
    requested = apply_validity_times({**old, "entry_at": f"{new_entry}T00:00:00-03:00",
                                      "exit_at": f"{new_exit}T23:59:59-03:00"},
                                     start_time, end_time)
    requested["apartment"] = apartment.strip()
    requested["visitor_group"] = visitor_group
    operation_create(op_id, "replace_reservation", "replacement_started", actor,
                     requested, previous=old, visitor_id=old["visitor_id"], appointment_id=old["appointment_id"])
    try:
        existing = hcp.find_appointment(old["appointment_id"], old["entry_at"],
                                        old["exit_at"], old["visitor_id"])
    except Exception as exc:
        operation_update(op_id, "blocked", error="old_appointment_precheck_failed")
        raise FlowError("Não foi possível confirmar a reserva antiga no HikCentral; nada foi alterado.") from exc
    if not existing:
        operation_update(op_id, "blocked", error="old_appointment_not_confirmed")
        raise FlowError("A reserva antiga não foi confirmada no HikCentral; nada foi alterado.")
    try:
        ensure_reservation_is_pending(hcp, old)
    except FlowError as exc:
        operation_update(op_id, "blocked", error=str(exc))
        raise
    try:
        old_info = hcp.visitor_details(old["visitor_id"])
    except Exception as exc:
        operation_update(op_id, "blocked", error="visitor_information_not_confirmed")
        raise FlowError("Visitor Information não foi confirmado; nada foi alterado.") from exc
    try:
        hcp.delete_appointment(old["appointment_id"])
        if hcp.find_appointment(old["appointment_id"], old["entry_at"], old["exit_at"], old["visitor_id"]):
            raise FlowError("O HikCentral ainda retorna a reserva anterior; nenhuma nova foi criada.")
    except Exception as exc:
        operation_update(op_id, "uncertain", error=str(exc))
        if isinstance(exc, FlowError):
            raise
        raise FlowError("Exclusão da reserva antiga não confirmada. Consulte antes de continuar.") from exc
    operation_update(op_id, "old_deleted")
    replacement_info = dict(old_info)
    replacement_info["remark"] = requested["apartment"]
    replacement_info["visitorGroupName"] = requested["visitor_group"]
    replacement = {**old, **requested, "visitor_info": replacement_info}
    try:
        new_id = hcp.create_reservation_for_visitor(replacement, {"id": old["level_id"], "name": old["level_name"]})
        operation_update(op_id, "replacement_created", appointment_id=new_id)
        if not hcp.find_appointment(new_id, requested["entry_at"], requested["exit_at"], old["visitor_id"]):
            raise FlowError("A nova reserva não foi confirmada por leitura.")
        profile = hcp.visitor_details(old["visitor_id"])
        if (str(profile.get("remark") or "").strip() != requested["apartment"]
                or str(profile.get("visitorGroupName") or "").strip() != requested["visitor_group"]):
            raise FlowError("A nova reserva foi criada, mas o grupo Visitor ou apartamento/Remark não confirmou.")
    except Exception as exc:
        # Reconcile before any retry: the POST might have succeeded even if its response was lost.
        try:
            matches = hcp.find_appointment_by_period(requested["entry_at"], requested["exit_at"], old["visitor_id"])
        except Exception as check_exc:
            operation_update(op_id, "recovery_required", error=f"{exc}; reconcile: {check_exc}")
            raise FlowError("A reserva antiga foi excluída e a nova está incerta. Não repita; operação requer conferência manual.") from check_exc
        if len(matches) == 1:
            new_id = str(matches[0].get("appointRecordId") or matches[0].get("appointID") or matches[0].get("appointId") or "")
            if new_id:
                operation_update(op_id, "replacement_created", appointment_id=new_id)
                try:
                    recovered_profile = hcp.visitor_details(old["visitor_id"])
                except Exception as check_exc:
                    operation_update(op_id, "recovery_required", error=f"{exc}; profile readback: {check_exc}")
                    raise FlowError("Nova reserva localizada, mas o Visitor Information está sem confirmação.") from check_exc
                if (str(recovered_profile.get("remark") or "").strip() != requested["apartment"]
                        or str(recovered_profile.get("visitorGroupName") or "").strip() != requested["visitor_group"]):
                    operation_update(op_id, "recovery_required", error="replacement_profile_fields_not_confirmed")
                    raise FlowError("Nova reserva localizada, mas o grupo Visitor ou apartamento/Remark não confirmou.") from exc
            else:
                operation_update(op_id, "recovery_required", error="new_appointment_id_missing")
                raise FlowError("Nova reserva localizada sem ID confiável. Operação requer conferência manual.") from exc
        elif len(matches) > 1:
            operation_update(op_id, "recovery_required", error="multiple_matching_replacements")
            raise FlowError("Mais de uma reserva nova foi localizada. Operação requer conferência manual.") from exc
        else:
            try:
                restored_id = hcp.create_reservation_for_visitor(
                    {**old, "visitor_info": old_info},
                    {"id": old["level_id"], "name": old["level_name"]})
                restored = hcp.find_appointment(restored_id, old["entry_at"], old["exit_at"], old["visitor_id"])
            except Exception as restore_exc:
                operation_update(op_id, "recovery_required", error=f"{exc}; restore: {restore_exc}")
                raise FlowError("A reserva nova falhou e a reserva anterior não pôde ser reconstituída; operação requer revisão manual.") from restore_exc
            if not restored:
                operation_update(op_id, "recovery_required", error="restored_old_not_confirmed")
                raise FlowError("A reserva nova falhou e a reserva anterior não foi confirmada após restauração.") from exc
            save_record({**old, "appointment_id": restored_id, "status": "confirmed"}, actor, int(old["id"]))
            operation_update(op_id, "recovered_old", appointment_id=restored_id, error=str(exc))
            raise FlowError("A nova reserva falhou; a reserva anterior foi recriada e confirmada.") from exc
    saved = {**requested, "visitor_id": old["visitor_id"], "appointment_id": new_id,
             "checkin_id": old.get("checkin_id", ""), "status": "confirmed"}
    try:
        save_record(saved, actor, int(old["id"]))
    except Exception as exc:
        operation_update(op_id, "recovery_required", appointment_id=new_id,
                         error=f"local_persist_failed: {exc}")
        raise FlowError(f"HikCentral confirmou a nova reserva {new_id}, mas o histórico local falhou. Não repita; reconcilie a operação.") from exc
    operation_update(op_id, "confirmed")
    return {**old, **saved}


def cancel_reservation(hcp, record: dict, actor: str) -> None:
    op_id = uuid.uuid4().hex
    operation_create(op_id, "cancel_reservation", "cancel_started", actor, {},
                     previous=record, visitor_id=record["visitor_id"], appointment_id=record["appointment_id"])
    try:
        existing = hcp.find_appointment(record["appointment_id"], record["entry_at"],
                                        record["exit_at"], record["visitor_id"])
    except Exception as exc:
        operation_update(op_id, "blocked", error="appointment_precheck_failed")
        raise FlowError("Não foi possível confirmar a reserva no HikCentral; nenhuma alteração foi feita.") from exc
    if not existing:
        operation_update(op_id, "blocked", error="appointment_not_found")
        raise FlowError("A reserva não foi confirmada no HikCentral; atualize a busca.")
    try:
        ensure_reservation_is_pending(hcp, record)
    except FlowError as exc:
        operation_update(op_id, "blocked", error=str(exc))
        raise
    try:
        hcp.delete_appointment(record["appointment_id"])
        if hcp.find_appointment(record["appointment_id"], record["entry_at"], record["exit_at"], record["visitor_id"]):
            raise FlowError("O HikCentral ainda retorna a reserva. O perfil foi mantido.")
    except Exception as exc:
        operation_update(op_id, "uncertain", error=str(exc))
        if isinstance(exc, FlowError):
            raise
        raise FlowError("Cancelamento não confirmado. Consulte o HikCentral antes de tentar de novo.") from exc
    try:
        profile = hcp.visitor_details(record["visitor_id"])
        if not visitor_profile_matches(profile, record):
            raise FlowError("Visitor Information diverge dos dados do cadastro.")
    except Exception as exc:
        operation_update(op_id, "cancelled_profile_unverified", error=str(exc))
        raise FlowError("Reserva cancelada; não foi possível confirmar a ficha Visitor Information. Revise no HikCentral.") from exc
    try:
        with transaction() as db:
            db.execute("UPDATE records SET status='cancelled',updated_at=? WHERE id=?", (now_iso(), record["id"]))
    except Exception as exc:
        operation_update(op_id, "recovery_required", error=f"local_persist_failed: {exc}")
        raise FlowError("Reserva excluída e Visitor Information confirmado no HikCentral, mas o histórico local não foi atualizado. Não repita o cancelamento; reconcilie a operação.") from exc
    operation_update(op_id, "confirmed")
