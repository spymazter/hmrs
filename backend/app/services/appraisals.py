"""Appraisal cycles, review transitions and PDF snapshots."""

import html
import os
import re
from datetime import date, datetime
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.branding import copyright_notice
from app.config import settings
from app.models import AppSetting, Appraisal, AppraisalCycle, Employee

COMPANY_SETTINGS = (
    "company_name", "company_address", "signatory_name", "signatory_designation",
)
APPRAISAL_STATUSES = (
    "pending_self", "pending_manager", "pending_hr", "finalized",
)


class AppraisalError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def today() -> date:
    return date.today()


def cycle_year(cycle: AppraisalCycle) -> int | None:
    return cycle.from_date.year if cycle.from_date else None


def window_open(cycle: AppraisalCycle, day: date | None = None) -> bool:
    day = day or today()
    return bool(
        cycle
        and cycle.status == "active"
        and cycle.from_date <= day <= cycle.to_date
    )


def require_window(cycle: AppraisalCycle, day: date | None = None) -> None:
    """Only allow workflow actions inside the HR/admin-defined annual window."""
    day = day or today()
    if cycle.status != "active":
        raise AppraisalError("The appraisal cycle is not active")
    if day < cycle.from_date:
        raise AppraisalError(f"The appraisal window opens on {cycle.from_date:%d %b %Y}")
    if day > cycle.to_date:
        raise AppraisalError("The appraisal window has closed")


def validate_dates(db: Session, from_date: date, to_date: date,
                   exclude_id: int | None = None) -> int:
    """Validate a single annual cycle and return its year."""
    if to_date < from_date:
        raise AppraisalError("The appraisal end date must be on or after the start date")
    year = from_date.year
    query = db.query(AppraisalCycle)
    if exclude_id:
        query = query.filter(AppraisalCycle.id != exclude_id)
    for cycle in query.all():
        if cycle.from_date and cycle.from_date.year == year:
            raise AppraisalError(f"An appraisal cycle already exists for {year}")
    return year


def sync_participants(db: Session, cycle: AppraisalCycle) -> int:
    """Create appraisal rows for active employees who are missing one."""
    existing = {
        row[0]
        for row in db.query(Appraisal.employee_id)
        .filter(Appraisal.cycle_id == cycle.id)
        .all()
    }
    created = 0
    for employee in db.query(Employee).filter(Employee.status == "active").all():
        if employee.id in existing:
            continue
        db.add(Appraisal(
            employee_id=employee.id,
            cycle_id=cycle.id,
            status="pending_self",
        ))
        created += 1
    db.commit()
    return created


def serialize(db: Session, appraisal: Appraisal) -> dict:
    employee = appraisal.employee or db.get(Employee, appraisal.employee_id)
    cycle = appraisal.cycle or db.get(AppraisalCycle, appraisal.cycle_id)
    manager = employee.manager if employee else None
    return {
        "id": appraisal.id,
        "employee_id": appraisal.employee_id,
        "cycle_id": appraisal.cycle_id,
        "employee_code": employee.employee_code if employee else None,
        "employee_name": employee.full_name if employee else None,
        "designation": employee.designation_name if employee else None,
        "department": employee.department_name if employee else None,
        "manager_id": employee.manager_id if employee else None,
        "manager_name": manager.full_name if manager else None,
        "cycle_name": cycle.name if cycle else None,
        "cycle_from_date": cycle.from_date if cycle else None,
        "cycle_to_date": cycle.to_date if cycle else None,
        "cycle_status": cycle.status if cycle else None,
        "self_rating": appraisal.self_rating,
        "self_summary": appraisal.self_summary,
        "manager_rating": appraisal.manager_rating,
        "manager_summary": appraisal.manager_summary,
        "hr_rating": appraisal.hr_rating,
        "hr_summary": appraisal.hr_summary,
        "status": appraisal.status,
        "recommended_increment_pct": appraisal.recommended_increment_pct,
        "revised_designation": appraisal.revised_designation,
        "effective_date": appraisal.effective_date,
        "pdf_filename": appraisal.pdf_filename,
        "submitted_at": appraisal.submitted_at,
        "manager_submitted_at": appraisal.manager_submitted_at,
        "finalized_at": appraisal.finalized_at,
        "created_at": appraisal.created_at,
    }


def serialize_cycle(db: Session, cycle: AppraisalCycle, day: date | None = None) -> dict:
    counts = dict(
        db.query(Appraisal.status, func.count(Appraisal.id))
        .filter(Appraisal.cycle_id == cycle.id)
        .group_by(Appraisal.status)
        .all()
    )
    data = {
        "id": cycle.id,
        "name": cycle.name,
        "from_date": cycle.from_date,
        "to_date": cycle.to_date,
        "status": cycle.status,
        "year": cycle_year(cycle),
        "total": sum(counts.values()),
        "pending_self": counts.get("pending_self", 0),
        "pending_manager": counts.get("pending_manager", 0),
        "pending_hr": counts.get("pending_hr", 0),
        "finalized": counts.get("finalized", 0),
        "window_open": window_open(cycle, day),
        "created_at": cycle.created_at,
    }
    return data


def _settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).filter(AppSetting.key.in_(COMPANY_SETTINGS)).all()
    values = {row.key: row.value or "" for row in rows}
    return {key: values.get(key, "") for key in COMPANY_SETTINGS}


def _text(value) -> str:
    return html.escape(str(value or ""), quote=False).replace("\n", "<br/>")


def generate_pdf(appraisal: Appraisal, db: Session) -> str:
    """Render, persist and attach the final appraisal PDF snapshot."""
    employee = appraisal.employee or db.get(Employee, appraisal.employee_id)
    cycle = appraisal.cycle or db.get(AppraisalCycle, appraisal.cycle_id)
    company = _settings(db)

    styles = getSampleStyleSheet()
    title = styles["Title"]
    heading = styles["Heading2"]
    body = styles["BodyText"]
    body.leading = 15

    story = []
    if company["company_name"]:
        story.append(Paragraph(_text(company["company_name"]), heading))
    if company["company_address"]:
        story.append(Paragraph(_text(company["company_address"]), body))
    story.append(Paragraph("Performance Appraisal", title))
    story.append(Spacer(1, 6))

    def line(label: str, value) -> None:
        if value in (None, ""):
            return
        story.append(Paragraph(f"<b>{html.escape(label)}:</b> {_text(value)}", body))

    line("Employee", f"{employee.full_name} ({employee.employee_code})" if employee else "")
    line("Designation", employee.designation_name if employee else "")
    line("Department", employee.department_name if employee else "")
    line("Review period", f"{cycle.from_date:%d %b %Y} to {cycle.to_date:%d %b %Y}")
    line("Cycle", cycle.name)
    line("Manager", employee.manager.full_name if employee and employee.manager else "—")

    def section(title_text: str, rating: float | None, summary: str | None) -> None:
        if rating is None and not summary:
            return
        story.append(Spacer(1, 8))
        story.append(Paragraph(title_text, heading))
        if rating is not None:
            line("Rating", f"{rating:g} / 5")
        if summary:
            story.append(Paragraph(_text(summary), body))

    section("Self review", appraisal.self_rating, appraisal.self_summary)
    section("Manager review", appraisal.manager_rating, appraisal.manager_summary)
    section("HR final review", appraisal.hr_rating, appraisal.hr_summary)

    if any((
        appraisal.recommended_increment_pct is not None,
        appraisal.revised_designation,
        appraisal.effective_date,
    )):
        story.append(Spacer(1, 8))
        story.append(Paragraph("Recommendation", heading))
        if appraisal.recommended_increment_pct is not None:
            line("Recommended increment", f"{appraisal.recommended_increment_pct:g}%")
        line("Revised designation", appraisal.revised_designation)
        if appraisal.effective_date:
            line("Effective date", f"{appraisal.effective_date:%d %b %Y}")

    story.append(Spacer(1, 18))
    line("Signed", company["signatory_name"])
    line("Designation", company["signatory_designation"])
    line("Company", company["company_name"])
    if appraisal.finalized_at:
        line("Finalized on", f"{appraisal.finalized_at:%d %b %Y}")

    if not story:
        story.append(Paragraph("&nbsp;", body))

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4, topMargin=20 * mm, bottomMargin=20 * mm,
        leftMargin=22 * mm, rightMargin=22 * mm,
        title="Performance appraisal", author=settings.ORGANIZATION_NAME,
    )

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawCentredString(A4[0] / 2, 10 * mm, copyright_notice())
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)

    os.makedirs(settings.PDF_DIR, exist_ok=True)
    code = re.sub(
        r"[^A-Za-z0-9_-]", "",
        employee.employee_code if employee else str(appraisal.employee_id),
    )
    filename = (
        f"appraisal_{appraisal.id}_{code or appraisal.employee_id}_"
        f"{cycle_year(cycle) or datetime.now().year}.pdf"
    )
    path = os.path.join(settings.PDF_DIR, filename)
    with open(path, "wb") as handle:
        handle.write(buffer.getvalue())
    appraisal.pdf_filename = filename
    db.commit()
    db.refresh(appraisal)
    return filename
