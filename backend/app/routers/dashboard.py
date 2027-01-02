import re
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session, joinedload

from app.auth import get_current_user, is_admin, require, scoped_employee_id
from app.database import get_db
from app.models import AttendanceRecord, Employee, PayrollPeriod, Payslip, User
from app.rbac import assigned_role_names
from app.services.circulars import query_for_user, serialize as serialize_circular

router = APIRouter(prefix="/api/dashboard", tags=["Dashboard"])

HEADCOUNT_ROLES = {"super manager", "super admin", "superadmin"}
NN_PLACEHOLDER_RE = re.compile(r"^NN-\d+$", re.IGNORECASE)


def _has_employee_name(employee: Employee) -> bool:
    """True when an employee has a real name rather than only an unmapped ID."""
    name = (employee.full_name or "").strip()
    code = (employee.employee_code or "").strip()
    if not name or name == code:
        return False
    return not NN_PLACEHOLDER_RE.match(name)


def can_view_department_headcount(user: User) -> bool:
    """Department LED headcount is restricted to Admin and Super Manager logins."""
    return bool(user) and (is_admin(user) or bool(HEADCOUNT_ROLES & assigned_role_names(user)))


@router.get("/department-headcount")
def department_headcount(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Department-wise staff available today (Admin and Super Manager only)."""
    if not can_view_department_headcount(user):
        raise HTTPException(403, "Department headcount is available only to Admin and Super Manager logins")

    today = date.today()
    employees = (
        db.query(Employee)
        .options(joinedload(Employee.department), joinedload(Employee.designation))
        .filter(Employee.status == "active")
        .all()
    )
    # Student designations are training records, not staff capacity.
    employees = [
        employee for employee in employees
        if not (
            employee.designation
            and (employee.designation.name or "").strip().casefold() == "student"
        )
        and not employee.biometric_exempt
    ]
    records_by_employee = {}
    if employees:
        records = (
            db.query(AttendanceRecord)
            .filter(
                AttendanceRecord.record_date == today,
                AttendanceRecord.employee_id.in_([employee.id for employee in employees]),
            )
            .all()
        )
        records_by_employee = {record.employee_id: record for record in records}

    groups: dict[int, dict] = {}
    for employee in employees:
        department_id = employee.department_id or 0
        department_name = employee.department.name if employee.department else "Unassigned"
        row = groups.setdefault(department_id, {
            "department_id": employee.department_id,
            "department": department_name,
            "total": 0,
            "available": 0,
            "present": 0,
            "half_day": 0,
            "on_leave": 0,
            "absent": 0,
            "not_marked": 0,
            "available_staff": [],
            "not_available_staff": [],
            "hidden_not_available": 0,
        })
        row["total"] += 1
        record = records_by_employee.get(employee.id)
        status = record.status if record else "not_marked"
        person = {
            "employee_code": employee.employee_code,
            "employee_name": employee.full_name,
            "department": department_name,
            "status": status,
        }
        if status in ("present", "half_day"):
            row["available"] += 1
            row[status] += 1
            row["available_staff"].append(person)
        else:
            if status == "leave":
                row["on_leave"] += 1
            elif status == "absent":
                row["absent"] += 1
            else:
                row["not_marked"] += 1
            if _has_employee_name(employee):
                row["not_available_staff"].append(person)
            else:
                row["hidden_not_available"] += 1

    departments = []
    for row in groups.values():
        row["capacity_percent"] = round(row["available"] * 100 / row["total"], 1) if row["total"] else 0.0
        for key in ("available_staff", "not_available_staff"):
            row[key].sort(key=lambda person: (
                str(person["employee_name"] or "").casefold(),
                str(person["employee_code"] or "").casefold(),
            ))
        departments.append(row)
    departments.sort(key=lambda row: (row["department_id"] == 0, str(row["department"]).casefold()))

    totals = {
        "total": sum(row["total"] for row in departments),
        "available": sum(row["available"] for row in departments),
        "present": sum(row["present"] for row in departments),
        "half_day": sum(row["half_day"] for row in departments),
        "on_leave": sum(row["on_leave"] for row in departments),
        "absent": sum(row["absent"] for row in departments),
        "not_marked": sum(row["not_marked"] for row in departments),
        "hidden_not_available": sum(row["hidden_not_available"] for row in departments),
        "available_staff": sorted(
            [person for row in departments for person in row["available_staff"]],
            key=lambda person: (
                str(person["employee_name"] or "").casefold(),
                str(person["employee_code"] or "").casefold(),
            ),
        ),
        "not_available_staff": sorted(
            [person for row in departments for person in row["not_available_staff"]],
            key=lambda person: (
                str(person["employee_name"] or "").casefold(),
                str(person["employee_code"] or "").casefold(),
            ),
        ),
    }
    totals["capacity_percent"] = round(totals["available"] * 100 / totals["total"], 1) if totals["total"] else 0.0
    return {
        "date": today.isoformat(),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "totals": totals,
        "departments": departments,
    }


@router.get("/summary")
def summary(db: Session = Depends(get_db), user: User = Depends(require("dashboard.view", "self.portal"))):
    today = date.today()
    scoped = scoped_employee_id(user)

    emp_query = db.query(Employee).filter(Employee.status == "active")
    if scoped:
        emp_query = emp_query.filter(Employee.id == scoped)

    today_query = db.query(AttendanceRecord).filter(AttendanceRecord.record_date == today)
    if scoped:
        today_query = today_query.filter(AttendanceRecord.employee_id == scoped)
    today_records = today_query.all()

    start = today - timedelta(days=6)
    trend_query = db.query(AttendanceRecord).filter(
        AttendanceRecord.record_date >= start, AttendanceRecord.record_date <= today
    )
    if scoped:
        trend_query = trend_query.filter(AttendanceRecord.employee_id == scoped)
    trend_records = trend_query.all()
    trend = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        day_records = [r for r in trend_records if r.record_date == day]
        trend.append({
            "date": day.isoformat(),
            "label": day.strftime("%a"),
            "present": sum(1 for r in day_records if r.status in ("present", "half_day")),
            "absent": sum(1 for r in day_records if r.status == "absent"),
        })

    pending = db.query(Payslip).filter(Payslip.status == "generated").count()
    if scoped:
        pending = db.query(Payslip).filter(Payslip.status == "generated", Payslip.employee_id == scoped).count()

    return {
        "total_employees": emp_query.count(),
        "present_today": sum(1 for r in today_records if r.status in ("present", "half_day")),
        "absent_today": sum(1 for r in today_records if r.status == "absent"),
        "late_today": sum(1 for r in today_records if r.late_minutes > 0),
        "on_leave_today": sum(1 for r in today_records if r.status == "leave"),
        "avg_hours_week": round(
            sum(r.total_hours or 0 for r in trend_records) / max(1, len([r for r in trend_records if r.total_hours])), 2
        ),
        "pending_payslips": pending,
        "open_payroll_periods": db.query(PayrollPeriod).filter(PayrollPeriod.status != "paid").count(),
        "circulars": [serialize_circular(db, notice, user) for notice in query_for_user(db, user)],
        "trend": trend,
    }
