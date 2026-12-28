import csv
import io
import os
import re
import zipfile
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from openpyxl import Workbook, load_workbook
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.auth import payroll_scoped_employee_id, require
from app.config import settings
from app.database import get_db
from app.models import Employee, PayrollPeriod, Payslip, SalaryAdvance, SalaryStructure
from app.schemas import (
    PayrollPeriodCreate, PayrollPeriodOut, PayrollPeriodUpdate, PayslipDownloadRequest,
    PayslipOut, ProcessPayrollRequest, RecomputePayrollRequest,
    SalaryAdvanceCreate, SalaryAdvanceOut, SalaryAdvanceUpdate,
    SalaryStructureCreate, SalaryStructureOut,
    SalaryStructureUpdate,
)
from app.services.payroll import process_payroll
from app.utils import month_bounds, parse_date, round2, tds_settings, to_csv

router = APIRouter(prefix="/api/payroll", tags=["Payroll"])


@router.get("/employees")
def payroll_employee_options(
    db: Session = Depends(get_db),
    _=Depends(require("payroll.view", "payroll.manage")),
):
    """Minimal employee list for salary-structure editing, scoped to payroll rights."""
    rows = db.query(Employee).order_by(Employee.employee_code).limit(500).all()
    return {"items": [
        {
            "id": row.id,
            "employee_code": row.employee_code,
            "first_name": row.first_name,
            "last_name": row.last_name,
            "full_name": row.full_name,
        }
        for row in rows
    ]}


# Salary structure import/export ---------------------------------------------
SALARY_HEADERS = [
    "Employee Code", "Employee Name", "Employee ID",
    "PF No.", "ESI No.", "UAN", "Effective From",
    "Basic", "DA", "HRA", "Conveyance", "Medical Allowance", "Special Allowance",
    "Provident Fund", "ESI", "Professional Tax", "TDS",
    "Professional Fees", "Professional Fees TDS %",
    "Other Earnings", "Other Deductions",
]

COLUMN_ALIASES = {
    "employeecode": "employee_code", "empcode": "employee_code", "code": "employee_code",
    "deviceuserid": "employee_code", "deviceid": "employee_code", "biometricid": "employee_code",
    "enrollmentno": "employee_code", "uid": "employee_code",
    "employeeid": "employee_id", "empid": "employee_id",
    "employeename": "employee_name", "name": "employee_name",
    "pfno": "pf_number", "pfnumber": "pf_number", "pfaccountno": "pf_number",
    "pfaccountnumber": "pf_number", "providentfundno": "pf_number",
    "providentfundnumber": "pf_number",
    "esino": "esi_number", "esinumber": "esi_number",
    "uan": "uan", "universalaccountnumber": "uan",
    "effectivefrom": "effective_from", "effectivedate": "effective_from",
    "fromdate": "effective_from", "date": "effective_from",
    "basic": "basic", "basicsalary": "basic", "basicpay": "basic",
    "da": "da", "dearnessallowance": "da", "dearness": "da", "dearnesspay": "da",
    "hra": "hra", "houserentallowance": "hra", "houserent": "hra",
    "medical": "medical_allowance", "medicalallowance": "medical_allowance",
    "medicalallow": "medical_allowance",
    "specialallowance": "special_allowance", "splallowance": "special_allowance",
    "special": "special_allowance",
    "conveyance": "conveyance", "conveyanceallowance": "conveyance",
    "transportallowance": "conveyance", "conv": "conveyance",
    "providentfund": "provident_fund", "pf": "provident_fund", "provident": "provident_fund",
    "esi": "esi", "employerstateinsurance": "esi",
    "professionaltax": "professional_tax", "pt": "professional_tax",
    "incometax": "income_tax", "tds": "income_tax", "tax": "income_tax",
    "professionalfeestds": "tds_percentage", "professionalfeestdspercent": "tds_percentage",
    "professionalfeestdsrate": "tds_percentage", "tdspercentage": "tds_percentage",
    "tdsrate": "tds_percentage",
    "professionalfees": "professional_charges", "professionalcharges": "professional_charges",
    "professionalfeesnet": "professional_charges", "professionalchargesnet": "professional_charges",
    "netsalary": "professional_charges", "professionalfee": "professional_charges",
    "professionalfeesmode": "is_professional_fee",
    "isprofessionalfee": "is_professional_fee", "professionalmode": "is_professional_fee",
    "otherearnings": "other_earnings", "allowances": "other_earnings",
    "otherdeductions": "other_deductions", "deductions": "other_deductions",
}

NUMERIC_FIELDS = (
    "basic", "da", "hra", "conveyance", "medical_allowance", "special_allowance",
    "provident_fund", "esi", "professional_tax", "income_tax", "tds_percentage",
    "professional_charges",
)


def _norm(value) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _number(value) -> float:
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return round2(value)
    text = str(value).strip().replace(",", "").replace("₹", "").replace("Rs.", "").strip()
    if not text:
        return 0.0
    return round2(float(text))


def _identifier(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _boolean(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {
        "1", "true", "yes", "y", "on", "professional", "professional fee",
        "professional fees",
    }


def _apply_statutory_fields(employee, row: dict) -> None:
    for field in ("pf_number", "esi_number", "uan"):
        value = _identifier(row.get(field))
        if value:
            setattr(employee, field, value)


def _effective_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    try:
        return parse_date(value)
    except (ValueError, TypeError):
        text = str(value).strip()
        for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%d-%b-%Y", "%d %b %Y"):
            try:
                return datetime.strptime(text[:20], fmt).date()
            except ValueError:
                continue
        raise ValueError(f"Invalid effective date: {value}")


def _parse_items(value) -> list[dict]:
    if not value:
        return []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    items = []
    for part in str(value).replace("|", ";").split(";"):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            name, amount = part.split(":", 1)
        elif "=" in part:
            name, amount = part.split("=", 1)
        else:
            continue
        items.append({"name": name.strip(), "amount": _number(amount)})
    return items


def _serialize_items(value) -> str:
    if not isinstance(value, list):
        return ""
    return "; ".join(
        f"{item.get('name', '')}: {item.get('amount', 0)}"
        for item in value if isinstance(item, dict)
    )


def _structure_gross(item: SalaryStructure) -> float:
    return round2(
        (item.basic or 0) + (item.da or 0) + (item.hra or 0)
        + (item.conveyance or 0) + (item.medical_allowance or 0)
        + (item.special_allowance or 0)
        + sum((entry.get("amount") or 0) for entry in (item.other_earnings or []))
    )


def _structure_tds(item: SalaryStructure) -> float:
    """TDS shown on export: a manual amount wins, else the percentage applies.

    Professional-fee structures use the entered net salary as the base so the
    percentage never inflates or reduces the net pay.
    """
    manual, percentage = tds_settings(item)
    if manual:
        return round2(manual)
    if not percentage:
        return 0.0
    base = round2(item.professional_charges or 0) if item.is_professional_fee else _structure_gross(item)
    return round2(base * percentage / 100)


def _structure_rows(
    db: Session, include_demo: bool = False, latest_only: bool = True,
) -> list[dict]:
    query = db.query(SalaryStructure).join(Employee)
    if not include_demo:
        query = query.filter(Employee.employee_code.like("DEV-%"))
    query = query.order_by(
        Employee.employee_code,
        SalaryStructure.effective_from.desc().nullslast(),
        SalaryStructure.id.desc(),
    )
    rows = []
    seen: set[int] = set()
    for item in query.all():
        if latest_only and item.employee_id in seen:
            continue
        seen.add(item.employee_id)
        rows.append({
            "Employee Code": item.employee_code or "",
            "Employee Name": item.employee_name or "",
            "Employee ID": item.employee_id,
            "PF No.": _identifier(item.employee.pf_number) if item.employee else "",
            "ESI No.": _identifier(item.employee.esi_number) if item.employee else "",
            "UAN": _identifier(item.employee.uan) if item.employee else "",
            "Effective From": item.effective_from.isoformat() if item.effective_from else "",
            "Basic": item.basic or 0,
            "DA": item.da or 0,
            "HRA": item.hra or 0,
            "Conveyance": item.conveyance or 0,
            "Medical Allowance": item.medical_allowance or 0,
            "Special Allowance": item.special_allowance or 0,
            "Provident Fund": item.provident_fund or 0,
            "ESI": item.esi or 0,
            "Professional Tax": item.professional_tax or 0,
            "TDS": _structure_tds(item),
            "Professional Fees": item.professional_charges or 0,
            "Professional Fees TDS %": tds_settings(item)[1] or 0,
            "Other Earnings": _serialize_items(item.other_earnings),
            "Other Deductions": _serialize_items(item.other_deductions),
        })
    return rows


def _download_rows(rows: list[dict], filename: str, file_format: str = "csv"):
    if file_format == "xlsx":
        book = Workbook()
        sheet = book.active
        sheet.title = "Salary structures"
        sheet.append(SALARY_HEADERS)
        for row in rows:
            sheet.append([row.get(header, "") for header in SALARY_HEADERS])
        output = io.BytesIO()
        book.save(output)
        return Response(
            content=output.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
        )
    return to_csv(rows, f"{filename}.csv")


async def _read_upload(file: UploadFile) -> list[dict]:
    content = await file.read()
    name = (file.filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = book.active
        values = list(sheet.iter_rows(values_only=True))
        if not values:
            return []
        headers = [str(v).strip() if v is not None else "" for v in values[0]]
        return [
            dict(zip(headers, row))
            for row in values[1:]
            if any(v not in (None, "") for v in row)
        ]
    if name.endswith(".csv"):
        text = content.decode("utf-8-sig", errors="replace")
        return [
            row for row in csv.DictReader(io.StringIO(text))
            if any(v not in (None, "") for v in row.values())
        ]
    raise HTTPException(400, "Unsupported file type — upload a .csv or .xlsx file")


def _normalize_row(row: dict) -> dict:
    result = {}
    for key, value in row.items():
        canonical = COLUMN_ALIASES.get(_norm(key))
        if canonical and value is not None:
            result[canonical] = value
    return result


def _find_employee(db: Session, row: dict):
    code = str(row.get("employee_code") or "").strip()
    emp_id = str(row.get("employee_id") or "").strip()
    if code:
        employee = db.query(Employee).filter(Employee.employee_code.ilike(code)).first()
        if employee:
            return employee
        if code.isdigit():
            uid = str(int(code))
            employee = db.query(Employee).filter(Employee.device_user_id == uid).first()
            if employee:
                return employee
            employee = db.query(Employee).filter(Employee.employee_code == f"DEV-{uid}").first()
            if employee:
                return employee
    if emp_id.isdigit():
        return db.query(Employee).filter(Employee.id == int(emp_id)).first()
    return None


# Periods -------------------------------------------------------------------
@router.get("/periods", response_model=list[PayrollPeriodOut])
def list_periods(db: Session = Depends(get_db), _=Depends(require("payroll.view", "payslip.view"))):
    return db.query(PayrollPeriod).order_by(PayrollPeriod.year.desc(), PayrollPeriod.month.desc()).all()


@router.post("/periods", response_model=PayrollPeriodOut, status_code=201)
def create_period(payload: PayrollPeriodCreate, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    if db.query(PayrollPeriod).filter(PayrollPeriod.month == payload.month, PayrollPeriod.year == payload.year).first():
        raise HTTPException(400, "A payroll period already exists for this month")
    period = PayrollPeriod(**payload.model_dump())
    db.add(period)
    db.commit()
    db.refresh(period)
    return period


@router.post("/periods/from-month")
def create_period_from_month(month: int, year: int, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    if db.query(PayrollPeriod).filter(PayrollPeriod.month == month, PayrollPeriod.year == year).first():
        raise HTTPException(400, "A payroll period already exists for this month")
    start, end = month_bounds(year, month)
    period = PayrollPeriod(name=start.strftime("%B %Y"), month=month, year=year, start_date=start, end_date=end)
    db.add(period)
    db.commit()
    db.refresh(period)
    return period


@router.put("/periods/{period_id}", response_model=PayrollPeriodOut)
def update_period(period_id: int, payload: PayrollPeriodUpdate, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    period = db.query(PayrollPeriod).get(period_id)
    if not period:
        raise HTTPException(404, "Payroll period not found")
    if payload.status not in ("draft", "processed", "paid"):
        raise HTTPException(400, "Invalid status")
    period.status = payload.status
    db.commit()
    db.refresh(period)
    return period


# Salary structures ---------------------------------------------------------
@router.get("/structures", response_model=list[SalaryStructureOut])
def list_structures(
    employee_id: int | None = None,
    include_demo: bool = False,
    db: Session = Depends(get_db),
    _=Depends(require("payroll.view")),
):
    query = db.query(SalaryStructure).join(Employee)
    if employee_id:
        query = query.filter(SalaryStructure.employee_id == employee_id)
    if not include_demo:
        query = query.filter(Employee.employee_code.like("DEV-%"))
    return query.all()


@router.post("/structures", response_model=SalaryStructureOut, status_code=201)
def create_structure(payload: SalaryStructureCreate, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    existing = db.query(SalaryStructure).filter(
        SalaryStructure.employee_id == payload.employee_id,
        SalaryStructure.effective_from == payload.effective_from,
    ).first()
    if existing:
        raise HTTPException(400, "A salary structure already exists with this effective date")
    structure = SalaryStructure(**payload.model_dump())
    db.add(structure)
    db.commit()
    db.refresh(structure)
    return structure


@router.get("/structures/template")
def download_structure_template(
    format: str = "csv",
    _=Depends(require("payroll.view", "payroll.manage")),
):
    """Download an empty salary structure template."""
    rows = [{header: "" for header in SALARY_HEADERS}]
    return _download_rows(rows, "salary_structures_template", format)


@router.get("/structures/export")
def export_structures(
    format: str = "csv",
    include_demo: bool = False,
    latest_only: bool = True,
    db: Session = Depends(get_db),
    _=Depends(require("payroll.view", "payroll.manage")),
):
    """Export salary structures.

    By default each employee appears once, using their latest effective
    structure, so versioned structures do not produce duplicate rows.
    Pass ``latest_only=false`` to export the full history.
    """
    return _download_rows(
        _structure_rows(db, include_demo, latest_only), "salary_structures", format,
    )


@router.post("/structures/import")
async def import_structures(
    file: UploadFile = File(...),
    replace_existing: bool = Form(False),
    db: Session = Depends(get_db),
    _=Depends(require("payroll.manage")),
):
    """Upsert salary structures from CSV/XLSX. Rows are matched by employee code or device ID."""
    raw_rows = await _read_upload(file)
    removed = 0
    if replace_existing:
        live_ids = [
            emp.id for emp in db.query(Employee)
            .filter(Employee.employee_code.like("DEV-%")).all()
        ]
        if live_ids:
            removed = db.query(SalaryStructure).filter(
                SalaryStructure.employee_id.in_(live_ids)
            ).delete(synchronize_session=False)
        db.flush()

    created = 0
    updated = 0
    errors: list[str] = []
    # The session does not autoflush, so rows added earlier in this upload are
    # invisible to queries. Track them here so two rows for the same employee
    # and effective date update one structure instead of colliding on the
    # unique constraint.
    pending: dict[tuple[int, object], SalaryStructure | None] = {}

    def find_structure(employee_id: int, effective_from):
        key = (employee_id, effective_from)
        if key in pending:
            return pending[key]
        query = db.query(SalaryStructure).filter(
            SalaryStructure.employee_id == employee_id,
        )
        if effective_from is None:
            query = query.filter(SalaryStructure.effective_from.is_(None))
        else:
            query = query.filter(SalaryStructure.effective_from == effective_from)
        matches = query.order_by(SalaryStructure.id.desc()).all()
        if not matches:
            pending[key] = None
            return None
        # SQLite treats NULL dates as distinct, so older imports could leave
        # duplicate rows for one employee. Keep the latest and drop the extras.
        structure = matches[0]
        for duplicate in matches[1:]:
            db.delete(duplicate)
        pending[key] = structure
        return structure

    for index, raw in enumerate(raw_rows, start=2):
        row = _normalize_row(raw)
        try:
            employee = _find_employee(db, row)
            if not employee:
                raise ValueError(f"Employee not found for code '{row.get('employee_code') or row.get('employee_id') or ''}'")
            values = {field: _number(row.get(field)) for field in NUMERIC_FIELDS}
            values["other_earnings"] = _parse_items(row.get("other_earnings"))
            values["other_deductions"] = _parse_items(row.get("other_deductions"))
            # A professional-fee row carries its net salary in Professional
            # Fees; an explicit mode column can also switch it on.
            is_professional = _boolean(row.get("is_professional_fee")) or (
                values.get("professional_charges") or 0
            ) > 0
            values["is_professional_fee"] = is_professional
            if is_professional and not values.get("tds_percentage"):
                values["tds_percentage"] = 10
            if values.get("tds_percentage", 0) > 100:
                # A TDS amount landed in the percentage column.
                values["income_tax"] = values.get("income_tax") or values["tds_percentage"]
                values["tds_percentage"] = 10
            effective_from = _effective_date(row.get("effective_from"))

            existing = find_structure(employee.id, effective_from)
            if existing:
                for key, value in values.items():
                    setattr(existing, key, value)
                updated += 1
            else:
                structure = SalaryStructure(
                    employee_id=employee.id,
                    effective_from=effective_from,
                    **values,
                )
                db.add(structure)
                pending[(employee.id, effective_from)] = structure
                created += 1
            _apply_statutory_fields(employee, row)
        except (ValueError, TypeError) as exc:
            errors.append(f"Row {index}: {exc}")

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            400,
            "Could not import salary structures because the file contains "
            "conflicting employee/effective-date rows.",
        ) from exc
    return {
        "rows": len(raw_rows),
        "created": created,
        "updated": updated,
        "removed": removed,
        "errors": errors,
    }


@router.put("/structures/{structure_id}", response_model=SalaryStructureOut)
def update_structure(structure_id: int, payload: SalaryStructureUpdate, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    structure = db.query(SalaryStructure).get(structure_id)
    if not structure:
        raise HTTPException(404, "Salary structure not found")
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(structure, key, value)
    db.commit()
    db.refresh(structure)
    return structure


@router.delete("/structures/{structure_id}", status_code=204)
def delete_structure(structure_id: int, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    structure = db.query(SalaryStructure).get(structure_id)
    if not structure:
        raise HTTPException(404, "Salary structure not found")
    db.delete(structure)
    db.commit()


# Salary advances / loans ---------------------------------------------------
@router.get("/advances", response_model=list[SalaryAdvanceOut])
def list_advances(
    employee_id: int | None = None,
    active_only: bool = False,
    db: Session = Depends(get_db),
    _=Depends(require("payroll.view", "payroll.manage")),
):
    query = db.query(SalaryAdvance).options(
        selectinload(SalaryAdvance.repayments),
        selectinload(SalaryAdvance.employee),
    )
    if employee_id:
        query = query.filter(SalaryAdvance.employee_id == employee_id)
    if active_only:
        query = query.filter(SalaryAdvance.is_active.is_(True))
    return query.order_by(SalaryAdvance.is_active.desc(), SalaryAdvance.id.desc()).all()


@router.post("/advances", response_model=SalaryAdvanceOut, status_code=201)
def create_advance(
    payload: SalaryAdvanceCreate,
    db: Session = Depends(get_db),
    _=Depends(require("payroll.manage")),
):
    employee = db.query(Employee).get(payload.employee_id)
    if not employee:
        raise HTTPException(404, "Employee not found")
    principal = round2(payload.principal_amount or 0)
    if principal <= 0:
        raise HTTPException(400, "Advance amount must be greater than 0")
    opening = round2(payload.opening_recovered or 0)
    if opening < 0:
        raise HTTPException(400, "Already recovered amount cannot be negative")
    if opening > principal:
        raise HTTPException(400, "Already recovered amount cannot exceed the total advance amount")
    remaining = round2(principal - opening)
    default_installment = remaining if remaining > 0 else principal
    installment = round2(
        payload.monthly_installment if payload.monthly_installment is not None else default_installment
    )
    if installment <= 0:
        raise HTTPException(400, "Monthly deduction must be greater than 0")
    advance = SalaryAdvance(
        employee_id=employee.id,
        title=(payload.title or "").strip() or "Salary Advance",
        principal_amount=principal,
        monthly_installment=installment,
        opening_recovered=opening,
        start_date=payload.start_date,
        notes=(payload.notes or "").strip() or None,
        is_active=True,
    )
    db.add(advance)
    db.commit()
    db.refresh(advance)
    return advance


@router.put("/advances/{advance_id}", response_model=SalaryAdvanceOut)
def update_advance(
    advance_id: int,
    payload: SalaryAdvanceUpdate,
    db: Session = Depends(get_db),
    _=Depends(require("payroll.manage")),
):
    advance = db.query(SalaryAdvance).options(
        selectinload(SalaryAdvance.repayments),
    ).filter(SalaryAdvance.id == advance_id).first()
    if not advance:
        raise HTTPException(404, "Salary advance not found")
    data = payload.model_dump(exclude_unset=True)
    if "title" in data:
        data["title"] = (data["title"] or "").strip() or "Salary Advance"
    if "notes" in data:
        data["notes"] = (data["notes"] or "").strip() or None
    if "principal_amount" in data:
        principal = round2(data["principal_amount"] or 0)
        if principal <= 0:
            raise HTTPException(400, "Advance amount must be greater than 0")
        data["principal_amount"] = principal
    if "opening_recovered" in data:
        opening = round2(data["opening_recovered"] or 0)
        if opening < 0:
            raise HTTPException(400, "Already recovered amount cannot be negative")
        data["opening_recovered"] = opening
    effective_principal = round2(data.get("principal_amount", advance.principal_amount) or 0)
    effective_opening = round2(data.get("opening_recovered", advance.opening_recovered) or 0)
    total_repaid = round2(effective_opening + advance.payroll_recovered)
    if effective_principal < total_repaid:
        raise HTTPException(
            400,
            f"Advance amount cannot be less than the amount already recovered ({total_repaid:g})",
        )
    if effective_opening > round2(effective_principal - advance.payroll_recovered):
        raise HTTPException(
            400,
            "Already recovered amount cannot exceed the remaining principal after payroll recoveries "
            f"({max(0.0, round2(effective_principal - advance.payroll_recovered)):g})",
        )
    if "monthly_installment" in data:
        installment = round2(data["monthly_installment"] or 0)
        if installment <= 0:
            raise HTTPException(400, "Monthly deduction must be greater than 0")
        data["monthly_installment"] = installment
    for key, value in data.items():
        setattr(advance, key, value)
    db.commit()
    db.refresh(advance)
    return advance


@router.delete("/advances/{advance_id}", status_code=204)
def delete_advance(
    advance_id: int,
    db: Session = Depends(get_db),
    _=Depends(require("payroll.manage")),
):
    advance = db.query(SalaryAdvance).options(
        selectinload(SalaryAdvance.repayments),
    ).filter(SalaryAdvance.id == advance_id).first()
    if not advance:
        raise HTTPException(404, "Salary advance not found")
    if advance.repayments:
        raise HTTPException(
            400,
            "This advance already has payroll recoveries. Mark it inactive instead of deleting.",
        )
    db.delete(advance)
    db.commit()


# Processing & slips --------------------------------------------------------
@router.post("/process")
def process(payload: ProcessPayrollRequest, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    period = db.query(PayrollPeriod).get(payload.period_id)
    if not period:
        raise HTTPException(404, "Payroll period not found")
    if period.status == "paid":
        raise HTTPException(400, "This period has already been marked as paid")
    try:
        return process_payroll(
            db, period,
            scope=payload.scope,
            replace_existing=payload.replace_existing,
            skip_missing=payload.skip_missing,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/recompute")
def recompute(payload: RecomputePayrollRequest, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    """Recalculate a period's slips, adding newly added employees with structures.

    Existing slips (including ones already marked paid) are kept and refreshed;
    only employees with salary structures are processed.
    """
    period = db.query(PayrollPeriod).get(payload.period_id)
    if not period:
        raise HTTPException(404, "Payroll period not found")
    if period.status == "paid":
        raise HTTPException(400, "This period has already been marked as paid")
    try:
        return process_payroll(
            db, period,
            scope="device", replace_existing=False, skip_missing=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/payslips", response_model=list[PayslipOut])
def list_payslips(
    period_id: int | None = None,
    employee_id: int | None = None,
    include_demo: bool = False,
    db: Session = Depends(get_db),
    user=Depends(require("payslip.view", "payroll.view")),
):
    query = db.query(Payslip).join(Employee)
    scoped = payroll_scoped_employee_id(user)
    if scoped:
        # Self-service users must still see their own slip, even if demo.
        query = query.filter(Payslip.employee_id == scoped)
    else:
        if not include_demo:
            query = query.filter(Employee.employee_code.like("DEV-%"))
        if employee_id:
            query = query.filter(Payslip.employee_id == employee_id)
    if period_id:
        query = query.filter(Payslip.period_id == period_id)
    return query.order_by(Payslip.generated_at.desc()).all()


@router.post("/payslips/download-zip")
def download_payslips_zip(
    payload: PayslipDownloadRequest,
    db: Session = Depends(get_db),
    user=Depends(require("payslip.view", "payroll.view")),
):
    """Download selected months' salary slips as one ZIP.

    Employee-linked accounts are always limited to their own slips, regardless
    of the periods or include_demo values supplied by the caller.
    """
    query = db.query(Payslip).join(Employee)
    scoped = payroll_scoped_employee_id(user)
    if scoped:
        query = query.filter(Payslip.employee_id == scoped)
    elif not payload.include_demo:
        query = query.filter(Employee.employee_code.like("DEV-%"))

    if payload.period_ids:
        query = query.filter(Payslip.period_id.in_(payload.period_ids))

    slips = query.order_by(Payslip.period_id, Employee.employee_code).all()
    if not slips:
        raise HTTPException(404, "No salary slips found for the selected periods")

    def safe(value) -> str:
        return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._") or "unknown"

    buffer = io.BytesIO()
    added = 0
    skipped: list[str] = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for slip in slips:
            if not slip.pdf_filename:
                skipped.append(f"slip {slip.id}: no PDF")
                continue
            path = os.path.join(settings.PDF_DIR, slip.pdf_filename)
            if not os.path.isfile(path):
                skipped.append(f"slip {slip.id}: PDF missing")
                continue
            folder = safe(slip.period_name or f"period_{slip.period_id}")
            code = safe(slip.employee_code or f"emp_{slip.employee_id}")
            filename = f"{code}_{slip.id}.pdf"
            archive.write(path, arcname=f"{folder}/{filename}")
            added += 1

    if not added:
        detail = "No salary slip PDFs are available for download"
        if skipped:
            detail += f" ({', '.join(skipped[:5])})"
        raise HTTPException(404, detail)

    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="salary_slips.zip"',
            "X-Skipped-Slips": str(len(skipped)),
        },
    )


@router.get("/payslips/{payslip_id}/pdf")
def download_payslip(
    payslip_id: int,
    db: Session = Depends(get_db),
    user=Depends(require("payslip.pdf", "payroll.view")),
):
    payslip = db.query(Payslip).get(payslip_id)
    if not payslip:
        raise HTTPException(404, "Salary slip not found")
    scoped = payroll_scoped_employee_id(user)
    if scoped and payslip.employee_id != scoped:
        raise HTTPException(403, "Not allowed")
    if not payslip.pdf_filename or not os.path.exists(os.path.join(settings.PDF_DIR, payslip.pdf_filename)):
        raise HTTPException(404, "PDF is not available for this slip")
    return FileResponse(
        os.path.join(settings.PDF_DIR, payslip.pdf_filename),
        media_type="application/pdf",
        filename=payslip.pdf_filename,
    )


@router.post("/payslips/{payslip_id}/mark-paid", response_model=PayslipOut)
def mark_paid(payslip_id: int, db: Session = Depends(get_db), _=Depends(require("payroll.manage"))):
    payslip = db.query(Payslip).get(payslip_id)
    if not payslip:
        raise HTTPException(404, "Salary slip not found")
    payslip.status = "paid"
    db.commit()
    db.refresh(payslip)
    return payslip
