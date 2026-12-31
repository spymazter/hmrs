"""Session cookies, 15-minute expiry and secure cookie attributes."""

from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException, Response

from app import auth as auth_module
from app.auth import hash_password, create_access_token, get_current_user
from app.models import User
from app.routers import auth as auth_router
from app.schemas import LoginRequest, RefreshRequest
from conftest import sample_db


def _user(db):
    user = User(
        username="cookieuser", full_name="Cookie User",
        password_hash=hash_password("secret"),
    )
    db.add(user)
    db.commit()
    return user


def test_login_sets_strict_https_cookie_with_15_minute_expiry(monkeypatch):
    monkeypatch.setattr(auth_module.settings, "COOKIE_SECURE", True)
    monkeypatch.setattr(auth_module.settings, "SESSION_TIMEOUT_MINUTES", 15)
    _, Session = sample_db()
    db = Session()
    try:
        user = _user(db)
        response = Response()
        data = auth_router.login(
            LoginRequest(username="cookieuser", password="secret"), response, db,
        )
        assert data["user"]["username"] == "cookieuser"
        payload = jwt.decode(data["access_token"], auth_module.settings.SECRET_KEY, algorithms=["HS256"])
        assert 890 <= payload["exp"] - payload["iat"] <= 910

        cookie = response.headers.get("set-cookie", "")
        lower = cookie.lower()
        assert "hrms_session=" in cookie
        assert "httponly" in lower
        assert "secure" in lower
        assert "samesite=strict" in lower
        assert "max-age=900" in lower
        assert "path=/" in lower

        refreshed = Response()
        refreshed_data = auth_router.refresh(refreshed, user)
        assert refreshed_data["user"]["username"] == "cookieuser"
        assert "hrms_session=" in refreshed.headers.get("set-cookie", "")

        cleared = Response()
        auth_router.logout(cleared)
        clear_cookie = cleared.headers.get("set-cookie", "").lower()
        assert "hrms_session=" in clear_cookie
        assert "max-age=0" in clear_cookie
    finally:
        db.close()


def test_session_token_comes_from_bearer_or_cookie_and_expires(monkeypatch):
    monkeypatch.setattr(auth_module.settings, "SESSION_TIMEOUT_MINUTES", 15)
    request = SimpleNamespace(cookies={auth_module.settings.SESSION_COOKIE_NAME: "cookie-token"})
    assert auth_module._extract_token(request, None) == "cookie-token"
    assert auth_module._extract_token(request, "bearer-token") == "bearer-token"
    assert auth_module._extract_token(SimpleNamespace(cookies={}), None) is None

    monkeypatch.setattr(auth_module.settings, "SESSION_TIMEOUT_MINUTES", -1)
    _, Session = sample_db()
    db = Session()
    try:
        user = _user(db)
        expired = create_access_token(user.id)
        with pytest.raises(HTTPException) as exc:
            get_current_user(expired, db)
        assert exc.value.status_code == 401
    finally:
        db.close()


def test_https_nginx_config_sets_hsts_header(monkeypatch, tmp_path):
    from app.services import tls

    monkeypatch.setattr(tls.settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'hrms.db'}")
    config = tls.render_nginx_config("app.example.com", True)
    assert "Strict-Transport-Security" in config
    assert "max-age=31536000" in config
    assert "X-Content-Type-Options" in config


def test_remember_me_sets_30_day_cookie_and_renews_with_remember(monkeypatch):
    monkeypatch.setattr(auth_module.settings, "COOKIE_SECURE", True)
    monkeypatch.setattr(auth_module.settings, "REMEMBER_ME_DAYS", 30)
    _, Session = sample_db()
    db = Session()
    try:
        user = _user(db)
        response = Response()
        data = auth_router.login(
            LoginRequest(username="cookieuser", password="secret", remember=True),
            response, db,
        )
        payload = jwt.decode(data["access_token"], auth_module.settings.SECRET_KEY, algorithms=["HS256"])
        assert payload["remember"] is True
        assert 30 * 24 * 3600 - 30 <= payload["exp"] - payload["iat"] <= 30 * 24 * 3600 + 30
        cookie = response.headers.get("set-cookie", "").lower()
        assert "max-age=2592000" in cookie
        assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie

        refreshed = Response()
        refreshed_data = auth_router.refresh(
            refreshed, user, RefreshRequest(remember=True),
        )
        assert refreshed_data["remember"] is True
        refresh_cookie = refreshed.headers.get("set-cookie", "").lower()
        assert "max-age=2592000" in refresh_cookie

        normal = Response()
        normal_data = auth_router.refresh(normal, user)
        assert normal_data["remember"] is False
        assert "max-age=900" in normal.headers.get("set-cookie", "").lower()
    finally:
        db.close()
