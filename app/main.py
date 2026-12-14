from __future__ import annotations

import json
import secrets
from contextlib import asynccontextmanager
from datetime import date, timedelta

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import config
from .database import (audit, claim_form_submission, connect, get_record, init_db,
                       list_records, now_iso, save_record, transaction)
from .flows import (FlowError, apply_validity_times, cancel_reservation, create_registration,
                    edit_profile, parse_daily_time, replace_reservation, validate_registration)
from .hikcentral_client import HikCentralClient, _visitor_info
from .renato_client import RenatoClient
from .security import (RateLimitExceeded, csrf_token, enforce_rate_limit, hash_password,
                       require_csrf, verify_password)
from .settings_store import get_values, set_values
from .visitor_config import parse_group_level_map, parse_ticket_rules


@asynccontextmanager
async def lifespan(_app):
    init_db()
    if config.ADMIN_PASSWORD:
        with transaction() as db:
            if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                db.execute("INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?)",
                           (config.ADMIN_USER, hash_password(config.ADMIN_PASSWORD), "admin", 1, now_iso()))
    yield


app = FastAPI(title="Cadastro Catraca APIRenato", version="0.1.0", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=config.session_secret(), session_cookie="apirenato_session",
                   https_only=config.SECURE_COOKIES, same_site="lax", max_age=28800)
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
templates = Jinja2Templates(directory=config.TEMPLATES_DIR)


def current_user(request: Request):
    username = str(request.session.get("user") or "")
    if not username:
        raise PermissionError
    with connect() as db:
        row = db.execute("SELECT username,role,active FROM users WHERE username=?", (username,)).fetchone()
    if not row or not row["active"]:
        raise PermissionError
    return dict(row)


def render(request: Request, page: str, user=None, **kwargs):
    return templates.TemplateResponse(request=request, name=page,
        context={"user": user, "csrf": csrf_token(request),
                 "message": request.session.pop("message", ""),
                 "error": request.session.pop("error", ""), **kwargs})


def hcp():
    values = get_values()
    return HikCentralClient(values.get("hik_url", ""), values.get("hik_key", ""),
                            values.get("hik_secret", ""),
                            verify=values.get("hik_ca_file", "").strip() or True)


def renato():
    values = get_values()
    return RenatoClient(values.get("renato_token_url", ""), values.get("renato_reservation_url", ""),
                        values.get("renato_cpf", ""), values.get("renato_password", ""))


def flash(request: Request, kind: str, message: str):
    request.session[kind] = message


def client_identity(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@app.exception_handler(PermissionError)
async def login_required(_request, _exc):
    return RedirectResponse("/login", status_code=303)


@app.get("/health")
def health():
    return {"ok": True, "service": "apirenato-web"}


@app.get("/")
def home(request: Request):
    return RedirectResponse("/register" if request.session.get("user") else "/login", status_code=303)


@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    with connect() as db:
        exists = db.execute("SELECT 1 FROM users LIMIT 1").fetchone()
    return RedirectResponse("/login", status_code=303) if exists else render(request, "setup.html")


@app.post("/setup")
def setup(request: Request, username: str = Form(...), password: str = Form(...), csrf: str = Form(...)):
    with connect() as db:
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return RedirectResponse("/login", status_code=303)
    try:
        require_csrf(request, csrf)
        username = username.strip()
        if not username or len(username) > 80:
            raise ValueError("Informe um usuário válido.")
        with transaction() as db:
            db.execute("INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?)",
                       (username, hash_password(password), "admin", 1, now_iso()))
        request.session.clear()
        request.session["user"] = username
        return RedirectResponse("/settings", status_code=303)
    except ValueError as exc:
        return render(request, "setup.html", error=str(exc))


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    with connect() as db:
        exists = db.execute("SELECT 1 FROM users LIMIT 1").fetchone()
    if not exists:
        return RedirectResponse("/setup", status_code=303)
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), csrf: str = Form(...)):
    try:
        require_csrf(request, csrf)
        enforce_rate_limit("login", client_identity(request), 12)
    except RateLimitExceeded as exc:
        flash(request, "error", str(exc))
        return RedirectResponse("/login", status_code=303)
    except ValueError as exc:
        flash(request, "error", str(exc))
        return RedirectResponse("/login", status_code=303)
    with connect() as db:
        row = db.execute("SELECT username,password_hash FROM users WHERE username=? AND active=1",
                         (username.strip(),)).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        flash(request, "error", "Usuário ou senha inválidos.")
        return RedirectResponse("/login", status_code=303)
    request.session.clear()
    request.session["user"] = row["username"]
    return RedirectResponse("/register", status_code=303)


@app.post("/logout")
def logout(request: Request, csrf: str = Form(...)):
    try:
        require_csrf(request, csrf)
    except ValueError:
        pass
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, user=Depends(current_user)):
    values = get_values(reveal_secrets=False)
    with connect() as db:
        groups = [dict(r) for r in db.execute("SELECT name,value FROM settings WHERE name LIKE 'group:%'").fetchall()]
        levels = [dict(r) for r in db.execute("SELECT name,value FROM settings WHERE name LIKE 'level:%'").fetchall()]
        secret_saved = {r["name"] for r in db.execute("SELECT name FROM settings WHERE encrypted=1").fetchall()}
    return render(request, "settings.html", user, values=values, groups=groups, levels=levels,
                  secret_saved=secret_saved)


@app.post("/settings")
def settings_save(request: Request, user=Depends(current_user), csrf: str = Form(...),
                  hik_url: str = Form(""), hik_key: str = Form(""), hik_secret: str = Form(""),
                  hik_ca_file: str = Form(""), renato_token_url: str = Form(""),
                  renato_reservation_url: str = Form(""), renato_cpf: str = Form(""),
                  renato_password: str = Form(""), preferred_group: str = Form(""),
                  group_level_map: str = Form(""), ticket_rules: str = Form(""),
                  validity_start: str = Form("00:00:00"),
                  validity_end: str = Form("23:59:59")):
    try:
        require_csrf(request, csrf)
        if hik_url and not hik_url.startswith("https://"):
            raise ValueError("A URL do HikCentral deve usar HTTPS.")
        validity_start = parse_daily_time(validity_start).isoformat()
        validity_end = parse_daily_time(validity_end).isoformat()
        parse_group_level_map(group_level_map)
        parse_ticket_rules(ticket_rules)
        with connect() as db:
            allowed_groups = {row[0] for row in db.execute(
                "SELECT value FROM settings WHERE name LIKE 'group:%'").fetchall()}
        if preferred_group and preferred_group not in allowed_groups:
            raise ValueError("Selecione um Grupo Visitor sincronizado do HikCentral.")
        set_values({"hik_url": hik_url, "hik_key": hik_key, "hik_secret": hik_secret,
            "hik_ca_file": hik_ca_file, "renato_token_url": renato_token_url,
            "renato_reservation_url": renato_reservation_url, "renato_cpf": renato_cpf,
            "renato_password": renato_password, "preferred_group": preferred_group,
            "group_level_map": group_level_map, "ticket_rules": ticket_rules,
            "validity_start": validity_start, "validity_end": validity_end})
        flash(request, "message", "Configurações salvas; credenciais armazenadas criptografadas.")
    except (ValueError, RuntimeError) as exc:
        flash(request, "error", str(exc))
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/sync-hikcentral")
def sync_hikcentral(request: Request, user=Depends(current_user), csrf: str = Form(...)):
    try:
        require_csrf(request, csrf)
        enforce_rate_limit("sync_hikcentral", user["username"], 10)
        client = hcp()
        groups, levels = client.visitor_groups(), client.access_levels()
        with transaction() as db:
            db.execute("DELETE FROM settings WHERE name LIKE 'group:%' OR name LIKE 'level:%'")
            stamp = now_iso()
            for item in groups:
                db.execute("INSERT INTO settings(name,value,encrypted,updated_at) VALUES(?,?,0,?)",
                           ("group:" + item["id"], item["name"], stamp))
            for item in levels:
                db.execute("INSERT INTO settings(name,value,encrypted,updated_at) VALUES(?,?,0,?)",
                           ("level:" + item["id"], json.dumps(item, ensure_ascii=False), stamp))
        audit(user["username"], "sync_hikcentral", outcome="confirmed")
        flash(request, "message", f"HikCentral conectado · {len(groups)} grupos · {len(levels)} níveis Visitor.")
    except Exception as exc:
        audit(user["username"], "sync_hikcentral", outcome="failed")
        flash(request, "error", str(exc)[:300])
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/check-hikcentral-application")
def check_hikcentral_application(request: Request, user=Depends(current_user), csrf: str = Form(...)):
    try:
        require_csrf(request, csrf)
        enforce_rate_limit("check_hikcentral_application", user["username"], 10)
        status = hcp().visitor_application_status()
        audit(user["username"], "check_hikcentral_visitor_application", outcome="confirmed")
        flash(request, "message", "Fila global Visitor no HikCentral · "
              f"{status['unapplied']} não aplicada(s) · {status['failed']} falha(s) · "
              f"{status['edited_unapplied']} editada(s) ainda não aplicada(s). Não é o status de um visitante específico.")
    except Exception as exc:
        audit(user["username"], "check_hikcentral_visitor_application", outcome="failed")
        flash(request, "error", str(exc)[:300])
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/test-renato")
def test_renato(request: Request, user=Depends(current_user), csrf: str = Form(...),
                reservation_code: str = Form(...)):
    try:
        require_csrf(request, csrf)
        enforce_rate_limit("test_renato", user["username"], 10)
        result = renato().lookup_code(reservation_code)
        audit(user["username"], "test_renato", outcome="confirmed")
        flash(request, "message", f"API Renato OK · {result['guest_name'] or 'hóspede'} · "
              f"{result['checkin_date']} a {result['checkout_date']} · {result['nights']} diária(s).")
    except Exception as exc:
        audit(user["username"], "test_renato", outcome="failed")
        flash(request, "error", str(exc)[:300])
    return RedirectResponse("/settings", status_code=303)


@app.post("/reservation/lookup")
def reservation_lookup(request: Request, user=Depends(current_user), csrf: str = Form(...),
                       reservation_code: str = Form(...)):
    try:
        require_csrf(request, csrf)
        enforce_rate_limit("reservation_lookup", user["username"], 30)
        result = renato().lookup_code(reservation_code)
        audit(user["username"], "lookup_reservation", outcome="confirmed")
        return JSONResponse(result)
    except RateLimitExceeded as exc:
        return JSONResponse({"error": str(exc)}, status_code=429)
    except Exception as exc:
        audit(user["username"], "lookup_reservation", outcome="failed")
        return JSONResponse({"error": str(exc)[:250]}, status_code=400)


def choices():
    with connect() as db:
        gr = db.execute("SELECT name,value FROM settings WHERE name LIKE 'group:%' ORDER BY value").fetchall()
        lr = db.execute("SELECT value FROM settings WHERE name LIKE 'level:%'").fetchall()
    groups = [{"id": r["name"].split(":", 1)[1], "name": r["value"]} for r in gr]
    levels = []
    for row in lr:
        try:
            levels.append(json.loads(row["value"]))
        except ValueError:
            pass
    return groups, levels


@app.get("/register", response_class=HTMLResponse)
def registration_page(request: Request, user=Depends(current_user)):
    groups, levels = choices()
    values = get_values()
    group_level_map = parse_group_level_map(values.get("group_level_map", ""))
    ticket_rules = parse_ticket_rules(values.get("ticket_rules", ""))
    return render(request, "register.html", user, groups=groups, levels=levels,
                  preferred_group=values.get("preferred_group", ""),
                  group_level_map=group_level_map, ticket_rules=ticket_rules,
                  submission_token=secrets.token_urlsafe(32))


@app.post("/register")
async def register(request: Request, user=Depends(current_user), csrf: str = Form(...),
                   submission_token: str = Form(...),
                   first_name: str = Form(...), last_name: str = Form(...), visitor_group: str = Form(...),
                   gender: int = Form(...),
                   level_id: str = Form(...), level_name: str = Form(...), apartment: str = Form(""),
                   reservation_code: str = Form(""), entry_date: str = Form(...), exit_date: str = Form(...),
                   card_number: str = Form(""), photo: UploadFile | None = File(None)):
    try:
        require_csrf(request, csrf)
        photo_bytes = await photo.read(2_000_001) if photo else b""
        data = validate_registration({"first_name": first_name, "last_name": last_name,
            "gender": gender,
            "visitor_group": visitor_group, "level_id": level_id, "level_name": level_name,
            "apartment": apartment, "reservation_code": reservation_code,
            "entry_date": entry_date, "exit_date": exit_date,
            "card_number": card_number, "photo_bytes": photo_bytes})
        config_values = get_values()
        group_level_map = parse_group_level_map(config_values.get("group_level_map", ""))
        expected_level = group_level_map.get(data["visitor_group"])
        if expected_level and data["level_name"] != expected_level:
            raise FlowError(f"O grupo {data['visitor_group']} está vinculado ao nível {expected_level}.")
        ticket_rules = parse_ticket_rules(config_values.get("ticket_rules", ""))
        data = apply_validity_times(data, config_values.get("validity_start", "00:00:00"),
                                    config_values.get("validity_end", "23:59:59"), ticket_rules)
        groups, levels = choices()
        if not any(g["name"] == data["visitor_group"] for g in groups):
            raise FlowError("Selecione um grupo Visitor sincronizado do HikCentral.")
        if not any(l["id"] == data["level_id"] and l["name"] == data["level_name"] for l in levels):
            raise FlowError("Selecione um nível de acesso sincronizado do HikCentral.")
        if not claim_form_submission("create_visitor_reservation", submission_token, user["username"]):
            audit(user["username"], "create_visitor_reservation", outcome="duplicate_blocked")
            flash(request, "error", "Este formulário já foi enviado ou está em andamento. Confira os cadastros antes de tentar novamente.")
            return RedirectResponse("/register", status_code=303)
        result = create_registration(hcp(), data, user["username"])
        audit(user["username"], "create_visitor_reservation", str(result["record_id"]), "confirmed")
        message = f"Cadastro confirmado · Visitor {result['visitor_id']} · Reserva {result['appointment_id']}."
        if not result.get("application_confirmed", True):
            message += " Visitor Information está salva, mas o HikCentral não confirmou a reaplicação aos dispositivos."
        flash(request, "message", message)
        return RedirectResponse("/records", status_code=303)
    except Exception as exc:
        audit(user["username"], "create_visitor_reservation", outcome="failed")
        flash(request, "error", str(exc)[:350])
        return RedirectResponse("/register", status_code=303)


def remote_rows(data: dict) -> list[dict]:
    result = []
    for row in data.get("list") or []:
        info = _visitor_info(row)
        aid = str(row.get("appointRecordId") or row.get("appointID") or row.get("appointId") or "")
        vid = str(info.get("visitorId") or info.get("visitorID") or "")
        if aid and vid:
            result.append({"appointment_id": aid, "visitor_id": vid,
                "reservation_code": str(row.get("appointCode") or ""),
                "first_name": str(info.get("visitorGivenName") or ""),
                "last_name": str(info.get("visitorFamilyName") or ""),
                "apartment": str(info.get("remark") or ""),
                "visitor_group": str(info.get("visitorGroupName") or info.get("visitorGroup") or ""),
                "entry_at": str(row.get("appointStartTime") or ""),
                "exit_at": str(row.get("appointEndTime") or ""),
                "checkin_id": "", "status": str(row.get("appointStatus") or "")})
    return result


@app.get("/records", response_class=HTMLResponse)
def records_page(request: Request, user=Depends(current_user), entry_from: str = "",
                 exit_to: str = "", term: str = ""):
    rows, remote_error = [], ""
    if entry_from or exit_to:
        try:
            if entry_from and exit_to:
                start, end = date.fromisoformat(entry_from), date.fromisoformat(exit_to)
            elif entry_from:
                start = date.fromisoformat(entry_from)
                end = start + timedelta(days=30)
            else:
                end = date.fromisoformat(exit_to)
                start = end - timedelta(days=30)
            if end < start:
                raise ValueError("A data final não pode ser anterior à inicial.")
            remote = remote_rows(hcp().appointments_between(f"{start}T00:00:00-03:00",
                                                            f"{end}T23:59:59-03:00"))
            with connect() as db:
                local = {r["appointment_id"]: dict(r) for r in db.execute("SELECT * FROM records").fetchall()}
            for row in remote:
                row.update(local.get(row["appointment_id"], {}))
                try:
                    arrival = date.fromisoformat(str(row.get("entry_at") or "")[:10])
                    departure = date.fromisoformat(str(row.get("exit_at") or "")[:10])
                except ValueError:
                    continue
                if entry_from and arrival < start:
                    continue
                if exit_to and departure > end:
                    continue
                haystack = " ".join(str(row.get(k) or "") for k in
                                    ("first_name", "last_name", "apartment", "reservation_code"))
                if not term or term.casefold() in haystack.casefold():
                    rows.append(row)
        except Exception as exc:
            remote_error = str(exc)[:300]
            rows = list_records(entry_from, exit_to, term)
    else:
        rows = list_records(term=term)
    return render(request, "records.html", user, rows=rows, entry_from=entry_from,
                  exit_to=exit_to, term=term, remote_error=remote_error)


@app.get("/records/{record_id}/edit", response_class=HTMLResponse)
def edit_page(request: Request, record_id: int, user=Depends(current_user)):
    record = get_record(record_id)
    if not record:
        return RedirectResponse("/records", status_code=303)
    groups, _ = choices()
    if record["visitor_group"] and not any(g["name"] == record["visitor_group"] for g in groups):
        groups.append({"id": "stored", "name": record["visitor_group"]})
    group_level_map = parse_group_level_map(get_values().get("group_level_map", ""))
    return render(request, "edit.html", user, record=record, groups=groups,
                  group_level_map=group_level_map)


@app.post("/records/{record_id}/profile")
async def edit_profile_route(request: Request, record_id: int, user=Depends(current_user),
                             csrf: str = Form(...), first_name: str = Form(...),
                             last_name: str = Form(...), apartment: str = Form(""),
                             card_number: str = Form(""), photo: UploadFile | None = File(None)):
    try:
        require_csrf(request, csrf)
        record = get_record(record_id)
        if not record:
            raise FlowError("Registro local não encontrado.")
        photo_bytes = await photo.read(2_000_001) if photo else b""
        updated = edit_profile(hcp(), record, first_name, last_name, apartment, user["username"],
                               card_number=card_number, photo_bytes=photo_bytes)
        audit(user["username"], "edit_visitor_information", str(record_id), "confirmed")
        message = "Visitor Information atualizado e confirmado."
        if not updated.get("application_confirmed", True):
            message += " O HikCentral não confirmou a reaplicação aos dispositivos."
        flash(request, "message", message)
    except Exception as exc:
        audit(user["username"], "edit_visitor_information", str(record_id), "failed")
        flash(request, "error", str(exc)[:300])
    return RedirectResponse(f"/records/{record_id}/edit", status_code=303)


@app.post("/records/{record_id}/reservation")
def edit_reservation_route(request: Request, record_id: int, user=Depends(current_user),
                           csrf: str = Form(...), entry_date: str = Form(...),
                           exit_date: str = Form(...), apartment: str = Form(""),
                           visitor_group: str = Form("")):
    try:
        require_csrf(request, csrf)
        record = get_record(record_id)
        if not record:
            raise FlowError("Registro local não encontrado.")
        if record.get("checkin_id"):
            raise FlowError("Este registro tem check-in; revise no HikCentral antes de substituir a reserva.")
        requested_group = visitor_group.strip() or record["visitor_group"]
        groups, _ = choices()
        if requested_group != record["visitor_group"] and not any(g["name"] == requested_group for g in groups):
            raise FlowError("Selecione um grupo Visitor sincronizado do HikCentral.")
        config_values = get_values()
        ticket_rules = parse_ticket_rules(config_values.get("ticket_rules", ""))
        group_level_map = parse_group_level_map(config_values.get("group_level_map", ""))
        levels = choices()[1]
        mapped_level = group_level_map.get(requested_group)
        selected_level = next((item for item in levels if item["name"] == mapped_level), None)
        if mapped_level and selected_level is None:
            raise FlowError(f"O nível configurado para {requested_group} não foi sincronizado do HikCentral.")
        result = replace_reservation(hcp(), record, entry_date, exit_date, apartment, user["username"],
                                     start_time=config_values.get("validity_start", "00:00:00"),
                                     end_time=config_values.get("validity_end", "23:59:59"),
                                     visitor_group=requested_group, ticket_rules=ticket_rules,
                                     level_id=selected_level["id"] if selected_level else record["level_id"],
                                     level_name=selected_level["name"] if selected_level else record["level_name"])
        audit(user["username"], "replace_reservation", str(record_id), "confirmed")
        message = f"Reserva atualizada e confirmada · novo ID {result['appointment_id']}."
        if not result.get("application_confirmed", True):
            message += " O HikCentral não confirmou a reaplicação do Visitor Information aos dispositivos."
        flash(request, "message", message)
    except Exception as exc:
        audit(user["username"], "replace_reservation", str(record_id), "failed")
        flash(request, "error", str(exc)[:350])
    return RedirectResponse(f"/records/{record_id}/edit", status_code=303)


@app.post("/records/{record_id}/cancel")
def cancel_route(request: Request, record_id: int, user=Depends(current_user), csrf: str = Form(...)):
    try:
        require_csrf(request, csrf)
        record = get_record(record_id)
        if not record:
            raise FlowError("Registro local não encontrado.")
        if record.get("checkin_id"):
            raise FlowError("Há check-in associado; revise no HikCentral antes de cancelar.")
        cancel_reservation(hcp(), record, user["username"])
        audit(user["username"], "cancel_reservation_keep_profile", str(record_id), "confirmed")
        flash(request, "message", "Agendamento cancelado. Visitor Information foi mantido.")
        return RedirectResponse("/records", status_code=303)
    except Exception as exc:
        audit(user["username"], "cancel_reservation_keep_profile", str(record_id), "failed")
        flash(request, "error", str(exc)[:350])
        return RedirectResponse(f"/records/{record_id}/edit", status_code=303)
