"""Salary slip PDF generation."""

import html
import os

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from app.branding import copyright_notice
from app.config import settings
from app.models import AppSetting
from app.utils import round2

COMPANY_KEYS = ("company_name", "company_address", "signatory_name", "signatory_designation")

ONES = (
    "", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
    "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
    "Seventeen", "Eighteen", "Nineteen",
)
TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _money(value) -> str:
    return f"{round2(value):,.2f}"


def _text(value) -> str:
    return html.escape(str(value or ""), quote=False)


def _number_text(value) -> str:
    number = float(value or 0)
    return str(int(number)) if number.is_integer() else f"{number:g}"


def _two_digits(number: int) -> str:
    if number < 20:
        return ONES[number]
    return TENS[number // 10] + (f" {ONES[number % 10]}" if number % 10 else "")


def _indian_words(number: int) -> str:
    if number < 0:
        return f"Minus {_indian_words(-number)}"
    if number == 0:
        return "Zero"
    parts = []
    crore, number = divmod(number, 10_000_000)
    lakh, number = divmod(number, 100_000)
    thousand, number = divmod(number, 1_000)
    hundred, number = divmod(number, 100)
    if crore:
        parts.append(f"{_indian_words(crore)} Crore")
    if lakh:
        parts.append(f"{_two_digits(lakh)} Lakh")
    if thousand:
        parts.append(f"{_two_digits(thousand)} Thousand")
    if hundred:
        parts.append(f"{_two_digits(hundred)} Hundred")
    if number:
        parts.append(_two_digits(number))
    return " ".join(parts)


def _amount_in_words(value) -> str:
    amount = round2(value or 0)
    prefix = "Minus " if amount < 0 else ""
    amount = abs(amount)
    rupees = int(amount)
    paise = int(round((amount - rupees) * 100))
    if paise == 100:
        rupees += 1
        paise = 0
    words = f"{prefix}Rupees {_indian_words(rupees)}"
    if paise:
        words += f" and {_indian_words(paise)} Paise"
    return f"{words} Only"


def _company_settings(db) -> dict[str, str]:
    rows = db.query(AppSetting).filter(AppSetting.key.in_(COMPANY_KEYS)).all()
    values = {row.key: row.value or "" for row in rows}
    return {key: values.get(key, "") for key in COMPANY_KEYS}


def generate_payslip_pdf(payslip, db) -> str:
    os.makedirs(settings.PDF_DIR, exist_ok=True)
    emp = payslip.employee
    period = payslip.period
    safe_code = (emp.employee_code if emp else "EMP").replace("/", "-")
    filename = f"payslip_{safe_code}_{period.year}{period.month:02d}_{payslip.id}.pdf"
    path = os.path.join(settings.PDF_DIR, filename)

    styles = getSampleStyleSheet()
    company_style = ParagraphStyle(
        "CompanyName", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=13, leading=16, alignment=TA_CENTER, textColor=colors.black,
    )
    address_style = ParagraphStyle(
        "CompanyAddress", parent=styles["Normal"], fontSize=8.5, leading=11,
        alignment=TA_CENTER, textColor=colors.black,
    )
    slip_title_style = ParagraphStyle(
        "SlipTitle", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=10.5, leading=13, alignment=TA_CENTER, textColor=colors.black,
    )
    small = ParagraphStyle(
        "Small", parent=styles["Normal"], fontSize=8.5, leading=11,
        alignment=TA_LEFT, textColor=colors.black,
    )
    centered_small = ParagraphStyle(
        "CenteredSmall", parent=small, alignment=TA_CENTER,
    )
    signature_style = ParagraphStyle(
        "Signature", parent=small, alignment=TA_RIGHT,
    )

    company = _company_settings(db)
    company_name = company.get("company_name") or settings.ORGANIZATION_NAME
    company_address = company.get("company_address") or ""

    doc = SimpleDocTemplate(
        path, pagesize=A4,
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=12 * mm,
        title=f"Salary Slip - {safe_code} - {period.name}",
        author=settings.ORGANIZATION_NAME,
    )

    story = [Paragraph(_text(company_name), company_style)]
    if company_address:
        story.append(Paragraph(_text(company_address), address_style))
    story += [
        Spacer(1, 6 * mm),
        Paragraph(
            _text(f"Pay Slip for the month of {period.start_date.strftime('%b/%Y')}"),
            slip_title_style,
        ),
        Spacer(1, 5 * mm),
    ]

    ref_no = (emp.device_user_id if emp else "") or (emp.employee_code if emp else "")
    info = [
        ["Ref. No.", ref_no, "Employee Name:", emp.full_name if emp else ""],
        ["PF. No.", getattr(emp, "pf_number", "") or "", "ESI No.", getattr(emp, "esi_number", "") or ""],
        ["NOD", _number_text(payslip.total_days), "NDP", _number_text(payslip.net_days_paid)],
        ["Designation", emp.designation_name if emp else "", "UAN", getattr(emp, "uan", "") or ""],
        ["LOP", _number_text(getattr(payslip, "lop_days", 0)), "", ""],
    ]
    info_table = Table(info, colWidths=[30 * mm, 60 * mm, 32 * mm, 58 * mm])
    info_table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story += [info_table, Spacer(1, 6 * mm)]

    if getattr(payslip, "professional_charges", 0):
        # Professional fees are entered as a net amount; the earnings line
        # carries net + TDS so gross and net still reconcile.
        earnings = [("PROFESSIONAL FEES", payslip.gross_salary)]
    else:
        earnings = [
            ("BASIC", payslip.basic),
            ("DA", getattr(payslip, "da", 0) or 0),
            ("HRA", payslip.hra),
            ("CONVEYANCE", getattr(payslip, "conveyance", 0) or 0),
            ("MED.ALLOW", getattr(payslip, "medical_allowance", 0) or 0),
            ("SPECIAL ALLOW", getattr(payslip, "special_allowance", 0) or 0),
            ("OTHER ALLOWANCES", payslip.allowances),
        ]
    deductions = [
        ("PF", payslip.provident_fund),
        ("ESI", payslip.esi),
        ("PT", payslip.professional_tax),
        ("TDS", payslip.income_tax),
        ("SALARY ADVANCE", getattr(payslip, "advance_deduction", 0) or 0),
        ("OTHER DEDUCTIONS", payslip.other_deductions),
    ]
    earnings = [(label, amount) for label, amount in earnings if round2(amount or 0)]
    deductions = [(label, amount) for label, amount in deductions if round2(amount or 0)]

    rows = [["Earnings", "Amount", "Deductions", "Amount"]]
    for index in range(max(len(earnings), len(deductions))):
        e_name, e_amount = earnings[index] if index < len(earnings) else ("", "")
        d_name, d_amount = deductions[index] if index < len(deductions) else ("", "")
        rows.append([
            e_name, _money(e_amount) if e_name else "",
            d_name, _money(d_amount) if d_name else "",
        ])
    rows.append([
        "Total", _money(payslip.gross_salary),
        "Total", _money(payslip.total_deductions),
    ])
    rows.append(["Net Pay", _money(payslip.net_salary), "", ""])

    table = Table(rows, colWidths=[34 * mm, 52 * mm, 48 * mm, 46 * mm])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, -2), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]))
    story += [table, Spacer(1, 4 * mm)]

    story.append(Paragraph(
        f"<b>In Words</b>&nbsp;&nbsp;&nbsp;{_text(_amount_in_words(payslip.net_salary))}",
        small,
    ))
    story.append(Spacer(1, 10 * mm))

    signature = Table(
        [["", Paragraph("Signature", signature_style)]],
        colWidths=[120 * mm, 60 * mm],
    )
    signature.setStyle(TableStyle([
        ("LINEABOVE", (1, 0), (1, 0), 0.5, colors.black),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
    ]))
    story += [
        signature,
        Spacer(1, 4 * mm),
        Paragraph(
            "System Generated Pay Slip Signature Not Required",
            centered_small,
        ),
    ]
    def footer(canvas, document):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawCentredString(A4[0] / 2, 6 * mm, copyright_notice())
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)

    payslip.pdf_filename = filename
    return filename
