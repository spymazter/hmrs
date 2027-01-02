import calendar
import csv
import io
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from openpyxl import Workbook
from sqlalchemy.orm import Session

from app.auth import can, get_current_user, hash_password, require
from app.config import settings
from app.database import get_db
from app.models import Employee, Role, User
from app.schemas import (
    EmployeeCreate, EmployeeListOut, EmployeeOut, EmployeeSelfUpdate, EmployeeUpdate,
)
from app.services.identity import IdentifierConflict

router = APIRouter(prefix="/api/employees", tags=["Employees"])

EMPLOYEE_EXPORT_HEADERS = [
    "ID", "Employee Code", "Device UID", "First Name", "Last Name", "Full Name",
    "Email", "Phone", "Alternate Phone", "Date of Birth", "Gender", "Blood Group",
    "Emergency Contact Name", "Emergency Contact Phone", "Emergency Contact Relationship",
    "Address", "Date of Joining", "Status", "Department", "Designation", "Shift",
    "Shift Group", "Location", "Reporting Manager", "Created At",
    "Nominee Name", "Nominee Relationship",
    "Employment Type", "Contract End Date", "Contract Leave Days",
    "Biometric Exempt", "Biometric Exception Note", "Category",
]


def _export_value(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return value


def _employee_export_row(employee: Employee) -> dict:
    values = [
        employee.id, employee.employee_code, employee.device_user_id,
        employee.first_name, employee.last_name, employee.full_name,
        employee.email, employee.phone, employee.alternate_phone,
        employee.date_of_birth, employee.gender, employee.blood_group,
        employee.emergency_contact_name, employee.emergency_contact_phone,
        employee.emergency_contact_relationship, employee.address,
        employee.date_of_joining, employee.status,
        employee.department.name if employee.department else None,
        employee.designation.name if employee.designation else None,
        employee.shift.name if employee.shift else None,
        employee.shift_group.name if employee.shift_group else None,
        employee.location.label if employee.location else None,
        employee.manager.full_name if employee.manager else None,
        employee.created_at,
        employee.nominee_name,
        employee.nominee_relationship,
        employee.employment_type or "Permanent",
        employee.contract_end_date,
        employee.contract_leave_days,
        "Yes" if employee.biometric_exempt else "No",
        employee.biometric_exempt_note,
        employee.staff_category or "Employee",
    ]
    return {
        header: _export_value(value)
        for header, value in zip(EMPLOYEE_EXPORT_HEADERS, values)
    }


def _filtered_employees(db: Session, search: str = "", department_id: int | None = None,
                        status: str | None = None):
    query = db.query(Employee)
    if search:
        like = f"%{search}%"
        query = query.filter(
            (Employee.first_name.ilike(like))
            | (Employee.last_name.ilike(like))
            | (Employee.employee_code.ilike(like))
            | (Employee.email.ilike(like))
        )
    if department_id:
        query = query.filter(Employee.department_id == department_id)
    if status:
        query = query.filter(Employee.status == status)
    return query


def _employee_export_response(rows: list[dict], file_format: str):
    filename = f"employees_{date.today().isoformat()}"
    if file_format == "csv":
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=EMPLOYEE_EXPORT_HEADERS)
        writer.writeheader()
        writer.writerows(rows)
        return Response(
            content=output.getvalue().encode("utf-8-sig"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}.csv"',
                "X-Total-Count": str(len(rows)),
            },
        )

    book = Workbook()
    sheet = book.active
    sheet.title = "Employees"
    sheet.append(EMPLOYEE_EXPORT_HEADERS)
    for row in rows:
        sheet.append([row[header] for header in EMPLOYEE_EXPORT_HEADERS])
    output = io.BytesIO()
    book.save(output)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}.xlsx"',
            "X-Total-Count": str(len(rows)),
        },
    )


@router.get("/me", response_model=EmployeeOut)
def my_profile(user: User = Depends(require("self.portal", "employee.view"))):
    if not user.employee_id:
        raise HTTPException(404, "No employee profile is linked to this account")
    return user.employee


@router.put("/me", response_model=EmployeeOut)
def update_my_profile(
    payload: EmployeeSelfUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("self.portal", "employee.view")),
):
    """Update only personal details for the logged-in employee.

    Username, employee code, status, device UID, department, designation,
    shift and manager are intentionally not accepted here. Date of birth may
    be entered or corrected at any time; an empty value leaves it unchanged.
    """
    if not user.employee_id:
        raise HTTPException(404, "No employee profile is linked to this account")
    employee = db.query(Employee).get(user.employee_id)
    if not employee:
        raise HTTPException(404, "Employee profile not found")

    data = payload.model_dump(exclude_unset=True)
    if "date_of_birth" in data and data["date_of_birth"] in (None, ""):
        data.pop("date_of_birth")
    for key, value in data.items():
        setattr(employee, key, value.strip() if isinstance(value, str) else value)

    if "first_name" in data or "last_name" in data:
        user.full_name = f"{employee.first_name} {employee.last_name}".strip()

    db.commit()
    db.refresh(employee)
    return employee


EMPLOYEE_SENSITIVE_FIELDS = (
    "ctc", "probation_months", "confirmation_date", "father_or_spouse_name",
    "pan_number", "aadhaar_number", "pf_number", "esi_number", "uan",
    "bank_name", "bank_account", "bank_ifsc",
)


def _can_view_sensitive_employee_fields(user: User) -> bool:
    """Salary/statutory/bank fields are limited to HR-letter administrators."""
    return can(user, "letter.manage") or can(user, "employee.edit")


def _serialize_employee(employee: Employee, include_sensitive: bool) -> dict:
    data = EmployeeOut.model_validate(employee).model_dump()
    if not include_sensitive:
        for field in EMPLOYEE_SENSITIVE_FIELDS:
            data[field] = None
    return data


@router.get("", response_model=EmployeeListOut)
def list_employees(
    search: str = "",
    department_id: int | None = None,
    status: str | None = None,
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    user: User = Depends(require("employee.view")),
):
    query = _filtered_employees(db, search, department_id, status)
    total = query.count()
    items = query.order_by(Employee.employee_code).offset(skip).limit(min(limit, 500)).all()
    can_view_sensitive = _can_view_sensitive_employee_fields(user)
    own_id = user.employee_id
    return {
        "items": [
            _serialize_employee(item, can_view_sensitive or item.id == own_id)
            for item in items
        ],
        "total": total,
    }


@router.get("/export")
def export_employees(
    search: str = "",
    department_id: int | None = None,
    status: str | None = None,
    file_format: str = Query("xlsx", alias="format", pattern="^(xlsx|csv)$"),
    db: Session = Depends(get_db),
    _user: User = Depends(require("report.export")),
):
    """Download every employee matching the current Employee-page filters."""
    employees = _filtered_employees(db, search, department_id, status).order_by(Employee.employee_code).all()
    rows = [_employee_export_row(employee) for employee in employees]
    return _employee_export_response(rows, file_format)


def _birthday_in_year(dob: date, year: int) -> date:
    """Next birthday occurrence, handling 29 February in non-leap years."""
    if dob.month == 2 and dob.day == 29 and not calendar.isleap(year):
        return date(year, 2, 28)
    return date(year, dob.month, dob.day)


@router.get("/birthdays")
def birthday_portal(
    db: Session = Depends(get_db),
    _=Depends(require("employee.view")),
):
    """Upcoming birthdays for the current week and month, from employee DOBs."""
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    month_end = next_month - timedelta(days=1)

    employees = (
        db.query(Employee)
        .filter(Employee.status == "active", Employee.date_of_birth.isnot(None))
        .order_by(Employee.employee_code)
        .all()
    )

    def item(employee: Employee, when: date) -> dict:
        return {
            "employee_id": employee.id,
            "employee_code": employee.employee_code,
            "name": employee.full_name,
            "date_of_birth": employee.date_of_birth.isoformat(),
            "birthday": when.isoformat(),
            "days_away": (when - today).days,
            "department": employee.department_name or "",
            "designation": employee.designation_name or "",
        }

    today_items: list[dict] = []
    week_items: list[dict] = []
    month_items: list[dict] = []
    for employee in employees:
        for occurrence in (
            _birthday_in_year(employee.date_of_birth, today.year),
            _birthday_in_year(employee.date_of_birth, today.year + 1),
        ):
            if occurrence == today:
                today_items.append(item(employee, occurrence))
            if week_start <= occurrence <= week_end and occurrence >= today:
                week_items.append(item(employee, occurrence))
            if month_start <= occurrence <= month_end and occurrence >= today:
                month_items.append(item(employee, occurrence))

    order = lambda rows: sorted(rows, key=lambda row: (row["birthday"], row["name"].casefold()))
    return {
        "date": today.isoformat(),
        "week": {"start": week_start.isoformat(), "end": week_end.isoformat(), "items": order(week_items)},
        "month": {"start": month_start.isoformat(), "end": month_end.isoformat(), "items": order(month_items)},
        "today": order(today_items),
    }


def _normalize_category(value):
    category = str(value or "Employee").strip().title()
    if category not in ("Employee", "Consultant"):
        raise HTTPException(400, "Staff category must be Employee or Consultant")
    return category


def _normalize_employment(employment_type, contract_end_date):
    value = str(employment_type or "Permanent").strip().title()
    if value not in ("Permanent", "Contract"):
        raise HTTPException(400, "Employment type must be Permanent or Contract")
    if value == "Contract" and not contract_end_date:
        raise HTTPException(400, "Contract end date is required for contract employees")
    return value, contract_end_date


@router.post("", response_model=EmployeeOut, status_code=201)
def create_employee(payload: EmployeeCreate, db: Session = Depends(get_db), _=Depends(require("employee.create"))):
    data = payload.model_dump(exclude={"create_login", "login_password"})
    data["employment_type"], data["contract_end_date"] = _normalize_employment(
        data.get("employment_type"), data.get("contract_end_date"),
    )
    data["staff_category"] = _normalize_category(data.get("staff_category"))
    if db.query(Employee).filter(Employee.employee_code == data["employee_code"]).first():
        raise HTTPException(400, "Employee code already exists")
    if data.get("device_user_id") and db.query(Employee).filter(Employee.device_user_id == data["device_user_id"]).first():
        raise HTTPException(400, "Device user ID is already assigned")
    employee = Employee(**data)
    try:
        db.add(employee)
        db.flush()

        if payload.create_login:
            if db.query(User).filter(User.username == data["employee_code"]).first():
                raise HTTPException(400, "A login with this username already exists")
            employee_role = db.query(Role).filter(Role.name == "Employee").first()
            login = User(
                username=data["employee_code"],
                email=data.get("email"),
                full_name=employee.full_name,
                password_hash=hash_password(payload.login_password or "emp123"),
                employee_id=employee.id,
                roles=[employee_role] if employee_role else [],
                must_change_password=settings.FORCE_NEW_USER_PASSWORD_RESET,
                profile_completed=not settings.FORCE_NEW_USER_PASSWORD_RESET,
            )
            db.add(login)
        db.commit()
    except IdentifierConflict as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    db.refresh(employee)
    return employee


@router.get("/{employee_id}", response_model=EmployeeOut)
def get_employee(employee_id: int, db: Session = Depends(get_db), user: User = Depends(require("employee.view", "self.portal"))):
    employee = db.query(Employee).get(employee_id)
    if not employee:
        raise HTTPException(404, "Employee not found")
    if not can(user, "employee.view") and user.employee_id != employee_id:
        raise HTTPException(403, "You can only view your own profile")
    include_sensitive = (
        user.employee_id == employee.id
        or _can_view_sensitive_employee_fields(user)
    )
    return _serialize_employee(employee, include_sensitive)


@router.put("/{employee_id}", response_model=EmployeeOut)
def update_employee(
    employee_id: int, payload: EmployeeUpdate, db: Session = Depends(get_db),
    _=Depends(require("employee.edit")),
):
    employee = db.query(Employee).get(employee_id)
    if not employee:
        raise HTTPException(404, "Employee not found")
    changes = payload.model_dump(exclude_unset=True)
    if "employment_type" in changes or "contract_end_date" in changes:
        next_type, next_end = _normalize_employment(
            changes.get("employment_type", employee.employment_type),
            changes.get("contract_end_date", employee.contract_end_date),
        )
        changes["employment_type"] = next_type
        changes["contract_end_date"] = next_end
    if "staff_category" in changes:
        changes["staff_category"] = _normalize_category(changes["staff_category"])
    for key, value in changes.items():
        setattr(employee, key, value)
    try:
        db.commit()
    except IdentifierConflict as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    db.refresh(employee)
    return employee


@router.delete("/{employee_id}", status_code=204)
def delete_employee(employee_id: int, db: Session = Depends(get_db), _=Depends(require("employee.delete"))):
    employee = db.query(Employee).get(employee_id)
    if not employee:
        raise HTTPException(404, "Employee not found")
    db.delete(employee)
    db.commit()
