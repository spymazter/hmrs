"""Let's Encrypt TLS request/renewal and nginx config generation."""

import time
from types import SimpleNamespace

import pytest

from app.auth import hash_password
from app.models import AuditLog, Role, User
from app.services import tls
from conftest import sample_db


def _admin(db):
    role = Role(name="Admin", permissions=["access.manage"], is_system=True)
    db.add(role)
    db.flush()
    user = User(
        username="tls-admin", full_name="TLS Admin",
        password_hash=hash_password("pass"),
    )
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def _fake_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    monkeypatch.setattr(tls, "NGINX_CONFIG_PATH", tmp_path / "nginx-default.conf")
    monkeypatch.setattr(tls.shutil, "which", lambda name: "/usr/bin/certbot" if name == "certbot" else None)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if "certonly" in cmd:
            domain = cmd[cmd.index("--domain") + 1]
            fullchain, privkey = tls.certificate_paths(domain)
            fullchain.parent.mkdir(parents=True, exist_ok=True)
            fullchain.write_text("-----BEGIN CERTIFICATE-----\ninvalid\n-----END CERTIFICATE-----\n")
            privkey.write_text("dummy-key")
        elif "renew" in cmd:
            domain = tls.load_state()["domain"]
            fullchain, privkey = tls.certificate_paths(domain)
            fullchain.parent.mkdir(parents=True, exist_ok=True)
            fullchain.write_text("-----BEGIN CERTIFICATE-----\nrenewed\n-----END CERTIFICATE-----\n")
            privkey.write_text("dummy-key")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(tls.subprocess, "run", fake_run)
    return calls


def test_validate_domain_and_email():
    assert tls.validate_domain(" HRMS.Example.com. ") == "hrms.example.com"
    assert tls.validate_email("admin@example.com") == "admin@example.com"
    for bad in ("192.168.20.7", "localhost", "http://example.com", "bad domain.com", ""):
        with pytest.raises(ValueError):
            tls.validate_domain(bad)
    with pytest.raises(ValueError):
        tls.validate_email("not-an-email")


def test_render_nginx_config_http_and_https(monkeypatch, tmp_path):
    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    http_config = tls.render_nginx_config("hrms.example.com", False)
    assert "listen 80;" in http_config
    assert "listen 443 ssl;" not in http_config
    assert "return 301 https://$host$request_uri;" not in http_config
    assert "/.well-known/acme-challenge/" in http_config
    assert "proxy_pass http://127.0.0.1:8000;" in http_config
    assert "location = /hrms-android.apk" in http_config
    assert "application/vnd.android.package-archive" in http_config
    assert "alias /app/downloads/hrms-android.apk;" in http_config

    https_config = tls.render_nginx_config("hrms.example.com", True)
    assert "listen 80;" in https_config
    assert "listen 443 ssl;" in https_config
    assert "return 301 https://$host$request_uri;" in https_config
    assert "ssl_certificate " in https_config
    assert "ssl_certificate_key " in https_config
    assert "/letsencrypt/live/hrms.example.com/fullchain.pem" in https_config
    assert "/.well-known/acme-challenge/" in https_config
    assert "proxy_set_header X-Forwarded-Proto https;" in https_config
    assert "location = /hrms-android.apk" in https_config
    assert "location = /downloads/hrms-android.apk" in https_config


def test_request_and_renew_certificate(monkeypatch, tmp_path):
    calls = _fake_runtime(monkeypatch, tmp_path)
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        status = tls.request_certificate(
            db, admin, "HRMS.Example.com", "admin@example.com", staging=True,
        )
        assert status["enabled"] is True
        assert status["domain"] == "hrms.example.com"
        assert status["staging"] is True
        assert status["certbot_available"] is True
        assert status["certificate"]["present"] is True
        assert status["https_url"] == "https://hrms.example.com"

        certbot_calls = [cmd for cmd in calls if "certonly" in cmd]
        assert len(certbot_calls) == 1
        assert tls.STAGING_ACME_SERVER in certbot_calls[0]
        assert "hrms.example.com" in certbot_calls[0]
        config = (tmp_path / "nginx-default.conf").read_text()
        assert "listen 443 ssl;" in config
        assert "return 301 https://$host$request_uri;" in config
        assert tls.load_state()["domain"] == "hrms.example.com"
        assert db.query(AuditLog).filter(AuditLog.action == "system.tls.request").count() == 1

        renewed = tls.renew_certificate(db, admin)
        assert renewed["enabled"] is True
        assert renewed["domain"] == "hrms.example.com"
        assert any("renew" in cmd for cmd in calls)
        assert db.query(AuditLog).filter(AuditLog.action == "system.tls.renew").count() == 1
    finally:
        db.close()


def test_manual_dns_request_flow_writes_txt_and_continues(monkeypatch, tmp_path):
    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    monkeypatch.setattr(tls, "NGINX_CONFIG_PATH", tmp_path / "nginx-default.conf")
    monkeypatch.setattr(tls.shutil, "which", lambda name: "/usr/bin/certbot" if name == "certbot" else None)
    audits = []
    monkeypatch.setattr(tls, "_record_audit", lambda admin_id, action, details: audits.append((action, details)))
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if "certonly" in cmd:
            domain = cmd[cmd.index("--domain") + 1]
            tls._challenge_file().write_text(f"{domain}\nDNS-VALIDATION-TOKEN\n")
            deadline = time.time() + 5
            while not tls._continue_file().exists() and time.time() < deadline:
                time.sleep(0.05)
            if not tls._continue_file().exists():
                return SimpleNamespace(returncode=1, stdout="", stderr="continue timeout")
            fullchain, privkey = tls.certificate_paths(domain)
            fullchain.parent.mkdir(parents=True, exist_ok=True)
            fullchain.write_text("dummy-cert")
            privkey.write_text("dummy-key")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(tls.subprocess, "run", fake_run)
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        tls.start_dns_request(db, admin, "app.hrms.viio.org", "admin@example.com")
        status = {}
        for _ in range(100):
            status = tls.tls_status()
            pending = status.get("pending") or {}
            if pending.get("status") == "waiting_dns" and pending.get("record_value"):
                break
            time.sleep(0.05)
        pending = status["pending"]
        assert pending["status"] == "waiting_dns"
        assert pending["record_name"] == "_acme-challenge.app.hrms.viio.org"
        assert pending["record_value"] == "DNS-VALIDATION-TOKEN"

        tls.continue_dns_request(db, admin)
        for _ in range(100):
            status = tls.tls_status()
            if status["pending"]["status"] == "success":
                break
            time.sleep(0.05)
        assert status["pending"]["status"] == "success"
        assert status["enabled"] is True
        assert status["domain"] == "app.hrms.viio.org"
        assert status["method"] == "dns"
        assert "listen 443 ssl;" in (tmp_path / "nginx-default.conf").read_text()
        certbot_call = next(cmd for cmd in calls if "certonly" in cmd)
        assert "--manual" in certbot_call
        assert "dns" in certbot_call
        assert tls.PRODUCTION_ACME_SERVER in certbot_call
        assert any(action == "system.tls.request" for action, _ in audits)
    finally:
        db.close()
        tls._dns_thread = None


def test_manual_dns_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    monkeypatch.setattr(tls, "NGINX_CONFIG_PATH", tmp_path / "nginx-default.conf")
    monkeypatch.setattr(tls.shutil, "which", lambda name: "/usr/bin/certbot" if name == "certbot" else None)
    monkeypatch.setattr(tls, "_record_audit", lambda admin_id, action, details: None)

    def fake_run(cmd, **kwargs):
        if "certonly" in cmd:
            domain = cmd[cmd.index("--domain") + 1]
            tls._challenge_file().write_text(f"{domain}\nTOKEN\n")
            deadline = time.time() + 5
            while not tls._cancel_file().exists() and time.time() < deadline:
                time.sleep(0.05)
            return SimpleNamespace(returncode=1, stdout="", stderr="cancelled")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(tls.subprocess, "run", fake_run)
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        tls.start_dns_request(db, admin, "cancel.example.com", "admin@example.com")
        for _ in range(100):
            pending = tls.tls_status().get("pending") or {}
            if pending.get("status") == "waiting_dns":
                break
            time.sleep(0.05)
        cancelled = tls.cancel_dns_request(db, admin)
        assert cancelled["pending"]["status"] == "cancelled"
    finally:
        db.close()
        tls._dns_thread = None


def test_renew_requires_existing_certificate(monkeypatch, tmp_path):
    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        with pytest.raises(ValueError, match="No HTTPS certificate"):
            tls.renew_certificate(db, admin)
    finally:
        db.close()


def test_auto_renewal_skips_when_certificate_is_not_near_expiry(monkeypatch, tmp_path):
    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    monkeypatch.setattr(tls.settings, "TLS_RENEW_BEFORE_DAYS", 30)
    tls.save_state({
        "domain": "hrms.example.com", "email": "admin@example.com",
        "staging": False, "enabled": True, "method": "dns",
    })
    monkeypatch.setattr(tls, "certificate_info", lambda domain: {"present": True, "days_remaining": 45})
    called = []
    monkeypatch.setattr(tls, "_run_lego_renewal", lambda *a, **k: called.append((a, k)))
    result = tls.auto_renew_tls_if_due()
    assert result["status"] == "not_due"
    assert result["days_remaining"] == 45
    assert called == []
    assert tls.load_auto_renew()["status"] == "ok"


def test_auto_renewal_uses_lego_tls_alpn_and_installs_certificate(monkeypatch, tmp_path):
    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    monkeypatch.setattr(tls.settings, "TLS_RENEW_BEFORE_DAYS", 30)
    monkeypatch.setattr(tls, "NGINX_CONFIG_PATH", tmp_path / "nginx-default.conf")
    tls.save_state({
        "domain": "hrms.example.com", "email": "admin@example.com",
        "staging": False, "enabled": True, "method": "dns",
    })
    monkeypatch.setattr(tls, "certificate_info", lambda domain: {"present": True, "days_remaining": 5})
    monkeypatch.setattr(tls, "lego_available", lambda: True)
    monkeypatch.setattr(tls.shutil, "which", lambda name: "/usr/bin/lego" if name == "lego" else None)
    events = []
    monkeypatch.setattr(tls, "_stop_nginx", lambda: events.append("stop"))
    monkeypatch.setattr(tls, "_start_nginx", lambda: events.append("start"))
    monkeypatch.setattr(tls, "_record_audit", lambda admin_id, action, details: events.append(action))
    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(list(cmd))
        if cmd[0] == "/usr/bin/lego":
            cert_dir = tls.lego_dir() / "certificates"
            cert_dir.mkdir(parents=True, exist_ok=True)
            (cert_dir / "hrms.example.com.crt").write_text("NEW-CERTIFICATE")
            (cert_dir / "hrms.example.com.key").write_text("NEW-PRIVATE-KEY")
        return SimpleNamespace(returncode=0, stdout="lego ok", stderr="")

    monkeypatch.setattr(tls.subprocess, "run", fake_run)
    status = tls.auto_renew_tls_if_due()
    assert status["pending"]["status"] == "success"
    assert events[:2] == ["stop", "start"]
    assert "system.tls.auto_renew" in events
    assert any("--tls" in cmd and "run" in cmd for cmd in commands)
    fullchain, privkey = tls.certificate_paths("hrms.example.com")
    assert fullchain.read_text() == "NEW-CERTIFICATE"
    assert privkey.read_text() == "NEW-PRIVATE-KEY"
    assert tls.load_state()["method"] == "tls-alpn"
    assert tls.load_auto_renew()["status"] == "success"
