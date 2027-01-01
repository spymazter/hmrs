"""Secure SMTP configuration and scheduled email report delivery."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import smtplib
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from calendar import monthrange

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings
from app.models import AppSetting, AuditLog, EmailReportSchedule

SMTP_CONFIG_KEY = "smtp.config"
EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DATE_RANGE_LABELS = {
    "today": "Today",
    "previous_day": "Yesterday",
    "last_7_days": "Last 7 days",
    "last_30_days": "Last 30 days",
    "this_week": "This week (Mon–today)",
    "previous_week": "Previous week (Mon–Sun)",
    "this_month": "This month (1st–today)",
    "previous_month": "Previous month",
}
FREQUENCY_LABELS = {"daily": "Daily", "weekly": "Weekly", "monthly": "Monthly"}
WEEKDAY_LABELS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class EmailDeliveryError(RuntimeError):
    pass


def _fernet() -> Fernet:
    key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac(
            "sha256",
            str(settings.SECRET_KEY).encode("utf-8"),
            b"hrms-smtp-config-v1",
            200_000,
        )
    )
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(str(value).encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:
    try:
        return _fernet().decrypt(str(value).encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise ValueError(
            "Stored SMTP password could not be decrypted with the current app secret; "
            "please re-enter the SMTP password."
        ) from exc


def validate_email(value: str, label: str = "email") -> str:
    text = str(value or "").strip()
    if not EMAIL_RE.match(text):
        raise ValueError(f"Invalid {label}: {value!r}")
    return text


def parse_recipients(value: str | list[str]) -> list[str]:
    if isinstance(value, list):
        raw = value
    else:
        raw = re.split(r"[,;\n]+", str(value or ""))
    emails = []
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        emails.append(validate_email(text, "recipient email"))
    emails = list(dict.fromkeys(emails))
    if not emails:
        raise ValueError("Enter at least one recipient email address")
    return emails


def _default_config() -> dict:
    return {
        "host": "",
        "port": 587,
        "username": "",
        "from_email": "",
        "from_name": settings.APP_NAME,
        "security": "starttls",
        "enabled": False,
    }


def _read_config_raw(db) -> dict:
    row = db.query(AppSetting).filter(AppSetting.key == SMTP_CONFIG_KEY).first()
    if not row or not row.value:
        return {}
    try:
        data = json.loads(row.value)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def get_smtp_config(db, include_password: bool = False) -> dict:
    raw = _read_config_raw(db)
    config = _default_config()
    for key in config:
        if key in raw and raw[key] is not None:
            config[key] = raw[key]
    config["port"] = int(config.get("port") or 587)
    config["enabled"] = bool(config.get("enabled"))
    encrypted = raw.get("password_encrypted")
    config["has_password"] = bool(encrypted)
    config["configured"] = bool(
        config["host"] and config["from_email"] and (encrypted or config.get("security") == "none")
    )
    if include_password and encrypted:
        config["password"] = decrypt_secret(encrypted)
    return config


def save_smtp_config(db, payload: dict) -> dict:
    current_raw = _read_config_raw(db)
    host = str(payload.get("host") or "").strip()
    if not host:
        raise ValueError("SMTP server host is required")
    port = int(payload.get("port") or 587)
    if not (1 <= port <= 65535):
        raise ValueError("SMTP port must be between 1 and 65535")
    security = str(payload.get("security") or "starttls").strip().lower()
    if security not in {"starttls", "ssl", "none"}:
        raise ValueError("SMTP security must be starttls, ssl or none")
    from_email = validate_email(payload.get("from_email"), "from email")
    from_name = str(payload.get("from_name") or settings.APP_NAME).strip()[:120]
    username = str(payload.get("username") or "").strip()[:200]
    password = payload.get("password")
    clear_password = bool(payload.get("clear_password"))
    encrypted = current_raw.get("password_encrypted")
    if clear_password:
        encrypted = None
    if password:
        encrypted = encrypt_secret(str(password))
    raw = {
        "host": host[:255],
        "port": port,
        "username": username,
        "from_email": from_email,
        "from_name": from_name,
        "security": security,
        "enabled": bool(payload.get("enabled")),
    }
    if encrypted:
        raw["password_encrypted"] = encrypted
    row = db.query(AppSetting).filter(AppSetting.key == SMTP_CONFIG_KEY).first()
    encoded = json.dumps(raw)
    if row:
        row.value = encoded
        row.updated_at = datetime.now()
    else:
        db.add(AppSetting(key=SMTP_CONFIG_KEY, value=encoded, updated_at=datetime.now()))
    db.commit()
    return get_smtp_config(db)


def _smtp_connection(config: dict):
    host = config["host"]
    port = int(config["port"])
    security = config.get("security") or "starttls"
    if security == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        smtp = smtplib.SMTP(host, port, timeout=20)
    try:
        smtp.ehlo()
        if security == "starttls":
            smtp.starttls()
            smtp.ehlo()
        username = config.get("username")
        password = config.get("password")
        if username:
            smtp.login(username, password or "")
    except Exception:
        try:
            smtp.close()
        except Exception:
            pass
        raise
    return smtp


def send_email_message(
    db,
    recipients: str | list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
    require_enabled: bool = True,
) -> dict:
    config = get_smtp_config(db, include_password=True)
    if require_enabled and not config.get("enabled"):
        raise EmailDeliveryError("SMTP email is disabled. Enable it in Email report settings first.")
    if not config.get("host") or not config.get("from_email"):
        raise EmailDeliveryError("SMTP host and from email must be configured first")
    if config.get("username") and not config.get("has_password") and config.get("security") != "none":
        # Passwordless SMTP relays are allowed when no username is set; with a
        # username an empty password is likely a configuration mistake.
        raise EmailDeliveryError("SMTP password is missing. Enter it in Email report settings.")
    to_list = parse_recipients(recipients)
    message = EmailMessage()
    message["From"] = formataddr((config.get("from_name") or settings.APP_NAME, config["from_email"]))
    message["To"] = ", ".join(to_list)
    message["Subject"] = str(subject or "HRMS report")
    message.set_content(body_text or "")
    if body_html:
        message.add_alternative(body_html, subtype="html")
    for filename, content, content_type in attachments or []:
        maintype, subtype = (content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream").split("/", 1)
        message.add_attachment(content, maintype=maintype, subtype=subtype, filename=filename)
    try:
        smtp = _smtp_connection(config)
        try:
            smtp.send_message(message)
        finally:
            try:
                smtp.quit()
            except Exception:
                try:
                    smtp.close()
                except Exception:
                    pass
    except EmailDeliveryError:
        raise
    except Exception as exc:
        raise EmailDeliveryError(f"SMTP delivery failed: {exc}") from exc
    return {"recipients": to_list, "subject": message["Subject"]}


def resolve_date_range(code: str, today: date | None = None) -> tuple[date, date]:
    today = today or date.today()
    code = str(code or "previous_day").strip()
    if code == "yesterday":
        code = "previous_day"
    if code not in DATE_RANGE_LABELS:
        raise ValueError(f"Invalid date range: {code}")
    if code == "today":
        return today, today
    if code in {"yesterday", "previous_day"}:
        day = today - timedelta(days=1)
        return day, day
    if code == "last_7_days":
        return today - timedelta(days=6), today
    if code == "last_30_days":
        return today - timedelta(days=29), today
    if code == "this_week":
        start = today - timedelta(days=today.weekday())
        return start, today
    if code == "previous_week":
        this_monday = today - timedelta(days=today.weekday())
        start = this_monday - timedelta(days=7)
        return start, this_monday - timedelta(days=1)
    if code == "this_month":
        return today.replace(day=1), today
    if code == "previous_month":
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1), last_prev
    raise ValueError(f"Invalid date range: {code}")


def _filter_value(value):
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return value


def build_report_attachment(db, report_key: str, output_format: str, date_range: str, filters: dict | None = None) -> dict:
    """Build a report attachment payload for email delivery."""
    output_format = str(output_format or "xlsx").strip().lower()
    if output_format not in {"xlsx", "pdf", "csv"}:
        raise ValueError("Report format must be xlsx, pdf or csv")
    if report_key == "ready_reckoner":
        if output_format != "xlsx":
            raise ValueError("HR Ready Reckoner is available only as XLSX")
        from app.services.leave_reports import build_ready_reckoner, build_ready_reckoner_xlsx
        start, end = resolve_date_range(date_range)
        year = end.year
        data = build_ready_reckoner(db, year)
        content = build_ready_reckoner_xlsx(data)
        return {
            "filename": f"VIIO_HR_Ready_Reckoner_Leave_Summary_{year}.xlsx",
            "content": content,
            "content_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "title": "HR Ready Reckoner — Leave Summary",
            "period_label": f"Year {year}",
            "rows": len(data.get("summary", [])),
            "start": start,
            "end": end,
        }
    from app.services.advanced_reports import REPORT_MAP, build_report
    from app.services.attendance_engine import EngineFilters
    from app.services.report_formatters import to_csv_bytes, to_pdf_bytes, to_xlsx_bytes

    if report_key not in REPORT_MAP:
        raise ValueError(f"Unknown report '{report_key}'")
    start, end = resolve_date_range(date_range)
    raw_filters = filters or {}
    department_id = raw_filters.get("department_id")
    location_id = raw_filters.get("location_id")
    designation_id = raw_filters.get("designation_id")
    shift_id = raw_filters.get("shift_id")
    def as_int(value):
        if value in (None, ""):
            return None
        return int(value)
    engine_filters = EngineFilters(
        department_id=as_int(department_id),
        location_id=as_int(location_id),
        designation_id=as_int(designation_id),
        shift_id=as_int(shift_id),
        department_ids=[as_int(department_id)] if as_int(department_id) else [],
        location_ids=[as_int(location_id)] if as_int(location_id) else [],
        designation_ids=[as_int(designation_id)] if as_int(designation_id) else [],
        shift_ids=[as_int(shift_id)] if as_int(shift_id) else [],
        employee_code=_filter_value(raw_filters.get("employee_code")),
        employee_name=_filter_value(raw_filters.get("employee_name")),
    )
    payload = build_report(db, report_key, start, end, engine_filters)
    formatter = {"xlsx": to_xlsx_bytes, "pdf": to_pdf_bytes, "csv": to_csv_bytes}[output_format]
    content = formatter(payload)
    mime = {
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf",
        "csv": "text/csv",
    }[output_format]
    return {
        "filename": f"{payload.get('filename') or report_key}.{output_format}",
        "content": content,
        "content_type": mime,
        "title": payload.get("title") or report_key,
        "period_label": payload.get("period_label") or f"{start} – {end}",
        "rows": len(payload.get("rows", [])),
        "start": start,
        "end": end,
    }


def schedule_due(schedule: EmailReportSchedule, now: datetime | None = None) -> bool:
    if not schedule.enabled:
        return False
    now = now or datetime.now()
    if not TIME_RE.match(str(schedule.run_time or "")):
        return False
    hour, minute = [int(part) for part in str(schedule.run_time).split(":")]
    if now.hour != hour or now.minute != minute:
        return False
    if schedule.frequency == "weekly":
        if schedule.weekday is None or now.weekday() != int(schedule.weekday):
            return False
    elif schedule.frequency == "monthly":
        day = int(schedule.day_of_month or 1)
        last_day = monthrange(now.year, now.month)[1]
        if now.day != min(day, last_day):
            return False
    elif schedule.frequency != "daily":
        return False
    last = schedule.last_run_at
    if last:
        if schedule.frequency == "daily" and last.date() == now.date():
            return False
        if schedule.frequency == "weekly" and last.isocalendar()[:2] == now.isocalendar()[:2]:
            return False
        if schedule.frequency == "monthly" and (last.year, last.month) == (now.year, now.month):
            return False
    return True


def _report_name(report_key: str) -> str:
    if report_key == "ready_reckoner":
        return "HR Ready Reckoner — Leave Summary"
    from app.services.advanced_reports import REPORT_MAP
    definition = REPORT_MAP.get(report_key)
    return definition.name if definition else report_key


def execute_schedule(db, schedule: EmailReportSchedule, trigger: str = "manual") -> dict:
    now = datetime.now()
    try:
        report = build_report_attachment(
            db, schedule.report_key, schedule.format, schedule.date_range, schedule.filters or {},
        )
        body_text = (
            f"{report['title']}\n\n"
            f"Report: {report['title']}\n"
            f"Period: {report['period_label']}\n"
            f"Rows: {report['rows']}\n"
            f"Schedule: {schedule.name}\n"
            f"Generated: {now.strftime('%d %b %Y %H:%M')}\n\n"
            "The report is attached. This is an automated email from Vittala HRMS."
        )
        body_html = (
            f"<p><strong>{report['title']}</strong></p>"
            f"<p>Period: {report['period_label']}<br>Rows: {report['rows']}<br>"
            f"Schedule: {schedule.name}<br>Generated: {now.strftime('%d %b %Y %H:%M')}</p>"
            "<p>The report is attached. This is an automated email from Vittala HRMS.</p>"
        )
        result = send_email_message(
            db,
            schedule.recipients,
            f"{schedule.name} — {report['period_label']}",
            body_text,
            body_html=body_html,
            attachments=[(report["filename"], report["content"], report["content_type"])],
        )
        schedule.last_run_at = now
        schedule.last_status = "success"
        schedule.last_error = None
        db.add(AuditLog(
            user_id=schedule.created_by,
            action="email.report.sent",
            entity="email_report_schedule",
            entity_id=schedule.id,
            details={
                "schedule": schedule.name,
                "report_key": schedule.report_key,
                "period": report["period_label"],
                "recipients": result["recipients"],
                "trigger": trigger,
            },
        ))
        db.commit()
        return {
            "message": f"Report sent to {len(result['recipients'])} recipient(s)",
            "schedule_id": schedule.id,
            "filename": report["filename"],
            "rows": report["rows"],
        }
    except Exception as exc:
        message = str(exc)
        try:
            schedule.last_run_at = now
            schedule.last_status = "failed"
            schedule.last_error = message[:1000]
            db.add(AuditLog(
                user_id=schedule.created_by,
                action="email.report.failed",
                entity="email_report_schedule",
                entity_id=schedule.id,
                details={
                    "schedule": schedule.name,
                    "report_key": schedule.report_key,
                    "error": message[:500],
                    "trigger": trigger,
                },
            ))
            db.commit()
        except Exception:
            db.rollback()
        raise EmailDeliveryError(message) if isinstance(exc, EmailDeliveryError) else exc


def run_due_email_reports(now: datetime | None = None) -> list[dict]:
    from app.database import SessionLocal
    db = SessionLocal()
    results = []
    try:
        now = now or datetime.now()
        schedules = db.query(EmailReportSchedule).filter(EmailReportSchedule.enabled.is_(True)).all()
        for schedule in schedules:
            if not schedule_due(schedule, now):
                continue
            try:
                result = execute_schedule(db, schedule, trigger="schedule")
                results.append({"id": schedule.id, "status": "success", **result})
            except Exception as exc:
                results.append({"id": schedule.id, "status": "failed", "error": str(exc)})
    finally:
        db.close()
    return results
