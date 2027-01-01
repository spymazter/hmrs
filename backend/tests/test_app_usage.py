from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

from app.auth import hash_password, require_admin
from app.models import Role, User, UserDailyActivity, UserLoginEvent
from app.routers import auth as auth_router, system as system_router
from app.schemas import LoginRequest
from app.services.app_usage import detect_platform, record_login
from conftest import sample_db


class FakeRequest:
    def __init__(self, user_agent, ip="10.0.0.10"):
        self.headers = {"user-agent": user_agent, "x-forwarded-for": ip}
        self.client = SimpleNamespace(host=ip)


WEB_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36"
ANDROID_UA = "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36 HRMSAndroid/1.0"


def _role(db, name):
    role = db.query(Role).filter(Role.name == name).first()
    if role:
        return role
    role = Role(name=name, permissions=[])
    db.add(role)
    db.flush()
    return role


def _user(db, username, password=None, role_name=None):
    user = User(
        username=username,
        full_name=username.title(),
        password_hash=hash_password(password or "secret123"),
        is_active=True,
    )
    if role_name:
        user.roles = [_role(db, role_name)]
    db.add(user)
    db.flush()
    return user


def test_platform_detection_web_vs_android():
    assert detect_platform(FakeRequest(ANDROID_UA)) == "android"
    assert detect_platform(FakeRequest(WEB_UA)) == "web"
    assert detect_platform(None) == "web"


def test_login_tracks_platform_and_activity():
    _, Session = sample_db()
    db = Session()
    try:
        user = _user(db, "android-login-user", role_name="Employee")
        db.commit()
        response = Response()
        auth_router.login(
            LoginRequest(username=user.username, password="secret123"),
            response,
            db,
            FakeRequest(ANDROID_UA),
        )
        events = db.query(UserLoginEvent).filter_by(user_id=user.id).all()
        assert len(events) == 1
        assert events[0].platform == "android"
        assert "HRMSAndroid" in (events[0].user_agent or "")
        activity = db.query(UserDailyActivity).filter_by(user_id=user.id).one()
        assert activity.platform == "android"
        assert activity.login_count == 1
        assert activity.last_seen_at is not None
    finally:
        db.close()


def test_admin_app_usage_dashboard_data_and_restriction():
    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "usage-admin", role_name="Admin")
        web_user = _user(db, "web-user", role_name="Employee")
        android_user = _user(db, "android-user", role_name="Employee")
        db.commit()

        now = datetime.now()
        record_login(db, web_user, FakeRequest(WEB_UA), now=now)
        record_login(db, web_user, FakeRequest(WEB_UA), now=now - timedelta(days=2))
        record_login(db, android_user, FakeRequest(ANDROID_UA), now=now)
        db.commit()

        data = system_router.app_usage_summary(days=30, db=db, _=admin)
        assert data["platforms"]["web"]["logins_today"] == 1
        assert data["platforms"]["web"]["logins_30d"] == 2
        assert data["platforms"]["android"]["logins_today"] == 1
        assert data["platforms"]["android"]["logins_30d"] == 1
        assert data["totals"]["android_users_30d"] == 1
        assert data["totals"]["web_users_30d"] == 1
        assert data["totals"]["users_logged_in_today"] == 2
        assert data["totals"]["active_now"] == 2
        assert data["trend"][-1]["android_users"] == 1
        assert data["trend"][-1]["web_users"] == 1
        row = next(item for item in data["users"] if item["username"] == "android-user")
        assert row["last_login_platform"] == "android"
        assert row["android_logins_30d"] == 1

        with pytest.raises(HTTPException) as exc:
            require_admin(web_user)
        assert exc.value.status_code == 403
    finally:
        db.close()
