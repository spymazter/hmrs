import copy
import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.auth import require_admin
from app.models import AppSetting, EmailReportSchedule, Role, User
from app.routers import email_reports as email_router
from app.services import email_reports as email_service
from conftest import sample_db


def _admin(db, username="mail-admin"):
    role = Role(name="Admin", permissions=[])
    db.add(role)
    db.flush()
    user = User(username=username, full_name="Mail Admin", password_hash="x", is_active=True)
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def test_smtp_password_is_encrypted_and_never_returned():
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        db.commit()
        settings = email_router.update_email_settings(
            email_router.SMTPSettingsIn(
                host="smtp.example.com", port=587, username="hr@example.com",
                password="super-secret-password", from_email="hr@example.com",
                from_name="Vittala HRMS", security="starttls", enabled=True,
            ),
            db, admin,
        )
        assert "password" not in settings
        assert settings["has_password"] is True
        row = db.query(AppSetting).filter(AppSetting.key == email_service.SMTP_CONFIG_KEY).one()
        assert "super-secret-password" not in row.value
        raw = json.loads(row.value)
        assert raw["password_encrypted"]
        assert email_service.decrypt_secret(raw["password_encrypted"]) == "super-secret-password"

        # Blank password keeps the existing stored password
        email_router.update_email_settings(
            email_router.SMTPSettingsIn(
                host="smtp.example.com", port=587, username="hr@example.com",
                password="", from_email="hr@example.com", enabled=True,
            ),
            db, admin,
        )
        current = email_service.get_smtp_config(db, include_password=True)
        assert current["password"] == "super-secret-password"

        cleared = email_router.update_email_settings(
            email_router.SMTPSettingsIn(
                host="smtp.example.com", port=587, username="hr@example.com",
                clear_password=True, from_email="hr@example.com", enabled=True,
            ),
            db, admin,
        )
        assert cleared["has_password"] is False
    finally:
        db.close()


def test_send_email_uses_starttls_login_and_attachment(monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=20):
            sent["host"], sent["port"] = host, port
            self.started = False
            self.logged = None
            self.message = None
            self.quit_called = False

        def ehlo(self):
            pass

        def starttls(self):
            self.started = True

        def login(self, username, password):
            self.logged = (username, password)

        def send_message(self, message):
            self.message = message

        def quit(self):
            self.quit_called = True

        def close(self):
            pass

    instances = []
    def factory(*args, **kwargs):
        instance = FakeSMTP(*args, **kwargs)
        instances.append(instance)
        return instance

    monkeypatch.setattr(email_service.smtplib, "SMTP", factory)
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        db.commit()
        email_service.save_smtp_config(db, {
            "host": "smtp.example.com", "port": 587, "username": "hr@example.com",
            "password": "secret-pass", "from_email": "hr@example.com",
            "from_name": "Vittala HRMS", "security": "starttls", "enabled": True,
        })
        result = email_service.send_email_message(
            db, "recipient@example.com", "Test report", "Body text",
            attachments=[("report.xlsx", b"xlsx-bytes", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")],
        )
        assert result["recipients"] == ["recipient@example.com"]
        smtp = instances[0]
        assert smtp.started is True
        assert smtp.logged == ("hr@example.com", "secret-pass")
        assert smtp.message["Subject"] == "Test report"
        assert smtp.message["To"] == "recipient@example.com"
        attachments = [part for part in smtp.message.iter_attachments()]
        assert len(attachments) == 1
        assert attachments[0].get_filename() == "report.xlsx"
    finally:
        db.close()


def test_report_schedule_crud_run_now_and_due_logic(monkeypatch):
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db, username="schedule-admin")
        db.commit()

        created = email_router.create_report_schedule(
            email_router.ReportScheduleIn(
                name="Daily attendance",
                report_key="daily_basic",
                format="xlsx",
                date_range="previous_day",
                recipients="hr@example.com, admin@example.com",
                frequency="daily",
                run_time="08:30",
                enabled=True,
            ),
            db, admin,
        )
        assert created["recipient_list"] == ["hr@example.com", "admin@example.com"]
        assert created["schedule_text"].startswith("Daily")

        captured = {}
        def fake_send(db, recipients, subject, body_text, **kwargs):
            captured.update(recipients=recipients, subject=subject, body=body_text, **kwargs)
            return {"recipients": recipients, "subject": subject}

        monkeypatch.setattr(email_service, "send_email_message", fake_send)
        with pytest.raises(HTTPException) as exc:
            email_router.create_report_schedule(
                email_router.ReportScheduleIn(
                    name="Bad", report_key="daily_basic", format="xlsx",
                    date_range="previous_day", recipients="not-an-email",
                    frequency="daily", run_time="08:00", enabled=True,
                ),
                db, admin,
            )
        assert exc.value.status_code == 400

        # Configure a complete enabled SMTP config; fake send bypasses network.
        email_service.save_smtp_config(db, {
            "host": "smtp.example.com", "port": 587, "username": "hr@example.com",
            "password": "secret", "from_email": "hr@example.com", "enabled": True,
        })
        result = email_router.run_report_schedule_now(created["id"], db, admin)
        assert "Report sent" in result["message"]
        assert captured["recipients"] == "hr@example.com, admin@example.com"
        assert captured["attachments"][0][0].endswith(".xlsx")
        assert captured["attachments"][0][1].startswith(b"PK")
        refreshed = db.get(EmailReportSchedule, created["id"])
        assert refreshed.last_status == "success"
        assert refreshed.last_run_at is not None

        # Disabled / wrong-time / already-ran schedules are not due again.
        now = datetime(2027, 1, 4, 8, 30)  # Monday
        refreshed.enabled = True
        assert email_service.schedule_due(refreshed, datetime(2027, 1, 4, 8, 29)) is False
        refreshed.last_run_at = None
        assert email_service.schedule_due(refreshed, now) is True

        updated = email_router.update_report_schedule(
            created["id"],
            email_router.ReportScheduleIn(
                name="Weekly attendance", report_key="daily_basic", format="pdf",
                date_range="last_7_days", recipients="hr@example.com",
                frequency="weekly", run_time="09:00", weekday=0, enabled=True,
            ),
            db, admin,
        )
        assert updated["frequency"] == "weekly"
        assert updated["weekday"] == 0

        schedules = email_router.list_report_schedules(db, admin)
        assert len(schedules) == 1
        email_router.delete_report_schedule(created["id"], db, admin)
        assert db.query(EmailReportSchedule).count() == 0

        regular = User(username="regular-mail", full_name="Regular", password_hash="x", is_active=True)
        db.add(regular)
        db.commit()
        with pytest.raises(HTTPException) as exc:
            require_admin(regular)
        assert exc.value.status_code == 403
    finally:
        db.close()


def test_date_ranges_and_ready_reckoner_attachment():
    today = date(2027, 1, 15)
    assert email_service.resolve_date_range("previous_month", today) == (date(2026, 12, 1), date(2026, 12, 31))
    assert email_service.resolve_date_range("previous_week", today) == (date(2027, 1, 4), date(2027, 1, 10))
    assert email_service.resolve_date_range("yesterday", today) == (date(2027, 1, 14), date(2027, 1, 14))

    _, Session = sample_db()
    db = Session()
    try:
        report = email_service.build_report_attachment(db, "ready_reckoner", "xlsx", "today")
        assert report["filename"] == "VIIO_HR_Ready_Reckoner_Leave_Summary_2027.xlsx"
        assert report["content"].startswith(b"PK")
    finally:
        db.close()
