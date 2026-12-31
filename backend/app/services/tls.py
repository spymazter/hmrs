"""Let's Encrypt certificate management and nginx HTTPS configuration."""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from app.config import settings
from app.models import AuditLog

_dns_thread: threading.Thread | None = None
_renewal_thread: threading.Thread | None = None
_renewal_lock = threading.Lock()
_pending_lock = threading.RLock()

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[A-Za-z]{2,63}$"
)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

NGINX_BIN = "/usr/sbin/nginx"
NGINX_CONFIG_PATH = Path("/etc/nginx/conf.d/default.conf")
CERTBOT_BIN = "certbot"
LEGO_BIN = "lego"
SUPERVISORCTL_BIN = "supervisorctl"
PRODUCTION_ACME_SERVER = "https://acme-v02.api.letsencrypt.org/directory"
STAGING_ACME_SERVER = "https://acme-staging-v02.api.letsencrypt.org/directory"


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


def lego_dir() -> Path:
    return tls_dir() / "lego"


def lego_available() -> bool:
    return bool(shutil.which(LEGO_BIN))


def _auto_renew_file() -> Path:
    return tls_dir() / "auto-renew.json"


def load_auto_renew() -> dict | None:
    try:
        data = json.loads(_auto_renew_file().read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_auto_renew(**fields) -> None:
    directory = tls_dir()
    directory.mkdir(parents=True, exist_ok=True)
    data = load_auto_renew() or {}
    data.update(fields)
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    temp = _auto_renew_file().with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2))
    os.replace(temp, _auto_renew_file())


def load_state() -> dict:
    defaults = {
        "domain": "", "email": "", "staging": False, "enabled": False,
        "updated_at": None, "method": "http",
    }
    try:
        data = json.loads(state_file().read_text())
        if isinstance(data, dict):
            defaults.update({
                "domain": str(data.get("domain") or ""),
                "email": str(data.get("email") or ""),
                "staging": bool(data.get("staging", False)),
                "enabled": bool(data.get("enabled", False)),
                "updated_at": data.get("updated_at"),
                "method": str(data.get("method") or "http"),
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


def _pending_file() -> Path:
    return tls_dir() / "dns-pending.json"


def _challenge_file() -> Path:
    return tls_dir() / "dns-challenge.txt"


def _continue_file() -> Path:
    return tls_dir() / "dns-continue"


def _cancel_file() -> Path:
    return tls_dir() / "dns-cancel"


def _read_pending() -> dict | None:
    with _pending_lock:
        try:
            data = json.loads(_pending_file().read_text())
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None


def _write_pending(**fields) -> dict:
    with _pending_lock:
        current = _read_pending() or {}
        current.update(fields)
        current["updated_at"] = datetime.now().isoformat(timespec="seconds")
        tls_dir().mkdir(parents=True, exist_ok=True)
        temp = _pending_file().with_name(f"dns-pending-{threading.get_ident()}.tmp")
        temp.write_text(json.dumps(current, indent=2))
        os.replace(temp, _pending_file())
        return current


def _record_audit(admin_id: int | None, action: str, details: dict) -> None:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        db.add(AuditLog(user_id=admin_id, action=action, entity="system", details=details))
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


def _write_dns_hooks() -> tuple[str, str]:
    hooks = tls_dir() / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    tls_path = repr(str(tls_dir()))
    auth = hooks / "dns_auth.py"
    auth.write_text(
        "#!/usr/bin/env python3\n"
        "import os, time\n"
        "from pathlib import Path\n"
        f"tls = Path({tls_path})\n"
        "domain = os.environ.get('CERTBOT_DOMAIN', '')\n"
        "validation = os.environ.get('CERTBOT_VALIDATION', '')\n"
        "(tls / 'dns-challenge.txt').write_text(domain + '\\n' + validation + '\\n')\n"
        "deadline = time.time() + 3600\n"
        "while time.time() < deadline:\n"
        "    if (tls / 'dns-cancel').exists():\n"
        "        raise SystemExit(1)\n"
        "    if (tls / 'dns-continue').exists():\n"
        "        break\n"
        "    time.sleep(1)\n"
        "else:\n"
        "    raise SystemExit(1)\n"
    )
    cleanup = hooks / "dns_cleanup.py"
    cleanup.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        f"Path({repr(str(_challenge_file()))}).unlink(missing_ok=True)\n"
    )
    auth.chmod(0o755)
    cleanup.chmod(0o755)
    return str(auth), str(cleanup)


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

    location = /hrms-android.apk {{
        alias /app/downloads/hrms-android.apk;
        types {{ application/vnd.android.package-archive apk; }}
        default_type application/vnd.android.package-archive;
        add_header Content-Disposition 'attachment; filename="hrms-android.apk"' always;
        add_header Cache-Control "no-cache" always;
    }}

    location = /downloads/hrms-android.apk {{
        alias /app/downloads/hrms-android.apk;
        types {{ application/vnd.android.package-archive apk; }}
        default_type application/vnd.android.package-archive;
        add_header Content-Disposition 'attachment; filename="hrms-android.apk"' always;
        add_header Cache-Control "no-cache" always;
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
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "strict-origin-when-cross-origin" always;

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


def _pending_status() -> dict | None:
    pending = _read_pending()
    if not pending:
        return None
    state = str(pending.get("status") or "")
    active = state in ("starting", "waiting_dns", "verifying", "renewing")
    worker_alive = (
        (_dns_thread is not None and _dns_thread.is_alive())
        or (_renewal_thread is not None and _renewal_thread.is_alive())
        or _renewal_lock.locked()
    )
    if active and not worker_alive:
        pending["status"] = "error"
        pending["message"] = (
            pending.get("message")
            or "Certificate process stopped unexpectedly. Start a new request."
        )
        state = "error"
    if state in ("starting", "waiting_dns") and _challenge_file().is_file():
        lines = _challenge_file().read_text().splitlines()
        if len(lines) >= 2:
            pending["status"] = "waiting_dns"
            pending["record_name"] = f"_acme-challenge.{lines[0].strip()}"
            pending["record_value"] = lines[1].strip()
    return pending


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
        "method": state.get("method") or "http",
        "certificate": cert,
        "pending": _pending_status(),
        "certbot_available": bool(shutil.which(CERTBOT_BIN)),
        "auto_renewal": {
            "available": lego_available(),
            "renew_before_days": settings.TLS_RENEW_BEFORE_DAYS,
            "check_interval_hours": settings.TLS_RENEW_CHECK_HOURS,
            "last": load_auto_renew(),
        },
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


def _run_dns_request(
    admin_id: int, domain: str, email: str, staging: bool, force_renew: bool,
) -> None:
    global _dns_thread
    try:
        auth_hook, cleanup_hook = _write_dns_hooks()
        config_dir, work_dir, logs_dir = certbot_dirs()
        for directory in (config_dir, work_dir, logs_dir):
            directory.mkdir(parents=True, exist_ok=True)
        binary = shutil.which(CERTBOT_BIN) or CERTBOT_BIN
        previous = load_state()
        must_force = force_renew or (
            cert_exists(domain) and bool(previous.get("staging")) != bool(staging)
        )
        args = [
            binary, "certonly", "--manual",
            "--preferred-challenges", "dns",
            "--manual-auth-hook", auth_hook,
            "--manual-cleanup-hook", cleanup_hook,
            "--cert-name", domain,
            "--config-dir", str(config_dir),
            "--work-dir", str(work_dir),
            "--logs-dir", str(logs_dir),
            "--domain", domain,
            "--email", email,
            "--agree-tos",
            "--non-interactive",
            "--no-eff-email",
            "--server", STAGING_ACME_SERVER if staging else PRODUCTION_ACME_SERVER,
        ]
        args.append("--force-renewal" if must_force else "--keep-until-expiring")
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=3600, check=False,
        )
        output = "\n".join(
            part.strip() for part in (result.stdout, result.stderr) if part and part.strip()
        )
        if _cancel_file().exists():
            raise RuntimeError("DNS validation cancelled")
        if result.returncode != 0:
            raise RuntimeError(output[-1500:] or f"certbot exited with {result.returncode}")
        if not cert_exists(domain):
            raise RuntimeError("certbot finished but the certificate files were not found")
        save_state({
            "domain": domain,
            "email": email,
            "staging": bool(staging),
            "enabled": True,
            "method": "dns",
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        })
        write_nginx_config(domain, True)
        reload_nginx()
        _write_pending(
            status="success",
            message=f"Certificate issued for {domain} using DNS-01.",
        )
        _record_audit(
            admin_id,
            "system.tls.renew" if force_renew else "system.tls.request",
            {"domain": domain, "email": email, "staging": bool(staging), "challenge": "dns-01"},
        )
    except Exception as exc:
        cancelled = _cancel_file().exists()
        message = "DNS validation cancelled." if cancelled else str(exc)[-1500:]
        _write_pending(status="cancelled" if cancelled else "error", message=message)
        _record_audit(
            admin_id,
            "system.tls.request.failed",
            {"domain": domain, "staging": bool(staging), "challenge": "dns-01", "error": message[-800:]},
        )
    finally:
        for path in (_challenge_file(), _continue_file(), _cancel_file()):
            path.unlink(missing_ok=True)
        _dns_thread = None


def start_dns_request(
    db, admin, domain: str, email: str, staging: bool = False, force_renew: bool = False,
) -> dict:
    global _dns_thread
    domain = validate_domain(domain)
    email = validate_email(email)
    if not shutil.which(CERTBOT_BIN):
        raise RuntimeError("certbot is not installed in this container image")
    if _dns_thread is not None and _dns_thread.is_alive():
        raise ValueError("A DNS verification request is already in progress")
    for path in (_challenge_file(), _continue_file(), _cancel_file()):
        path.unlink(missing_ok=True)
    _write_pending(
        status="starting", method="dns-01", domain=domain, email=email,
        staging=bool(staging), record_name=None, record_value=None,
        message="Starting Let's Encrypt DNS-01 validation…",
    )
    _dns_thread = threading.Thread(
        target=_run_dns_request,
        args=(admin.id, domain, email, bool(staging), force_renew),
        daemon=True,
    )
    _dns_thread.start()
    return tls_status()


def continue_dns_request(db, admin) -> dict:
    pending = _pending_status()
    if not pending or pending.get("status") != "waiting_dns":
        raise ValueError("No DNS TXT challenge is waiting for verification yet")
    _continue_file().touch()
    _write_pending(
        status="verifying",
        message="DNS TXT record submitted; waiting for Let's Encrypt validation…",
    )
    return tls_status()


def cancel_dns_request(db, admin) -> dict:
    pending = _pending_status()
    if not pending or pending.get("status") not in ("starting", "waiting_dns", "verifying"):
        raise ValueError("No DNS verification request is in progress")
    _cancel_file().touch()
    _write_pending(status="cancelled", message="DNS validation cancelled.")
    return tls_status()


def request_certificate(db, admin, domain: str, email: str, staging: bool = False) -> dict:
    domain = validate_domain(domain)
    email = validate_email(email)
    state = load_state()
    _prepare_challenge(state, domain)
    config_dir, work_dir, logs_dir = certbot_dirs()
    must_force = cert_exists(domain) and bool(state.get("staging")) != bool(staging)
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
        "--server", STAGING_ACME_SERVER if staging else PRODUCTION_ACME_SERVER,
        "--force-renewal" if must_force else "--keep-until-expiring",
    ]
    _run_certbot(args)
    if not cert_exists(domain):
        raise RuntimeError("certbot finished but the certificate files were not found")
    new_state = {
        "domain": domain,
        "email": email,
        "staging": bool(staging),
        "enabled": True,
        "method": "http",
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


def _run_lego(domain: str, email: str, staging: bool, force_renew: bool) -> str:
    binary = shutil.which(LEGO_BIN)
    if not binary:
        raise RuntimeError("lego is not installed in this container image")
    path = lego_dir()
    path.mkdir(parents=True, exist_ok=True)
    server = STAGING_ACME_SERVER if staging else PRODUCTION_ACME_SERVER
    base = [
        binary, "--accept-tos", "--email", email, "--domains", domain,
        "--path", str(path), "--tls", "--tls.port", ":443",
        "--server", server,
    ]
    lego_cert = path / "certificates" / f"{domain}.crt"
    if lego_cert.is_file():
        days = "365" if force_renew else str(max(1, settings.TLS_RENEW_BEFORE_DAYS))
        args = base + ["renew", "--days", days, "--no-random-sleep"]
    else:
        args = base + ["run"]
    result = subprocess.run(args, capture_output=True, text=True, timeout=300, check=False)
    output = "\n".join(
        part.strip() for part in (result.stdout, result.stderr) if part and part.strip()
    )
    if result.returncode != 0:
        raise RuntimeError(output[-1500:] or f"lego exited with {result.returncode}")
    return output


def _stop_nginx() -> None:
    result = subprocess.run(
        [SUPERVISORCTL_BIN, "stop", "nginx"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        detail = (result.stdout or result.stderr or "could not stop nginx").strip()
        raise RuntimeError(f"Could not stop nginx for TLS-ALPN validation: {detail[:500]}")


def _start_nginx() -> None:
    result = subprocess.run(
        [SUPERVISORCTL_BIN, "start", "nginx"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        detail = (result.stdout or result.stderr or "could not start nginx").strip()
        raise RuntimeError(f"Could not restart nginx after TLS validation: {detail[:500]}")


def _install_lego_certificate(domain: str) -> None:
    source_cert = lego_dir() / "certificates" / f"{domain}.crt"
    source_key = lego_dir() / "certificates" / f"{domain}.key"
    if not source_cert.is_file() or not source_key.is_file():
        raise RuntimeError("lego completed but certificate files were not found")
    fullchain, privkey = certificate_paths(domain)
    fullchain.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns()
    cert_tmp = fullchain.with_name(f".{fullchain.name}.{stamp}.tmp")
    key_tmp = privkey.with_name(f".{privkey.name}.{stamp}.tmp")
    shutil.copy2(source_cert, cert_tmp)
    shutil.copy2(source_key, key_tmp)
    os.chmod(key_tmp, 0o600)
    os.replace(cert_tmp, fullchain)
    os.replace(key_tmp, privkey)


def _run_lego_renewal(admin_id: int | None, force_renew: bool = False) -> dict:
    global _renewal_thread
    state = load_state()
    domain = state.get("domain") or ""
    if not state.get("enabled") or not domain:
        raise ValueError("No HTTPS certificate is configured yet")
    if not lego_available():
        raise RuntimeError("lego is not installed; automatic TLS renewal is unavailable")
    if not _renewal_lock.acquire(blocking=False):
        return {"status": "busy", "message": "Certificate renewal is already in progress"}
    nginx_stopped = False
    error: Exception | None = None
    output = ""
    audit_action = "system.tls.auto_renew" if admin_id is None else "system.tls.renew"
    try:
        _write_pending(
            status="renewing", method="tls-alpn-01", domain=domain,
            email=state.get("email") or "", staging=bool(state.get("staging")),
            record_name=None, record_value=None,
            message="Renewing certificate automatically using TLS-ALPN-01…",
        )
        _stop_nginx()
        nginx_stopped = True
        output = _run_lego(
            domain, state.get("email") or "", bool(state.get("staging")), force_renew,
        )
        _install_lego_certificate(domain)
        new_state = load_state()
        new_state.update({
            "domain": domain,
            "email": state.get("email") or new_state.get("email") or "",
            "staging": bool(state.get("staging")),
            "enabled": True,
            "method": "tls-alpn",
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        })
        save_state(new_state)
        write_nginx_config(domain, True)
    except Exception as exc:
        error = exc
    finally:
        if nginx_stopped:
            try:
                _start_nginx()
            except Exception as exc:
                if error is None:
                    error = exc
        _renewal_thread = None
    try:
        if error is not None:
            message = str(error)[-1500:]
            _write_pending(status="error", message=message)
            _write_auto_renew(status="error", message=message, domain=domain)
            _record_audit(admin_id, f"{audit_action}.failed", {
                "domain": domain, "error": message[-800:],
            })
            raise error
        info = certificate_info(domain) or {}
        days = info.get("days_remaining")
        message = f"Certificate renewed for {domain} via TLS-ALPN-01."
        _write_pending(status="success", message=message)
        _write_auto_renew(
            status="success", message=message, domain=domain,
            days_remaining=days,
        )
        _record_audit(admin_id, audit_action, {
            "domain": domain, "method": "tls-alpn-01",
            "days_remaining": days, "message": output[-500:],
        })
        return tls_status()
    finally:
        if _renewal_lock.locked():
            try:
                _renewal_lock.release()
            except RuntimeError:
                pass


def _lego_renewal_worker(admin_id: int | None, force_renew: bool) -> None:
    try:
        _run_lego_renewal(admin_id, force_renew=force_renew)
    except Exception:
        # _run_lego_renewal has already recorded the pending error and audit log.
        pass


def auto_renew_tls_if_due() -> dict:
    """Scheduler entry point: renew automatically when the certificate nears expiry."""
    state = load_state()
    domain = state.get("domain") or ""
    if not state.get("enabled") or not domain:
        return {"status": "skipped", "message": "No HTTPS certificate configured"}
    info = certificate_info(domain) or {}
    days = info.get("days_remaining")
    if days is not None and days > settings.TLS_RENEW_BEFORE_DAYS:
        _write_auto_renew(
            status="ok",
            message=f"Certificate valid; no renewal needed ({days} days remaining).",
            domain=domain,
            days_remaining=days,
        )
        return {"status": "not_due", "days_remaining": days}
    if not lego_available():
        message = "lego is not installed; automatic TLS renewal is unavailable"
        _write_auto_renew(status="error", message=message, domain=domain, days_remaining=days)
        _record_audit(None, "system.tls.auto_renew.failed", {"domain": domain, "error": message})
        return {"status": "error", "message": message, "days_remaining": days}
    if _renewal_thread is not None and _renewal_thread.is_alive():
        return {"status": "busy", "message": "Certificate renewal is already in progress"}
    return _run_lego_renewal(None, force_renew=False)


def renew_certificate(db, admin) -> dict:
    state = load_state()
    domain = state.get("domain") or ""
    if not state.get("enabled") or not domain:
        raise ValueError("No HTTPS certificate is configured yet")
    if lego_available():
        global _renewal_thread
        if _renewal_lock.locked() or (
            _renewal_thread is not None and _renewal_thread.is_alive()
        ):
            raise ValueError("A certificate renewal is already in progress")
        if _dns_thread is not None and _dns_thread.is_alive():
            raise ValueError("A DNS verification request is already in progress")
        _write_pending(
            status="renewing", method="tls-alpn-01", domain=domain,
            email=state.get("email") or "", staging=bool(state.get("staging")),
            record_name=None, record_value=None,
            message="Renewing certificate using TLS-ALPN-01…",
        )
        _renewal_thread = threading.Thread(
            target=_lego_renewal_worker,
            args=(admin.id, True),
            daemon=True,
        )
        _renewal_thread.start()
        return tls_status()
    if state.get("method") == "dns":
        return start_dns_request(
            db, admin, domain, state.get("email") or "",
            bool(state.get("staging")), force_renew=True,
        )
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
