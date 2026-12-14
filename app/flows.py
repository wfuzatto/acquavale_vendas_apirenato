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


def ensure_reservation_is_pending(hcp, record: dict, appointment: dict | None = None) -> None:
    # getVisitorStatus is evaluated at a point in time and returns -1 for a
    # reservation that has not started yet. appointmentlist's appointStatus is
    # the authoritative state for whether this reservation is still pending.
    if appointment is not None:
        raw_status = appointment.get("appointStatus")
        if raw_status is None:
            raise FlowError("O HikCentral não retornou o estado da reserva; nada foi alterado.")
        status = str(raw_status)
    else:
        visit_time = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        try:
            status = str(hcp.visitor_status(record["visitor_id"], visit_time))
        except Exception as exc:
            raise FlowError("Não foi possível confirmar o status atual no HikCentral; a reserva não foi alterada.") from exc
    if status == "0":
        return
    if status == "2":
        label = "check-in efetuado"
    else:
        label = VISITOR_STATUS_NAMES.get(status, f"status {status}")
    raise FlowError(f"Só é possível alterar ou cancelar reserva pendente sem check-in. Status atual: {label}.")


def visitor_profile_matches(profile: dict, record: dict) -> bool:
    expected = (str(record.get("first_name") or "").strip(),
                str(record.get("last_name") or "").strip(),
                str(record.get("apartment") or "").strip())
    actual = (str(profile.get("visitorGivenName") or profile.get("personGivenName") or "").strip(),
              str(profile.get("visitorFamilyName") or profile.get("personFamilyName") or "").strip(),
              str(profile.get("remark") or "").strip())
    profile_id = profile.get("visitorId") or profile.get("personId") or ""
    return str(profile_id) == str(record.get("visitor_id") or "") and actual == expected


def appointment_has_level(appointment: dict, level_id: str, level_name: str) -> bool:
    if appointment.get("level") == {"id": level_id, "name": level_name}:
        return True
    found = set()
    def walk(value, inherited_id=None):
        if isinstance(value, dict):
            ident = value.get("id") or value.get("ID") or inherited_id
            base = value.get("baseInfo") or value.get("BaseInfo") or {}
            name = value.get("name") or value.get("Name") or base.get("name") or base.get("Name")
            if name and ident is not None:
                found.add((str(ident), str(name)))
            for child in value.values():
                walk(child, ident)
        elif isinstance(value, list):
            for child in value:
                walk(child, inherited_id)
    walk(appointment.get("accessInfo") or appointment.get("AccessInfo") or {})
    return (str(level_id), str(level_name)) in found


def apply_validity_times(data: dict, start_time: str = "00:00:00",
                         end_time: str = "23:59:59",
                         ticket_rules: list[dict] | None = None) -> dict:
    try:
        start = parse_daily_time(start_time)
        end = parse_daily_time(end_time)
        entry_day = date.fromisoformat(data["entry_at"][:10])
        exit_day = date.fromisoformat(data["exit_at"][:10])
    except (ValueError, KeyError, TypeError) as exc:
        raise FlowError("Configure horários válidos de entrada e saída.") from exc
    access_days = (exit_day - entry_day).days + 1
    ticket = next((rule for rule in (ticket_rules or []) if int(rule["days"]) == access_days), None)
    if ticket:
        start, end = parse_daily_time(str(ticket["start"])), parse_daily_time(str(ticket["end"]))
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
    try:
        gender = int(form.get("gender", 0))
    except (TypeError, ValueError) as exc:
        raise FlowError("Selecione o gênero do visitante.") from exc
    if gender not in (1, 2):
        raise FlowError("Selecione o gênero do visitante.")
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
    return {"first_name": first, "last_name": last, "gender": gender, "visitor_group": group,
            "level_id": level_id, "level_name": level_name, "card_number": card,
            "apartment": apartment, "reservation_code": code,
            "entry_at": f"{start}T00:00:00-03:00",
            "exit_at": f"{end}T23:59:59-03:00", "photo_bytes": photo}


def visitor_info(data: dict, *, include_visitor_id: str = "") -> dict:
    result = {"visitorGivenName": data["first_name"], "visitorFamilyName": data["last_name"],
              "visitorGroupName": data["visitor_group"], "remark": data.get("apartment", ""),
              "gender": int(data["gender"]), "companyName": "Vale", "certificateType": 111,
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
        # HikCentral can commit Visitor + appointment and still answer 99999.
        # Reconcile by exact period/name/remark before deciding; never replay POST.
        try:
            matches = hcp.find_appointments_for_profile(data)
            reconciled = []
            for row in matches:
                info = row.get("visitorInfo") or row.get("VisitorInfo") or {}
                if isinstance(info, list):
                    info = info[0] if info else {}
                if isinstance(info, dict):
                    info = info.get("VisitorInfo") or info.get("visitorInfo") or info
                aid = str(row.get("appointRecordId") or row.get("appointID") or row.get("appointId") or "")
                vid = str(info.get("visitorId") or info.get("visitorID") or "") if isinstance(info, dict) else ""
                if aid and vid:
                    reconciled.append((aid, vid))
            if len(reconciled) != 1:
                operation_update(op_id, "uncertain", error=f"{exc}; reconcile_matches={len(reconciled)}")
                raise FlowError("Criação não confirmada. Consulte o HikCentral antes de tentar novamente.") from exc
            appointment_id, visitor_id = reconciled[0]
        except FlowError:
            raise
        except Exception as check_exc:
            operation_update(op_id, "uncertain", error=f"{exc}; reconcile_failed={check_exc}")
            raise FlowError("O HikCentral pode ter recebido o cadastro, mas a reconciliação falhou. Não tente novamente ainda.") from check_exc
    operation_update(op_id, "appointment_created", visitor_id=visitor_id, appointment_id=appointment_id)
    try:
        observed = hcp.find_appointment(appointment_id, data["entry_at"], data["exit_at"], visitor_id)
    except Exception as exc:
        operation_update(op_id, "uncertain", error=str(exc))
        raise FlowError("HikCentral recebeu a solicitação, mas a conferência falhou. Não repita ainda.") from exc
    if not observed:
        operation_update(op_id, "uncertain", error="appointment_readback_missing")
        raise FlowError("A reserva não foi localizada na conferência do HikCentral. Não repita ainda.")
    if not appointment_has_level(observed, data["level_id"], data["level_name"]):
        operation_update(op_id, "uncertain", error="appointment_access_level_readback_mismatch")
        raise FlowError("O HikCentral localizou a reserva, mas não confirmou o nível de acesso solicitado. Não repita ainda.")
    try:
        profile = hcp.visitor_details(visitor_id)
    except Exception as exc:
        operation_update(op_id, "uncertain", error=f"visitor_readback_failed: {exc}")
        raise FlowError("A reserva foi localizada, mas Visitor Information não pôde ser conferido. Não repita ainda.") from exc
    # The appointment endpoint accepts the visitor card field but may replace
    # it with an auto-generated credential. Apply the card through the Person
    # API and confirm it from PersonInfo, where HikCentral actually exposes it.
    application_confirmed = True
    if data.get("card_number"):
        try:
            application_confirmed = hcp.update_person(
                visitor_id, data["first_name"], data["last_name"],
                data.get("apartment", ""), card_number=data["card_number"])
        except Exception as exc:
            operation_update(op_id, "uncertain", error=f"person_card_update_failed: {exc}")
            raise FlowError("Visitor e reserva foram localizados, mas o cartão não foi confirmado. Não repita; revise a ficha no HikCentral.") from exc
    expected_profile = data["first_name"], data["last_name"], data["apartment"]
    actual_profile = (str(profile.get("visitorGivenName") or "").strip(),
                      str(profile.get("visitorFamilyName") or "").strip(),
                      str(profile.get("remark") or "").strip())
    if (str(profile.get("visitorId") or "") != str(visitor_id)
            or actual_profile != expected_profile):
        operation_update(op_id, "uncertain", error="visitor_readback_mismatch")
        raise FlowError("Visitor Information não corresponde aos dados enviados. Não repita; revise no HikCentral.")
    try:
        person = hcp.person_info(visitor_id)
    except Exception as exc:
        operation_update(op_id, "uncertain", error=f"person_readback_failed: {exc}")
        raise FlowError("A reserva foi localizada, mas o cadastro Person não pôde ser conferido. Não repita ainda.") from exc
    if (str(person.get("personGivenName") or "").strip(),
            str(person.get("personFamilyName") or "").strip()) != (data["first_name"], data["last_name"]):
        operation_update(op_id, "uncertain", error="person_name_readback_mismatch")
        raise FlowError("O HikCentral não confirmou nome e sobrenome em Visitor Information. Não repita o cadastro.")
    expected_card = str(data.get("card_number") or "").strip()
    if expected_card:
        observed_cards = person.get("cards") or []
        if not any(str(card.get("cardNo") or "").strip() == expected_card
                   for card in observed_cards if isinstance(card, dict)):
            operation_update(op_id, "uncertain", error="visitor_card_readback_mismatch")
            raise FlowError("O HikCentral não confirmou o cartão enviado. Não repita o cadastro; revise Visitor Information.")
    expected_face = (base64.b64encode(data["photo_bytes"]).decode("ascii")
                     if data.get("photo_bytes") else "")
    if expected_face:
        photo = person.get("personPhoto")
        photo_confirmed = (isinstance(photo, dict) and bool(str(photo.get("picUri") or "").strip()))
        if isinstance(photo, list):
            photo_confirmed = any(str(face.get("faceData") or "") == expected_face
                                  for face in photo if isinstance(face, dict))
        if not photo_confirmed:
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
    return {"record_id": record_id, "application_confirmed": application_confirmed, **saved}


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
        application_confirmed = hcp.update_person(
            record["visitor_id"], first, last, apartment,
            card_number=card_number or None, face_bytes=photo_bytes or None)
    except Exception as exc:
        operation_update(op_id, "uncertain", error=str(exc))
        raise FlowError("A edição foi enviada, mas não foi confirmada. Consulte Visitor Information antes de tentar novamente.") from exc
    operation_update(op_id, "profile_remote_confirmed")
    updated = {**record, "first_name": first, "last_name": last, "apartment": apartment,
               "application_confirmed": application_confirmed}
    try:
        save_record(updated, actor, int(record["id"]))
    except Exception as exc:
        operation_update(op_id, "recovery_required", error=f"local_persist_failed: {exc}")
        raise FlowError("Visitor Information foi confirmado no HikCentral, mas o histórico local não foi atualizado.") from exc
    operation_update(op_id, "confirmed")
    return updated


def replace_reservation(hcp, record: dict, new_entry: str, new_exit: str,
                        apartment: str, actor: str, *, start_time: str = "00:00:00",
                        end_time: str = "23:59:59", visitor_group: str | None = None,
                        ticket_rules: list[dict] | None = None,
                        level_id: str | None = None, level_name: str | None = None) -> dict:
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
    level_id = str(level_id or record.get("level_id") or "").strip()
    level_name = str(level_name or record.get("level_name") or "").strip()
    if not level_id or not level_name:
        raise FlowError("Não foi possível determinar o nível de acesso para o grupo escolhido.")
    old = dict(record)
    op_id = uuid.uuid4().hex
    requested = apply_validity_times({**old, "entry_at": f"{new_entry}T00:00:00-03:00",
                                      "exit_at": f"{new_exit}T23:59:59-03:00"},
                                     start_time, end_time, ticket_rules)
    requested["apartment"] = apartment.strip()
    requested["visitor_group"] = visitor_group
    requested["level_id"] = level_id
    requested["level_name"] = level_name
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
        ensure_reservation_is_pending(hcp, old, existing)
    except FlowError as exc:
        operation_update(op_id, "blocked", error=str(exc))
        raise
    try:
        old_info = hcp.visitor_details(old["visitor_id"])
    except Exception as exc:
        operation_update(op_id, "blocked", error="visitor_information_not_confirmed")
        raise FlowError("Visitor Information não foi confirmado; nada foi alterado.") from exc
    replacement_info = dict(old_info)
    replacement_info["visitorGivenName"] = old["first_name"]
    replacement_info["visitorFamilyName"] = old["last_name"]
    replacement_info["remark"] = requested["apartment"]
    replacement_info["visitorGroupName"] = requested["visitor_group"]
    replacement = {**old, **requested, "visitor_info": replacement_info}
    new_id = ""
    application_confirmed = False
    try:
        new_id, returned_visitor_id = hcp.update_appointment(
            old["appointment_id"], replacement, {"id": level_id, "name": level_name})
        if returned_visitor_id != str(old["visitor_id"]):
            raise FlowError("A edição retornou outro Visitor ID; não foi gravada no cadastro local.")
        operation_update(op_id, "replacement_created", appointment_id=new_id)
        observed_new = hcp.find_appointment(new_id, requested["entry_at"], requested["exit_at"], old["visitor_id"])
        if not observed_new:
            raise FlowError("A reserva editada não foi confirmada por leitura.")
        if not appointment_has_level(observed_new, level_id, level_name):
            raise FlowError("A reserva editada foi encontrada, mas o nível de acesso não foi confirmado.")
        # VisitorDetails is an appointment snapshot on this HikCentral build;
        # PersonInfo is the authoritative basic Visitor Information record.
        application_confirmed = hcp.update_person(
            old["visitor_id"], old["first_name"], old["last_name"], requested["apartment"])
        profile = hcp.person_info(old["visitor_id"])
        if str(profile.get("remark") or "").strip() != requested["apartment"]:
            raise FlowError("A reserva foi editada, mas apartamento/Remark não confirmou.")
    except Exception as exc:
        # The update API may commit and then lose its response. Reconcile the
        # requested window before reporting failure; never create a second visit.
        try:
            matches = hcp.find_appointment_by_period(requested["entry_at"], requested["exit_at"], old["visitor_id"])
        except Exception as check_exc:
            operation_update(op_id, "recovery_required", appointment_id=new_id,
                             error=f"{exc}; reconcile: {check_exc}")
            raise FlowError("A edição da reserva está incerta. Não repita; confira a reserva no HikCentral.") from check_exc
        if len(matches) == 1:
            new_id = str(matches[0].get("appointRecordId") or matches[0].get("appointID") or matches[0].get("appointId") or "")
            if new_id:
                if not appointment_has_level(matches[0], level_id, level_name):
                    operation_update(op_id, "recovery_required", appointment_id=new_id,
                                     error="updated_appointment_access_level_readback_mismatch")
                    raise FlowError("Reserva editada localizada, mas o nível de acesso não foi confirmado. Revise no HikCentral.") from exc
                operation_update(op_id, "replacement_created", appointment_id=new_id)
                try:
                    application_confirmed = hcp.update_person(
                        old["visitor_id"], old["first_name"], old["last_name"], requested["apartment"])
                    recovered_profile = hcp.person_info(old["visitor_id"])
                except Exception as check_exc:
                    operation_update(op_id, "recovery_required", error=f"{exc}; profile readback: {check_exc}")
                    raise FlowError("Reserva editada localizada, mas o Visitor Information está sem confirmação.") from check_exc
                if str(recovered_profile.get("remark") or "").strip() != requested["apartment"]:
                    operation_update(op_id, "recovery_required", error="updated_profile_fields_not_confirmed")
                    raise FlowError("Reserva editada localizada, mas apartamento/Remark não confirmou.") from exc
            else:
                operation_update(op_id, "recovery_required", error="updated_appointment_id_missing")
                raise FlowError("Reserva editada localizada sem ID confiável. Operação requer conferência manual.") from exc
        elif len(matches) > 1:
            operation_update(op_id, "recovery_required", error="multiple_matching_updated_appointments")
            raise FlowError("Mais de uma reserva editada foi localizada. Operação requer conferência manual.") from exc
        else:
            try:
                old_still_exists = hcp.find_appointment(old["appointment_id"], old["entry_at"],
                                                       old["exit_at"], old["visitor_id"])
            except Exception as check_exc:
                operation_update(op_id, "recovery_required", error=f"{exc}; old appointment readback: {check_exc}")
                raise FlowError("A edição não foi confirmada e o estado da reserva anterior está incerto. Confira no HikCentral.") from check_exc
            if old_still_exists:
                operation_update(op_id, "failed", error=str(exc))
                raise FlowError("O HikCentral não confirmou a edição; a reserva original continua ativa.") from exc
            operation_update(op_id, "recovery_required", error=f"updated_and_old_appointment_not_found: {exc}")
            raise FlowError("Não foi localizada a reserva antiga nem a editada. Confira no HikCentral antes de tentar novamente.") from exc
    saved = {**requested, "visitor_id": old["visitor_id"], "appointment_id": new_id,
             "checkin_id": old.get("checkin_id", ""), "status": "confirmed",
             "application_confirmed": application_confirmed}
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
        ensure_reservation_is_pending(hcp, record, existing)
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
        profile = hcp.person_info(record["visitor_id"])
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
