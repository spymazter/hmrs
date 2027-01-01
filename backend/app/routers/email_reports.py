"""Admin-only SMTP settings and scheduled email report API."""

from __future__ import annotations

import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.database import get_db
from app.models import (
    Department, Designation, EmailReportSchedule, Location, Shift, User,
)
from app.services.advanced_reports import REPORT_MAP
from app.services.email_reports import (
    DATE_RANGE_LABELS, FREQUENCY_LABELS, WEEKDAY_LABELS,
    EmailDeliveryError, execute_schedule, get_smtp_config, parse_recipients,
    save_smtp_config, send_email_message,
)

router = APIRouter(prefix="/api/system/email", tags=["Email reports"])

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
ALLOWED_FILTER_KEYS = {
    "department_id", "location_id", "designation_id", "shift_id",
    "employee_code", "employee_name",
}


class SMTPSettingsIn(BaseModel):
    host: str
    port: int = 587
    username: str = ""
    password: str | None = None
    clear_password: bool = False
    from_email: str
    from_name: str = "Vittala HRMS"
    security: str = "starttls"
    enabled: bool = False


class EmailTestIn(BaseModel):
    to: str
    subject: str | None = None
    message: str | None = None


class ReportScheduleIn(BaseModel):
    name: str
    report_key: str
    format: str = "xlsx"
    date_range: str = "previous_day"
    recipients: str
    frequency: str = "daily"
    run_time: str = "08:00"
    weekday: int | None = None
    day_of_month: int | None = None
    filters: dict = Field(default_factory=dict)
    enabled: bool = True


def _report_name(report_key: str) -> str:
    if report_key == "ready_reckoner":
        return "HR Ready Reckoner — Leave Summary"
    definition = REPORT_MAP.get(report_key)
    return definition.name if definition else report_key


def _clean_filters(value: dict | None) -> dict:
    cleaned = {}
    for key, raw in (value or {}).items():
        if key not in ALLOWED_FILTER_KEYS:
            raise HTTPException(400, f"Unsupported report filter: {key}")
        if raw in (None, ""):
            continue
        if key in {"department_id", "location_id", "designation_id", "shift_id"}:
            try:
                cleaned[key] = int(raw)
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} must be a number")
        else:
            cleaned[key] = str(raw).strip()[:120]
    return cleaned


def _validate_schedule(payload: ReportScheduleIn, db: Session) -> dict:
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(400, "Schedule name is required")
    report_key = (payload.report_key or "").strip()
    if report_key != "ready_reckoner" and report_key not in REPORT_MAP:
        raise HTTPException(400, "Unknown report selected")
    output_format = (payload.format or "xlsx").strip().lower()
    if output_format not in {"xlsx", "pdf", "csv"}:
        raise HTTPException(400, "Format must be xlsx, pdf or csv")
    if report_key == "ready_reckoner" and output_format != "xlsx":
        raise HTTPException(400, "HR Ready Reckoner is available only as XLSX")
    date_range = (payload.date_range or "previous_day").strip()
    if date_range not in DATE_RANGE_LABELS:
        raise HTTPException(400, "Invalid date range selected")
    try:
        recipients = ", ".join(parse_recipients(payload.recipients))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    frequency = (payload.frequency or "daily").strip().lower()
    if frequency not in FREQUENCY_LABELS:
        raise HTTPException(400, "Frequency must be daily, weekly or monthly")
    run_time = (payload.run_time or "08:00").strip()
    if not TIME_RE.match(run_time):
        raise HTTPException(400, "Run time must be HH:MM (24-hour)")
    weekday = payload.weekday
    day_of_month = payload.day_of_month
    if frequency == "weekly":
        if weekday is None or not (0 <= int(weekday) <= 6):
            raise HTTPException(400, "Weekday is required for weekly schedules (0=Monday … 6=Sunday)")
        weekday = int(weekday)
        day_of_month = None
    elif frequency == "monthly":
        if day_of_month is None or not (1 <= int(day_of_month) <= 31):
            raise HTTPException(400, "Day of month must be between 1 and 31")
        day_of_month = int(day_of_month)
        weekday = None
    else:
        weekday = None
        day_of_month = None
    return {
        "name": name[:180],
        "report_key": report_key,
        "format": output_format,
        "date_range": date_range,
        "recipients": recipients,
        "filters": _clean_filters(payload.filters),
        "frequency": frequency,
        "run_time": run_time,
        "weekday": weekday,
        "day_of_month": day_of_month,
        "enabled": bool(payload.enabled),
    }


def _schedule_dict(schedule: EmailReportSchedule) -> dict:
    if schedule.frequency == "weekly":
        day_text = WEEKDAY_LABELS[schedule.weekday] if schedule.weekday in range(7) else "—"
    elif schedule.frequency == "monthly":
        day_text = f"Day {schedule.day_of_month}"
    else:
        day_text = "Every day"
    return {
        "id": schedule.id,
        "name": schedule.name,
        "report_key": schedule.report_key,
        "report_name": _report_name(schedule.report_key),
        "format": schedule.format,
        "date_range": schedule.date_range,
        "date_range_label": DATE_RANGE_LABELS.get(schedule.date_range, schedule.date_range),
        "recipients": schedule.recipients,
        "recipient_list": parse_recipients(schedule.recipients) if schedule.recipients else [],
        "filters": schedule.filters or {},
        "frequency": schedule.frequency,
        "frequency_label": FREQUENCY_LABELS.get(schedule.frequency, schedule.frequency),
        "run_time": schedule.run_time,
        "weekday": schedule.weekday,
        "day_of_month": schedule.day_of_month,
        "schedule_text": f"{FREQUENCY_LABELS.get(schedule.frequency, schedule.frequency)} · {day_text} · {schedule.run_time}",
        "enabled": bool(schedule.enabled),
        "last_run_at": schedule.last_run_at.isoformat(timespec="seconds") if schedule.last_run_at else None,
        "last_status": schedule.last_status,
        "last_error": schedule.last_error,
        "created_at": schedule.created_at.isoformat(timespec="seconds") if schedule.created_at else None,
    }


@router.get("/options")
def email_report_options(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    reports = [
        {"id": item.id, "name": item.name, "category": item.category}
        for item in REPORT_MAP.values()
    ]
    reports.append({
        "id": "ready_reckoner",
        "name": "HR Ready Reckoner — Leave Summary",
        "category": "Leave",
    })
    return {
        "reports": reports,
        "formats": [
            {"value": "xlsx", "label": "Excel (XLSX)"},
            {"value": "pdf", "label": "PDF"},
            {"value": "csv", "label": "CSV"},
        ],
        "date_ranges": [{"value": key, "label": label} for key, label in DATE_RANGE_LABELS.items()],
        "frequencies": [{"value": key, "label": label} for key, label in FREQUENCY_LABELS.items()],
        "weekdays": [{"value": index, "label": label} for index, label in enumerate(WEEKDAY_LABELS)],
        "departments": [{"id": row.id, "name": row.name} for row in db.query(Department).order_by(Department.name).all()],
        "locations": [{"id": row.id, "name": row.name} for row in db.query(Location).order_by(Location.name).all()],
        "designations": [{"id": row.id, "name": row.name} for row in db.query(Designation).order_by(Designation.name).all()],
        "shifts": [{"id": row.id, "name": row.name} for row in db.query(Shift).order_by(Shift.name).all()],
    }


@router.get("/settings")
def get_email_settings(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return get_smtp_config(db)


@router.put("/settings")
def update_email_settings(
    payload: SMTPSettingsIn,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    try:
        return save_smtp_config(db, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/test")
def test_email_settings(
    payload: EmailTestIn,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    try:
        result = send_email_message(
            db,
            payload.to,
            payload.subject or "Vittala HRMS — test email",
            payload.message or (
                "This is a test email from Vittala HRMS. "
                "Your SMTP configuration is working correctly."
            ),
            require_enabled=False,
        )
        return {"message": f"Test email sent to {', '.join(result['recipients'])}", **result}
    except (EmailDeliveryError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/schedules")
def list_report_schedules(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    rows = db.query(EmailReportSchedule).order_by(EmailReportSchedule.id.asc()).all()
    return [_schedule_dict(row) for row in rows]


@router.post("/schedules", status_code=201)
def create_report_schedule(
    payload: ReportScheduleIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    values = _validate_schedule(payload, db)
    schedule = EmailReportSchedule(created_by=user.id, **values)
    db.add(schedule)
    db.commit()
    db.refresh(schedule)
    return _schedule_dict(schedule)


@router.put("/schedules/{schedule_id}")
def update_report_schedule(
    schedule_id: int,
    payload: ReportScheduleIn,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    schedule = db.get(EmailReportSchedule, schedule_id)
    if not schedule:
        raise HTTPException(404, "Report schedule not found")
    values = _validate_schedule(payload, db)
    for key, value in values.items():
        setattr(schedule, key, value)
    db.commit()
    db.refresh(schedule)
    return _schedule_dict(schedule)


@router.delete("/schedules/{schedule_id}", status_code=204)
def delete_report_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    schedule = db.get(EmailReportSchedule, schedule_id)
    if not schedule:
        raise HTTPException(404, "Report schedule not found")
    db.delete(schedule)
    db.commit()


@router.post("/schedules/{schedule_id}/run")
def run_report_schedule_now(
    schedule_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    schedule = db.get(EmailReportSchedule, schedule_id)
    if not schedule:
        raise HTTPException(404, "Report schedule not found")
    if not schedule.created_by:
        schedule.created_by = user.id
    try:
        return execute_schedule(db, schedule, trigger="manual")
    except (EmailDeliveryError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
