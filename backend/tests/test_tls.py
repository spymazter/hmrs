"""Let's Encrypt TLS request/renewal and nginx config generation."""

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

    https_config = tls.render_nginx_config("hrms.example.com", True)
    assert "listen 80;" in https_config
    assert "listen 443 ssl;" in https_config
    assert "return 301 https://$host$request_uri;" in https_config
    assert "ssl_certificate " in https_config
    assert "ssl_certificate_key " in https_config
    assert "/letsencrypt/live/hrms.example.com/fullchain.pem" in https_config
    assert "/.well-known/acme-challenge/" in https_config
    assert "proxy_set_header X-Forwarded-Proto https;" in https_config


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
        assert "--staging" in certbot_calls[0]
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
