from __future__ import annotations

import argparse
import datetime as dt
from contextlib import closing
from html.parser import HTMLParser
import http.cookiejar
import ipaddress
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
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


def csrf_from(page: bytes | str) -> str:
    parser = CsrfParser()
    parser.feed(page.decode("utf-8") if isinstance(page, bytes) else page)
    if not parser.token:
        raise RuntimeError("A página não forneceu o token CSRF.")
    return parser.token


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


def apache_config(root: Path, port: int, backend_port: int, temp: Path,
                  cert_path: Path, key_path: Path) -> str:
    quote = lambda path: str(path).replace("\\", "/")
    modules = root / "modules"
    return f'''ServerRoot "{quote(root)}"
Listen 127.0.0.1:{port}
ServerName localhost
PidFile "{quote(temp / 'httpd.pid')}"
ErrorLog "{quote(temp / 'apache-error.log')}"
LogLevel warn
LoadModule authz_core_module "{quote(modules / 'mod_authz_core.so')}"
LoadModule authz_host_module "{quote(modules / 'mod_authz_host.so')}"
LoadModule log_config_module "{quote(modules / 'mod_log_config.so')}"
LoadModule headers_module "{quote(modules / 'mod_headers.so')}"
LoadModule proxy_module "{quote(modules / 'mod_proxy.so')}"
LoadModule proxy_http_module "{quote(modules / 'mod_proxy_http.so')}"
LoadModule socache_shmcb_module "{quote(modules / 'mod_socache_shmcb.so')}"
LoadModule ssl_module "{quote(modules / 'mod_ssl.so')}"
LogFormat "%h %l %u %t \\"%r\\" %>s %b" common
CustomLog "{quote(temp / 'apache-access.log')}" common
<VirtualHost 127.0.0.1:{port}>
  SSLEngine on
  SSLCertificateFile "{quote(cert_path)}"
  SSLCertificateKeyFile "{quote(key_path)}"
  ProxyRequests Off
  ProxyPreserveHost On
  RequestHeader set X-Forwarded-Proto "https"
  ProxyPass / http://127.0.0.1:{backend_port}/ retry=0
  ProxyPassReverse / http://127.0.0.1:{backend_port}/
</VirtualHost>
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
    python_env = os.environ.copy()
    with tempfile.TemporaryDirectory(prefix="apirenato-xampp-qa-") as temp_name:
        temp = Path(temp_name)
        data_dir = temp / "data"
        data_dir.mkdir()
        python_env.update({
            "APP_SECRET": "qa-" + os.urandom(48).hex(),
            "APP_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
            "APP_SECURE_COOKIES": "true",
            "APP_DATA_DIR": str(data_dir),
            "APP_DB_PATH": str(temp / "qa.sqlite3"),
        })
        conf = temp / "httpd.conf"
        cert_path, key_path = certificate_pair(temp)
        conf.write_text(apache_config(apache_root, proxy_port, backend_port, temp,
                                      cert_path, key_path), encoding="utf-8")
        with (temp / "uvicorn.log").open("wb") as uvicorn_log, (temp / "apache-console.log").open("wb") as apache_log:
            backend = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                 "--port", str(backend_port), "--proxy-headers", "--forwarded-allow-ips=127.0.0.1"],
                cwd=repo, env=python_env, stdout=uvicorn_log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            proxy: subprocess.Popen | None = None
            try:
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
                settings_form = urllib.parse.urlencode({
                    "csrf": csrf_from(settings_page), "hik_url": "https://hikcentral.qa.invalid",
                    "hik_key": "qa-key", "hik_secret": "temporary-qa-secret",
                    "renato_cpf": "12345678900", "renato_password": "temporary-renato-secret",
                    "validity_start": "00:00:00", "validity_end": "23:59:59",
                }).encode()
                with opener.open(urllib.request.Request(
                        f"https://127.0.0.1:{proxy_port}/settings", data=settings_form), timeout=3) as response:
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
                import sqlite3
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
    print("XAMPP HTTPS Apache to FastAPI: setup, logout/login, settings save, encrypted credentials and Secure cookie passed; temporary data removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())



