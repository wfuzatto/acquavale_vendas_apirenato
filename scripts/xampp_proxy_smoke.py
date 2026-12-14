from __future__ import annotations

import argparse
import base64
import datetime as dt
from contextlib import closing
import hashlib
import hmac
from html.parser import HTMLParser
import http.cookiejar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
import re
import socket
import ssl
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from cryptography.fernet import Fernet
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


class CsrfParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.token = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "input" and values.get("name") == "csrf":
            self.token = values.get("value") or ""


class LegacyLoginCollisionHandler(BaseHTTPRequestHandler):
    """Simulate the existing XAMPP global /login route to the legacy PMS."""
    def log_message(self, _format: str, *_args) -> None:
        pass

    def do_GET(self) -> None:
        body = b"legacy PMS login"
        self.send_response(200)
        self.send_header("Set-Cookie", "PHPSESSID=legacy-session; Path=/")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def csrf_from(page: bytes | str) -> str:
    parser = CsrfParser()
    parser.feed(page.decode("utf-8") if isinstance(page, bytes) else page)
    if not parser.token:
        raise RuntimeError("A página não forneceu o token CSRF.")
    return parser.token


def hidden_value(page: bytes | str, name: str) -> str:
    source = page.decode("utf-8") if isinstance(page, bytes) else page
    match = re.search(r'name="' + re.escape(name) + r'" value="([^"]+)"', source)
    if not match:
        raise RuntimeError(f"O formulário não forneceu {name}.")
    return match.group(1)


def multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes, str]] | None = None) -> tuple[bytes, str]:
    boundary = "----apirenato-qa-boundary"
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                      f"{value}\r\n").encode("utf-8"))
    for name, (filename, content, content_type) in (files or {}).items():
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
                      f"Content-Type: {content_type}\r\n\r\n").encode("utf-8") + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_http(url: str, process: subprocess.Popen, timeout: float = 30) -> tuple[int, bytes]:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Processo encerrou com código {process.returncode}.")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return response.status, response.read()
        except Exception as exc:  # Retry while the local test servers start.
            last_error = exc
            time.sleep(0.25)
    raise RuntimeError(f"Tempo esgotado ao consultar {url}: {last_error}")


def certificate_pair(temp: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(minutes=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = temp / "qa-cert.pem", temp / "qa-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_path, key_path


class MockHikCentralHandler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        server = self.server
        path = urllib.parse.urlsplit(self.path).path
        md5 = base64.b64encode(hashlib.md5(body).digest()).decode("ascii")
        timestamp = self.headers.get("x-ca-timestamp", "")
        nonce = self.headers.get("x-ca-nonce", "")
        canonical = (f"POST\n*/*\n{md5}\napplication/json\n"
                     f"x-ca-key:{server.key}\nx-ca-nonce:{nonce}\n"
                     f"x-ca-timestamp:{timestamp}\n{path}")
        signature = base64.b64encode(hmac.new(server.secret.encode(), canonical.encode(), hashlib.sha256).digest()).decode("ascii")
        valid = (self.headers.get("x-ca-key") == server.key
                 and self.headers.get("Content-MD5") == md5
                 and hmac.compare_digest(self.headers.get("x-ca-signature", ""), signature)
                 and timestamp.isdigit() and abs(int(time.time() * 1000) - int(timestamp)) < 300_000
                 and nonce not in server.nonces)
        if not valid:
            self._send(401, {"error": "HMAC inválido ou nonce repetido"})
            return
        server.nonces.add(nonce)
        try:
            payload = json.loads(body or b"{}")
            result = self._dispatch(path, payload)
            self._send(200, {"code": "0", "data": result})
        except Exception as exc:
            self._send(500, {"error": str(exc)[:180]})

    def _send(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _dispatch(self, path: str, payload: dict) -> dict:
        server = self.server
        if path.endswith("/acs/v1/privilege/group"):
            levels = [{"privilegeGroupId": "qa-level-1", "privilegeGroupName": "QA Level Vale"}]
            return {"list": levels, "total": len(levels)}
        if path.endswith("/visitor/v1/visitorgroups"):
            groups = [{"indexCode": "qa-group-1", "baseInfo": {"name": "QA Grupo Vale"}},
                      {"indexCode": "qa-group-2", "baseInfo": {"name": "QA Grupo Serra"}}]
            return {"VisitorGroupList": {"VisitorGroup": groups}}
        if path.endswith("/visitor/v2/appointment"):
            info = payload["visitorInfoList"][0]["VisitorInfo"]
            visitor_id = str(info.get("visitorId") or "qa-visitor-1")
            previous = server.profiles.get(visitor_id, {})
            profile = {**previous, **info, "visitorId": visitor_id}
            profile.setdefault("cards", [])
            profile.setdefault("faces", [])
            server.profiles[visitor_id] = profile
            appointment_id = f"qa-appointment-{server.next_appointment_id}"
            server.next_appointment_id += 1
            server.appointments[appointment_id] = {
                "appointRecordId": appointment_id, "visitorId": visitor_id,
                "appointStartTime": payload["appointStartTime"],
                "appointEndTime": payload["appointEndTime"],
                "VisitorInfoList": [{"VisitorInfo": dict(profile)}],
                "accessInfo": payload["accessInfo"], "appointStatus": "0"}
            return {"appointRecordId": appointment_id, "visitorId": visitor_id}
        if path.endswith("/visitor/v2/appointment/update"):
            old_id = str(payload["appointRecordId"])
            old = server.appointments.pop(old_id)
            info = payload["visitorInfoList"][0]["VisitorInfo"]
            visitor_id = str(old["visitorId"])
            profile = {**server.profiles[visitor_id], **info, "visitorId": visitor_id}
            server.profiles[visitor_id] = profile
            appointment_id = f"qa-appointment-{server.next_appointment_id}"
            server.next_appointment_id += 1
            server.appointments[appointment_id] = {
                "appointRecordId": appointment_id, "visitorId": visitor_id,
                "appointStartTime": payload["appointStartTime"],
                "appointEndTime": payload["appointEndTime"],
                "VisitorInfoList": [{"VisitorInfo": dict(profile)}],
                "accessInfo": payload["accessInfo"], "appointStatus": "0"}
            return {"appointRecordId": appointment_id, "visitorId": visitor_id}
        if path.endswith("/visitor/v1/appointment/appointmentlist"):
            start = dt.datetime.fromisoformat(payload["appointStartTime"])
            end = dt.datetime.fromisoformat(payload["appointEndTime"])
            rows = []
            for row in server.appointments.values():
                row_start = dt.datetime.fromisoformat(row["appointStartTime"])
                row_end = dt.datetime.fromisoformat(row["appointEndTime"])
                if row_start <= end and row_end >= start:
                    rows.append(row)
            page_size = int(payload.get("pageSize", 100))
            page_no = int(payload.get("pageNo", 1))
            return {"list": rows[(page_no - 1) * page_size:page_no * page_size], "total": len(rows)}
        if path.endswith("/visitor/v1/visitor/single/visitorinfo"):
            visitor_id = str(payload["visitorId"])
            return {"VisitorInfo": dict(server.profiles[visitor_id])}
        if path.endswith("/visitor/v1/appointment/getVisitorStatus"):
            visitor_id = str(payload["visitorId"])
            active = any(row["visitorId"] == visitor_id for row in server.appointments.values())
            return {"visitorStatus": "0" if active else "1"}
        if path.endswith("/visitor/v1/appointment/single/delete"):
            server.appointments.pop(str(payload["appointRecordId"]), None)
            return {}
        if path.endswith("/resource/v1/person/single/update"):
            profile = server.profiles[str(payload["personId"])]
            profile.update({"visitorGivenName": payload["personGivenName"],
                            "visitorFamilyName": payload["personFamilyName"],
                            "remark": payload.get("remark", "")})
            if "cards" in payload:
                profile["cards"] = payload["cards"]
            return {}
        if path.endswith("/resource/v1/person/face/update"):
            server.profiles[str(payload["personId"])]["faces"] = [{"faceData": payload["faceData"]}]
            return {}
        if path.endswith("/visitor/v1/auth/reapplication"):
            return {}
        if path.endswith("/resource/v1/person/personId/personInfo"):
            profile = server.profiles[str(payload["personId"])]
            return {"personId": str(payload["personId"]),
                    "personGivenName": profile.get("visitorGivenName", ""),
                    "personFamilyName": profile.get("visitorFamilyName", ""),
                    "remark": profile.get("remark", ""), "cards": profile.get("cards", []),
                    "personPhoto": ({"picUri": "qa-face-uri"} if profile.get("faces") else {})}
        raise ValueError(f"Endpoint inesperado no mock: {path}")


def start_mock_hikcentral(cert_path: Path, key_path: Path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHikCentralHandler)
    server.key = "qa-hik-key"
    server.secret = "qa-hik-secret"
    server.nonces = set()
    server.appointments = {}
    server.profiles = {}
    server.next_appointment_id = 1
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def post_form(opener, url: str, fields: dict[str, str], files=None):
    if files:
        body, content_type = multipart(fields, files)
    else:
        body = urllib.parse.urlencode(fields).encode()
        content_type = "application/x-www-form-urlencoded"
    request = urllib.request.Request(url, data=body, headers={"Content-Type": content_type})
    return opener.open(request, timeout=10)


def apache_config(root: Path, port: int, backend_port: int, temp: Path,
                  cert_path: Path, key_path: Path, vhost_template: Path,
                  legacy_login_port: int) -> str:
    quote = lambda path: str(path).replace("\\", "/")
    modules = root / "modules"
    vhost = vhost_template.read_text(encoding="utf-8")
    vhost = (re.sub(r"(?m)^Listen\s+\d+\s*$", f"Listen 127.0.0.1:{port}", vhost)
             .replace("<VirtualHost *:8443>", f"<VirtualHost 127.0.0.1:{port}>")
             .replace("<VirtualHost *:8444>", f"<VirtualHost 127.0.0.1:{port}>")
             .replace("catraca.exemplo.interno", "127.0.0.1")
             .replace("C:/caminho/certificado.crt", quote(cert_path))
             .replace("C:/caminho/chave-privada.key", quote(key_path))
             .replace("127.0.0.1:8080", f"127.0.0.1:{backend_port}")
             .replace("logs/apirenato-error.log", quote(temp / "apache-error.log"))
             .replace("logs/apirenato-access.log", quote(temp / "apache-access.log")))
    return f'''ServerRoot "{quote(root)}"
ServerName localhost
PidFile "{quote(temp / 'httpd.pid')}"
ErrorLog "{quote(temp / 'apache-main-error.log')}"
LogLevel warn
LoadModule authz_core_module "{quote(modules / 'mod_authz_core.so')}"
LoadModule authz_host_module "{quote(modules / 'mod_authz_host.so')}"
LoadModule log_config_module "{quote(modules / 'mod_log_config.so')}"
LoadModule headers_module "{quote(modules / 'mod_headers.so')}"
LoadModule env_module "{quote(modules / 'mod_env.so')}"
LoadModule rewrite_module "{quote(modules / 'mod_rewrite.so')}"
LoadModule proxy_module "{quote(modules / 'mod_proxy.so')}"
LoadModule proxy_http_module "{quote(modules / 'mod_proxy_http.so')}"
LoadModule socache_shmcb_module "{quote(modules / 'mod_socache_shmcb.so')}"
LoadModule ssl_module "{quote(modules / 'mod_ssl.so')}"
LogFormat "%h %l %u %t \\"%r\\" %>s %b" common
CustomLog "{quote(temp / 'apache-access.log')}" common
ProxyPass /login http://127.0.0.1:{legacy_login_port}/login
ProxyPassReverse /login http://127.0.0.1:{legacy_login_port}/login
ProxyPassMatch "^/login(/.*)?$" "http://127.0.0.1:{legacy_login_port}/$1"
{vhost}
'''


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test FastAPI behind XAMPP Apache without changing its active config.")
    parser.add_argument("--httpd", type=Path, default=Path(r"C:\xampp\apache\bin\httpd.exe"))
    args = parser.parse_args()
    executable = args.httpd.resolve()
    if not executable.is_file():
        parser.error(f"httpd.exe não encontrado: {executable}")

    repo = Path(__file__).resolve().parents[1]
    apache_root = executable.parent.parent
    backend_port, proxy_port = free_port(), free_port()
    legacy_login_port = free_port()
    python_env = os.environ.copy()
    with tempfile.TemporaryDirectory(prefix="apirenato-xampp-qa-") as temp_name:
        temp = Path(temp_name)
        data_dir = temp / "data"
        data_dir.mkdir()
        python_env.update({
            "APP_SECRET": "qa-" + os.urandom(48).hex(),
            "APP_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
            "APP_SECURE_COOKIES": "true",
            # Do not inherit a developer's bootstrap admin password from .env;
            # this E2E must exercise first-account setup in its temporary DB.
            "APP_ADMIN_PASSWORD": "",
            "APP_DATA_DIR": str(data_dir),
            "APP_DB_PATH": str(temp / "qa.sqlite3"),
        })
        conf = temp / "httpd.conf"
        cert_path, key_path = certificate_pair(temp)
        app_url = f"https://127.0.0.1:{proxy_port}"
        conf.write_text(apache_config(apache_root, proxy_port, backend_port, temp,
                                      cert_path, key_path,
                                      repo / "deploy" / "xampp" / "apirenato-isolated-port.conf.example",
                                      legacy_login_port),
                        encoding="utf-8")
        with (temp / "uvicorn.log").open("wb") as uvicorn_log, (temp / "apache-console.log").open("wb") as apache_log:
            backend = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                 "--port", str(backend_port), "--proxy-headers", "--forwarded-allow-ips=127.0.0.1"],
                cwd=repo, env=python_env, stdout=uvicorn_log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            proxy: subprocess.Popen | None = None
            mock: ThreadingHTTPServer | None = None
            mock_thread: threading.Thread | None = None
            legacy_login = ThreadingHTTPServer(("127.0.0.1", legacy_login_port), LegacyLoginCollisionHandler)
            legacy_login_thread = threading.Thread(target=legacy_login.serve_forever, daemon=True)
            legacy_login_thread.start()
            try:
                mock, mock_thread = start_mock_hikcentral(cert_path, key_path)
                hik_url = f"https://127.0.0.1:{mock.server_port}"
                wait_http(f"http://127.0.0.1:{backend_port}/health", backend)
                proxy = subprocess.Popen(
                    [str(executable), "-f", str(conf)], cwd=apache_root,
                    stdout=apache_log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                tls_context = ssl.create_default_context(cafile=str(cert_path))
                with urllib.request.urlopen(f"https://127.0.0.1:{proxy_port}/health",
                                            context=tls_context, timeout=3) as response:
                    status, health_body = response.status, response.read()
                health = json.loads(health_body)
                if status != 200 or health != {"ok": True, "service": "apirenato-web"}:
                    raise RuntimeError("O proxy Apache não encaminhou /health corretamente.")
                opener = urllib.request.build_opener(
                    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
                    urllib.request.HTTPSHandler(context=tls_context),
                )
                with opener.open(f"https://127.0.0.1:{proxy_port}/setup", timeout=3) as response:
                    setup_page = response.read()
                    set_cookie = response.headers.get("Set-Cookie", "")
                if "secure" not in set_cookie.casefold():
                    raise RuntimeError("O cookie da sessão não veio marcado como Secure via HTTPS.")
                with opener.open(f"https://127.0.0.1:{proxy_port}/login", timeout=3) as response:
                    login_page = response.read().decode("utf-8")
                    login_cookie = response.headers.get("Set-Cookie", "")
                if "PHPSESSID" in login_cookie or "name=\"username\"" not in login_page:
                    cookie_name = login_cookie.split("=", 1)[0] if login_cookie else "(nenhum)"
                    has_username = 'name="username"' in login_page
                    raise RuntimeError("/login não chegou corretamente ao APIRenato: "
                                       f"cookie={cookie_name}, formulário_username={has_username}.")
                setup_form = urllib.parse.urlencode({
                    "csrf": csrf_from(setup_page), "username": "qa-admin",
                    "password": "temporary-qa-password-123",
                }).encode()
                with opener.open(urllib.request.Request(
                        f"https://127.0.0.1:{proxy_port}/setup", data=setup_form), timeout=3) as response:
                    settings_page = response.read()
                    if response.status != 200 or response.geturl().endswith("/login"):
                        raise RuntimeError("A configuração inicial não abriu a tela autenticada de configurações.")
                page_text = settings_page.decode("utf-8")
                for label in ("HikCentral OpenAPI", "API Renato / Expresso", "Padrões de cadastro"):
                    if label not in page_text:
                        raise RuntimeError(f"A tela de configurações não mostrou a seção {label}.")
                settings_form = {
                    "csrf": csrf_from(settings_page), "hik_url": hik_url,
                    "hik_key": mock.key, "hik_secret": mock.secret,
                    "hik_ca_file": str(cert_path),
                    "renato_cpf": "12345678900", "renato_password": "temporary-renato-secret",
                    "validity_start": "00:00:00", "validity_end": "23:59:59",
                }
                with post_form(opener, f"{app_url}/settings", settings_form) as response:
                    saved_page = response.read().decode("utf-8")
                if "Configurações salvas" not in saved_page:
                    raise RuntimeError("A tela não confirmou o salvamento das configurações.")
                if "temporary-qa-secret" in saved_page or "temporary-renato-secret" in saved_page:
                    raise RuntimeError("Uma credencial de configuração apareceu no HTML.")
                logout_form = urllib.parse.urlencode({"csrf": csrf_from(saved_page)}).encode()
                with opener.open(urllib.request.Request(
                        f"https://127.0.0.1:{proxy_port}/logout", data=logout_form), timeout=3) as response:
                    login_page = response.read()
                    if not response.geturl().endswith("/login"):
                        raise RuntimeError("O logout não redirecionou para a tela de login.")
                with opener.open(f"https://127.0.0.1:{proxy_port}/settings", timeout=3) as response:
                    denied_page = response.read()
                    if not response.geturl().endswith("/login"):
                        raise RuntimeError("Uma sessão encerrada ainda acessou as configurações.")
                login_form = urllib.parse.urlencode({
                    "csrf": csrf_from(denied_page), "username": "qa-admin",
                    "password": "temporary-qa-password-123",
                }).encode()
                with opener.open(urllib.request.Request(
                        f"https://127.0.0.1:{proxy_port}/login", data=login_form), timeout=3) as response:
                    registration_page = response.read().decode("utf-8")
                    if response.status != 200 or not response.geturl().endswith("/register"):
                        raise RuntimeError("O login válido não abriu o formulário de cadastro.")
                if "Novo cadastro" not in registration_page:
                    raise RuntimeError("O formulário de cadastro não foi renderizado após login.")
                with opener.open(f"https://127.0.0.1:{proxy_port}/settings", timeout=3) as response:
                    relogin_settings = response.read().decode("utf-8")
                if "HikCentral OpenAPI" not in relogin_settings:
                    raise RuntimeError("A sessão autenticada não retornou à tela de configurações.")

                settings_csrf = csrf_from(relogin_settings)
                with post_form(opener, f"{app_url}/settings/sync-hikcentral", {"csrf": settings_csrf}) as response:
                    synced_settings = response.read().decode("utf-8")
                if "QA Grupo Vale" not in synced_settings or "QA Level Vale" not in synced_settings:
                    raise RuntimeError("A sincronização dos grupos e níveis não atravessou Apache/FastAPI/HikCentral.")

                arrival = dt.date.today() + dt.timedelta(days=5)
                departure = arrival + dt.timedelta(days=1)
                registration_url = f"{app_url}/register"
                with opener.open(registration_url, timeout=3) as response:
                    registration_page = response.read()
                registration_fields = {
                    "csrf": csrf_from(registration_page),
                    "submission_token": hidden_value(registration_page, "submission_token"),
                    "first_name": "QA", "last_name": "Visitante", "visitor_group": "QA Grupo Vale",
                    "gender": "1",
                    "level_id": "qa-level-1", "level_name": "QA Level Vale", "apartment": "QA-101",
                    "reservation_code": "", "entry_date": arrival.isoformat(),
                    "exit_date": departure.isoformat(), "card_number": "QASMOKE01",
                }
                with post_form(opener, registration_url, registration_fields,
                               {"photo": ("qa-face.jpg", b"\xff\xd8\xffqa-facial-data", "image/jpeg")}) as response:
                    if not response.geturl().endswith("/records"):
                        raise RuntimeError("O cadastro integrado não concluiu no histórico: "
                                           f"{response.geturl()} · {response.read().decode('utf-8')[:1200]}")
                    records_page = response.read().decode("utf-8")
                if "QA Visitante" not in records_page:
                    raise RuntimeError("O cadastro integrado não apareceu no histórico.")
                with closing(sqlite3.connect(temp / "qa.sqlite3")) as database:
                    record = database.execute(
                        "SELECT id,visitor_id,appointment_id FROM records ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                if not record:
                    raise RuntimeError("O cadastro não foi persistido localmente.")
                record_id, visitor_id, old_appointment_id = record
                profile = mock.profiles.get(visitor_id) or {}
                if (profile.get("visitorGivenName"), profile.get("visitorFamilyName"), profile.get("remark")) != (
                        "QA", "Visitante", "QA-101"):
                    raise RuntimeError("O Visitor Information inicial divergiu no mock HikCentral.")
                if not profile.get("cards") or not profile.get("faces"):
                    raise RuntimeError("Cartão e foto não foram enviados e confirmados no mock HikCentral.")

                edit_url = f"{app_url}/records/{record_id}/edit"
                with opener.open(edit_url, timeout=3) as response:
                    edit_page = response.read()
                updated_face = b"\xff\xd8\xffqa-facial-updated"
                with post_form(opener, f"{app_url}/records/{record_id}/profile", {
                    "csrf": csrf_from(edit_page), "first_name": "QA-Teste", "last_name": "Visitante-Teste",
                    "apartment": "QA-101-Teste", "card_number": "QASMOKE02",
                }, {"photo": ("qa-face-updated.jpg", updated_face, "image/jpeg")}) as response:
                    response.read()
                profile = mock.profiles[visitor_id]
                if (profile.get("visitorGivenName"), profile.get("visitorFamilyName"), profile.get("remark")) != (
                        "QA-Teste", "Visitante-Teste", "QA-101-Teste"):
                    raise RuntimeError("A edição de Visitor Information não foi confirmada no mock HikCentral.")
                if profile.get("cards") != [{"cardNo": "QASMOKE02"}]:
                    raise RuntimeError("A substituição da pulseira não foi confirmada.")
                if profile.get("faces") != [{"faceData": base64.b64encode(updated_face).decode("ascii")}]:
                    raise RuntimeError("A substituição da foto não foi confirmada.")

                with closing(sqlite3.connect(temp / "qa.sqlite3")) as database:
                    edited_names = database.execute(
                        "SELECT first_name,last_name,apartment FROM records WHERE id=?", (record_id,)).fetchone()
                if edited_names != ("QA-Teste", "Visitante-Teste", "QA-101-Teste"):
                    raise RuntimeError(f"A edição não foi persistida no histórico: {edited_names}")

                new_arrival, new_departure = arrival + dt.timedelta(days=1), departure + dt.timedelta(days=1)
                with opener.open(edit_url, timeout=3) as response:
                    edit_page = response.read()
                with post_form(opener, f"{app_url}/records/{record_id}/reservation", {
                    "csrf": csrf_from(edit_page), "entry_date": new_arrival.isoformat(),
                    "exit_date": new_departure.isoformat(), "apartment": "QA-202-Teste",
                    "visitor_group": "QA Grupo Serra",
                }) as response:
                    response.read()
                with closing(sqlite3.connect(temp / "qa.sqlite3")) as database:
                    record = database.execute(
                        "SELECT appointment_id,entry_at,exit_at,apartment,visitor_group,status FROM records WHERE id=?",
                        (record_id,)).fetchone()
                new_appointment_id = record[0]
                if (new_appointment_id == old_appointment_id or old_appointment_id in mock.appointments
                        or new_appointment_id not in mock.appointments):
                    raise RuntimeError("A edição via API não renovou e confirmou o ID da reserva.")
                if mock.appointments[new_appointment_id]["visitorId"] != visitor_id:
                    raise RuntimeError("A edição da reserva alterou indevidamente o Visitor ID.")
                if (record[1][:10], record[2][:10], record[3], record[4]) != (
                        new_arrival.isoformat(), new_departure.isoformat(), "QA-202-Teste", "QA Grupo Serra"):
                    raise RuntimeError("As novas datas, apartamento ou grupo não foram persistidos.")
                filtered_url = (f"{app_url}/records?entry_from={new_arrival.isoformat()}"
                                f"&exit_to={new_departure.isoformat()}&term=QA-202-Teste")
                with opener.open(filtered_url, timeout=10) as response:
                    search_page = response.read().decode("utf-8")
                if "QA-Teste Visitante-Teste" not in search_page:
                    raise RuntimeError("A busca integrada por entrada/saída/apartamento não encontrou a reserva nova: "
                                       f"{search_page[-1000:]}")

                with opener.open(edit_url, timeout=3) as response:
                    edit_page = response.read()
                with post_form(opener, f"{app_url}/records/{record_id}/cancel",
                               {"csrf": csrf_from(edit_page)}) as response:
                    response.read()
                with closing(sqlite3.connect(temp / "qa.sqlite3")) as database:
                    status = database.execute("SELECT status FROM records WHERE id=?", (record_id,)).fetchone()[0]
                if status != "cancelled" or mock.appointments or visitor_id not in mock.profiles:
                    raise RuntimeError("O cancelamento não preservou o Visitor Information ou deixou reserva ativa.")

                with closing(sqlite3.connect(temp / "qa.sqlite3")) as database:
                    rows = dict(database.execute(
                        "SELECT name,encrypted FROM settings WHERE name IN ('hik_secret','renato_password')"
                    ).fetchall())
                    if rows != {"hik_secret": 1, "renato_password": 1}:
                        raise RuntimeError("As credenciais de QA não foram armazenadas criptografadas.")
            finally:
                if proxy is not None and proxy.poll() is None:
                    proxy.terminate()
                    try:
                        proxy.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proxy.kill()
                        proxy.wait(timeout=5)
                if backend.poll() is None:
                    backend.terminate()
                    try:
                        backend.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        backend.kill()
                        backend.wait(timeout=5)
                if mock is not None:
                    mock.shutdown()
                    mock.server_close()
                if mock_thread is not None:
                    mock_thread.join(timeout=5)
                legacy_login.shutdown()
                legacy_login.server_close()
                legacy_login_thread.join(timeout=5)
    print("XAMPP HTTPS E2E: setup/login/logout, settings, HMAC-verified mock HikCentral, registration, profile/card/face edit, reservation replacement, date/apartment search, cancellation with Visitor Information retained, and Secure cookie passed; temporary data removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())






