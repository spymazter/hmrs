"""Letter templates, merge fields and PDF generation for HR letters."""

import html
import logging
import os
import re
from datetime import date, datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from sqlalchemy.orm import Session

from app.branding import copyright_notice
from app.config import settings
from app.models import AppSetting, Employee, Letter, LetterTemplate
from app.services.employee_documents import attach_letter_pdf

logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
ALLOWED_TAGS = ("b", "strong", "i", "em", "u")
BREAK_RE = re.compile(r"</(?:p|div|li|h[1-4])>|<br\s*/?>", re.IGNORECASE)

COMPANY_SETTINGS = (
    "company_name", "company_address", "signatory_name", "signatory_designation",
)
REQUIRED_TOKENS = {
    "appointment": ("employee_name", "designation", "joining_date", "ctc", "company_name"),
    "offer": ("candidate_name", "designation", "joining_date", "ctc", "company_name"),
}


class LetterError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def get_settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).filter(AppSetting.key.in_(COMPANY_SETTINGS)).all()
    values = {row.key: row.value or "" for row in rows}
    return {key: values.get(key, "") for key in COMPANY_SETTINGS}


def set_settings(db: Session, values: dict[str, str]) -> dict[str, str]:
    for key in COMPANY_SETTINGS:
        setting = db.get(AppSetting, key)
        if setting is None:
            setting = AppSetting(key=key, value=values.get(key, ""))
            db.add(setting)
        else:
            setting.value = values.get(key, "")
    db.commit()
    return get_settings(db)


def _date_text(value) -> str:
    if isinstance(value, (date, datetime)):
        return value.strftime("%d %B %Y")
    return str(value or "")


def _money(value) -> str:
    if value in (None, ""):
        return ""
    return f"₹ {float(value):,.0f}"


def _employee_values(employee: Employee | None) -> dict[str, str]:
    if employee is None:
        return {}
    return {
        "employee_name": employee.full_name,
        "employee_code": employee.employee_code or "",
        "father_name": employee.father_or_spouse_name or "",
        "pan_number": employee.pan_number or "",
        "aadhaar_number": employee.aadhaar_number or "",
        "bank_name": employee.bank_name or "",
        "bank_account": employee.bank_account or "",
        "bank_ifsc": employee.bank_ifsc or "",
        "confirmation_date": _date_text(employee.confirmation_date),
        "address": employee.address or "",
    }


def build_values(letter: Letter, db: Session) -> dict[str, str]:
    values = get_settings(db)
    values.update({
        "candidate_name": letter.candidate_name or "",
        "employee_name": letter.candidate_name or "",
        "candidate_email": letter.candidate_email or "",
        "candidate_phone": letter.candidate_phone or "",
        "designation": letter.designation or "",
        "department": letter.department or "",
        "location": letter.location or "",
        "ctc": _money(letter.ctc),
        "probation_months": str(letter.probation_months or ""),
        "joining_date": _date_text(letter.joining_date),
        "offer_valid_until": _date_text(letter.offer_valid_until),
        "letter_number": letter.letter_number or "",
        "issue_date": _date_text(letter.issue_date),
    })
    if letter.employee_id:
        employee = db.get(Employee, letter.employee_id)
        values.update(_employee_values(employee))
        if employee and not letter.candidate_name:
            values["candidate_name"] = employee.full_name
    if letter.values_json:
        values.update({str(key): "" if value is None else str(value) for key, value in letter.values_json.items()})
    return values


def _sanitize(fragment: str) -> str:
    safe = html.escape(fragment, quote=False)
    for tag in ALLOWED_TAGS:
        safe = re.sub(
            rf"&lt;(/?{tag})&gt;",
            lambda match: f"<{match.group(1)}>",
            safe,
            flags=re.IGNORECASE,
        )
    safe = re.sub(r"&lt;br\s*/?&gt;", "<br/>", safe, flags=re.IGNORECASE)
    safe = re.sub(r"&lt;/?[^&]+?&gt;", "", safe)
    return safe


def render_body(template: LetterTemplate, values: dict[str, str], body: str | None = None) -> str:
    missing = [token for token in REQUIRED_TOKENS.get(template.letter_type, ())
               if not str(values.get(token, "")).strip()]
    if missing:
        raise LetterError("Missing required letter fields: " + ", ".join(missing))

    def replace(match: re.Match) -> str:
        return html.escape(str(values.get(match.group(1), "")), quote=False)

    body = TOKEN_RE.sub(replace, body if body is not None else template.body)
    return BREAK_RE.sub("\n", body)


def render_letter_body(letter: Letter, db: Session, template: LetterTemplate | None = None) -> str:
    """Render a letter from the template body frozen when it was requested."""
    if template is None and letter.template_id:
        template = db.get(LetterTemplate, letter.template_id)
    if template is None:
        raise LetterError("Letter template not found", 404)
    return render_body(template, build_values(letter, db), letter.body_snapshot or template.body)


def build_pdf_bytes(body: str) -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4, topMargin=20 * mm, bottomMargin=20 * mm,
        leftMargin=22 * mm, rightMargin=22 * mm,
        title="HR letter", author=settings.ORGANIZATION_NAME,
    )
    style = getSampleStyleSheet()["BodyText"]
    style.leading = 16
    story = []
    for line in body.split("\n"):
        line = line.strip()
        if line:
            # Token values were escaped for safe HTML preview. Undo that layer
            # once so the PDF sanitizer can apply its own allow-list cleanly.
            story.append(Paragraph(_sanitize(html.unescape(line)), style))
            story.append(Spacer(1, 5))
    if not story:
        story.append(Paragraph("&nbsp;", style))
    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawCentredString(A4[0] / 2, 10 * mm, copyright_notice())
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def generate_pdf(letter: Letter, db: Session) -> str:
    """Render, persist and attach a PDF snapshot to the letter record."""
    if not letter.template_id:
        raise LetterError("Letter has no template")
    template = db.get(LetterTemplate, letter.template_id)
    if template is None:
        raise LetterError("Letter template not found", 404)
    body = render_letter_body(letter, db, template)
    os.makedirs(settings.PDF_DIR, exist_ok=True)
    safe_type = re.sub(r"[^a-z0-9_-]", "", letter.letter_type.lower())
    filename = f"letter_{letter.id}_{safe_type}_{datetime.now().strftime('%Y%m%d%H%M%S')}.pdf"
    path = os.path.join(settings.PDF_DIR, filename)
    with open(path, "wb") as handle:
        handle.write(build_pdf_bytes(body))
    letter.pdf_filename = filename
    letter.status = "generated"
    letter.generated_at = datetime.now()
    db.commit()
    db.refresh(letter)
    try:
        # Make the PDF downloadable from the employee's Documents page too.
        attach_letter_pdf(db, letter, force=True)
    except Exception:  # A document-copy failure must not lose the generated PDF.
        db.rollback()
        logger.exception("Could not attach letter %s to employee documents", letter.id)
    return filename
