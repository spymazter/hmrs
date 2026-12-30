"""Let's Encrypt certificate management and nginx HTTPS configuration."""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
from datetime import datetime
from pathlib import Path

from app.config import settings
from app.models import AuditLog

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[A-Za-z]{2,63}$"
)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

NGINX_BIN = "/usr/sbin/nginx"
NGINX_CONFIG_PATH = Path("/etc/nginx/conf.d/default.conf")
CERTBOT_BIN = "certbot"


def _data_root() -> Path:
    url = settings.DATABASE_URL
    if url.startswith("sqlite:///"):
        path = Path(url.replace("sqlite:///", "", 1))
        if not path.is_absolute():
            path = Path.cwd() / path
        return path.resolve().parent
    return Path("/app/data")


def tls_dir() -> Path:
    return _data_root() / "tls"


def state_file() -> Path:
    return tls_dir() / "config.json"


def acme_webroot() -> Path:
    return _data_root() / "acme-webroot"


def certbot_dirs() -> tuple[Path, Path, Path]:
    root = _data_root() / "letsencrypt"
    return root, _data_root() / "letsencrypt-work", _data_root() / "letsencrypt-logs"


def certificate_paths(domain: str) -> tuple[Path, Path]:
    live = certbot_dirs()[0] / "live" / domain
    return live / "fullchain.pem", live / "privkey.pem"


def cert_exists(domain: str) -> bool:
    if not domain:
        return False
    fullchain, privkey = certificate_paths(domain)
    return fullchain.is_file() and privkey.is_file()


def load_state() -> dict:
    defaults = {"domain": "", "email": "", "staging": False, "enabled": False, "updated_at": None}
    try:
        data = json.loads(state_file().read_text())
        if isinstance(data, dict):
            defaults.update({
                "domain": str(data.get("domain") or ""),
                "email": str(data.get("email") or ""),
                "staging": bool(data.get("staging", False)),
                "enabled": bool(data.get("enabled", False)),
                "updated_at": data.get("updated_at"),
            })
    except (OSError, ValueError):
        pass
    return defaults


def save_state(state: dict) -> None:
    directory = tls_dir()
    directory.mkdir(parents=True, exist_ok=True)
    temp = state_file().with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2))
    os.replace(temp, state_file())


def _api_locations(scheme: str) -> str:
    return f"""    location /api/ {{
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto {scheme};
        proxy_read_timeout 600s;
    }}

    location / {{
        try_files $uri $uri/ /index.html;
    }}"""


def render_nginx_config(domain: str | None = None, tls_enabled: bool = False) -> str:
    server_name = domain or "_"
    acme_root = str(acme_webroot())
    challenge = f"""    location /.well-known/acme-challenge/ {{
        root {acme_root};
        default_type "text/plain";
        try_files $uri =404;
    }}"""
    common = f"""    server_name {server_name};
    root /app/frontend/dist;
    index index.html;
    client_max_body_size 100m;
"""
    http_server = f"""server {{
    listen 80;
{common}
{challenge}
"""
    tls_server = ""
    if tls_enabled and domain:
        fullchain, privkey = certificate_paths(domain)
        http_server += """    location / {
        return 301 https://$host$request_uri;
    }
}
"""
        tls_server = f"""
server {{
    listen 443 ssl;
{common}
    ssl_certificate {fullchain};
    ssl_certificate_key {privkey};
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;

{_api_locations("https")}
}}
"""
    else:
        http_server += _api_locations("http") + "\n}\n"
    return http_server + tls_server


def write_nginx_config(domain: str | None = None, tls_enabled: bool = False) -> None:
    target = Path(NGINX_CONFIG_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(render_nginx_config(domain, tls_enabled))
    os.replace(temp, target)


def reload_nginx() -> None:
    test = subprocess.run(
        [NGINX_BIN, "-t"], capture_output=True, text=True, timeout=20, check=False,
    )
    if test.returncode != 0:
        detail = (test.stderr or test.stdout or "invalid nginx configuration").strip()
        raise RuntimeError(f"nginx config test failed: {detail[:500]}")
    result = subprocess.run(
        [NGINX_BIN, "-s", "reload"], capture_output=True, text=True, timeout=20, check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "nginx reload failed").strip()
        raise RuntimeError(f"nginx reload failed: {detail[:500]}")


def ensure_nginx_config() -> None:
    """Write the nginx config from persisted state (called when nginx starts)."""
    state = load_state()
    domain = state.get("domain") or None
    tls_enabled = bool(state.get("enabled") and domain and cert_exists(domain))
    write_nginx_config(domain, tls_enabled)


def certificate_info(domain: str) -> dict | None:
    if not domain:
        return None
    fullchain, privkey = certificate_paths(domain)
    if not fullchain.is_file():
        return None
    info = {"present": True, "private_key": privkey.is_file()}
    try:
        decoded = ssl._ssl._test_decode_cert(str(fullchain))
        info["not_after"] = decoded.get("notAfter")
        info["subject"] = ", ".join(
            f"{key}={value}" for rdn in decoded.get("subject", ()) for key, value in rdn
        )
        info["issuer"] = ", ".join(
            f"{key}={value}" for rdn in decoded.get("issuer", ()) for key, value in rdn
        )
        not_after = decoded.get("notAfter")
        if not_after:
            remaining = ssl.cert_time_to_seconds(not_after) - datetime.now().timestamp()
            info["days_remaining"] = int(remaining // 86400)
    except Exception:
        pass
    return info


def tls_status() -> dict:
    state = load_state()
    domain = state.get("domain") or ""
    cert = certificate_info(domain) if domain else None
    tls_active = bool(state.get("enabled") and domain and cert_exists(domain))
    return {
        "enabled": tls_active,
        "domain": domain,
        "email": state.get("email") or "",
        "staging": bool(state.get("staging", False)),
        "updated_at": state.get("updated_at"),
        "certificate": cert,
        "certbot_available": bool(shutil.which(CERTBOT_BIN)),
        "http_port": 80,
        "https_port": 443,
        "https_url": f"https://{domain}" if domain else None,
    }


def validate_domain(domain: str) -> str:
    value = (domain or "").strip().lower().rstrip(".")
    if not DOMAIN_RE.match(value):
        raise ValueError(
            "Enter a valid public DNS name (for example hrms.example.com); "
            "Let's Encrypt cannot issue certificates for private IP addresses."
        )
    return value


def validate_email(email: str) -> str:
    value = (email or "").strip()
    if not EMAIL_RE.match(value):
        raise ValueError("Enter a valid email address for Let's Encrypt expiry notices")
    return value


def _prepare_challenge(state: dict, domain: str) -> None:
    acme_dir = acme_webroot() / ".well-known" / "acme-challenge"
    acme_dir.mkdir(parents=True, exist_ok=True)
    config_dir, work_dir, logs_dir = certbot_dirs()
    for directory in (config_dir, work_dir, logs_dir):
        directory.mkdir(parents=True, exist_ok=True)
    tls_active = bool(
        state.get("enabled") and state.get("domain") and cert_exists(state["domain"])
    )
    write_nginx_config(state.get("domain") or domain, tls_active)
    reload_nginx()


def _run_certbot(args: list[str], timeout: int = 240) -> str:
    binary = shutil.which(CERTBOT_BIN)
    if not binary:
        raise RuntimeError("certbot is not installed in this container image")
    result = subprocess.run(
        [binary, *args], capture_output=True, text=True, timeout=timeout, check=False,
    )
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
    if result.returncode != 0:
        raise RuntimeError(output[-1500:] or f"certbot exited with {result.returncode}")
    return output


def request_certificate(db, admin, domain: str, email: str, staging: bool = False) -> dict:
    domain = validate_domain(domain)
    email = validate_email(email)
    state = load_state()
    _prepare_challenge(state, domain)
    config_dir, work_dir, logs_dir = certbot_dirs()
    args = [
        "certonly", "--webroot",
        "--webroot-path", str(acme_webroot()),
        "--config-dir", str(config_dir),
        "--work-dir", str(work_dir),
        "--logs-dir", str(logs_dir),
        "--domain", domain,
        "--email", email,
        "--agree-tos",
        "--non-interactive",
        "--no-eff-email",
        "--keep-until-expiring",
    ]
    if staging:
        args.append("--staging")
    _run_certbot(args)
    if not cert_exists(domain):
        raise RuntimeError("certbot finished but the certificate files were not found")
    new_state = {
        "domain": domain,
        "email": email,
        "staging": bool(staging),
        "enabled": True,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    save_state(new_state)
    write_nginx_config(domain, True)
    reload_nginx()
    db.add(AuditLog(
        user_id=admin.id, action="system.tls.request", entity="system",
        details={"domain": domain, "email": email, "staging": bool(staging)},
    ))
    db.commit()
    return tls_status()


def renew_certificate(db, admin) -> dict:
    state = load_state()
    domain = state.get("domain") or ""
    if not state.get("enabled") or not domain:
        raise ValueError("No HTTPS certificate is configured yet")
    _prepare_challenge(state, domain)
    config_dir, work_dir, logs_dir = certbot_dirs()
    output = _run_certbot([
        "renew", "--non-interactive", "--quiet",
        "--config-dir", str(config_dir),
        "--work-dir", str(work_dir),
        "--logs-dir", str(logs_dir),
    ])
    if not cert_exists(domain):
        raise RuntimeError("certificate files are missing after renewal")
    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    save_state(state)
    write_nginx_config(domain, True)
    reload_nginx()
    db.add(AuditLog(
        user_id=admin.id, action="system.tls.renew", entity="system",
        details={"domain": domain, "message": output[-500:]},
    ))
    db.commit()
    return tls_status()
