"""Leave workflow, yearly quotas and HR verification helpers.

The workflow is deliberately additive: old ``approved`` / ``rejected`` rows keep
their meaning, while new requests move through manager approval, HR verification
and admin final approval.
"""

from calendar import monthrange
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.auth import can, is_admin
from app.models import (
    AuditLog, Department, Employee, LeaveQuota, LeaveRequest, LeaveType,
    PunchLog, RestrictedHoliday, User,
)

FINAL_STATUSES = {"approved"}
ACTIVE_STATUSES = {"pending", "manager_approved", "verified"}
DECIDED_STATUSES = {"approved", "rejected"}

CODE_BY_NAME = {
    "casual leave": "CL",
    "sick leave": "SL",
    "earned leave": "EL",
    "annual leave": "EL",
    "restricted holiday": "RH",
    "loss of pay": "LOP",
    "unpaid leave": "LOP",
    "leave without pay": "LOP",
    "lwp": "LOP",
}


def code_for(leave_type: LeaveType | None) -> str:
    if not leave_type:
        return ""
    if leave_type.code:
        return str(leave_type.code).strip().upper()
    return CODE_BY_NAME.get((leave_type.name or "").strip().casefold(), "")


def is_final_approved(leave: LeaveRequest) -> bool:
    return leave.status in FINAL_STATUSES


def is_final_decided(leave: LeaveRequest) -> bool:
    """True once a Super Manager / Admin has made the locked final decision."""
    return leave.final_decided_at is not None or leave.status == "approved"


def is_active(leave: LeaveRequest) -> bool:
    return leave.status in ACTIVE_STATUSES


def date_span(leave: LeaveRequest) -> list[date]:
    days = []
    current = leave.from_date
    while current <= leave.to_date:
        days.append(current)
        current += timedelta(days=1)
    return days


def _add_months(value: date, months: int) -> date:
    """Return the same calendar day shifted by whole months (day clamped)."""
    index = (value.year * 12 + value.month - 1) + months
    year, month_index = divmod(index, 12)
    month = month_index + 1
    day = min(value.day, monthrange(year, month)[1])
    return date(year, month, day)


def _monthly_cl_credits(employee: Employee, year: int, reference_date: date) -> int:
    """Count monthly CL credits earned within *year* up to *reference_date*.

    CL starts after the first completed month of service and credits another
    day on each monthly anniversary after that.
    """
    doj = employee.date_of_joining
    if not doj:
        return 0
    cutoff = min(reference_date, date(year, 12, 31))
    if cutoff < date(year, 1, 1):
        return 0
    first_month = max(1, (year - doj.year) * 12 - (doj.month - 1))
    credits = 0
    for step in range(first_month, first_month + 15):
        anniversary = _add_months(doj, step)
        if anniversary.year < year:
            continue
        if anniversary.year > year:
            break
        if anniversary <= cutoff:
            credits += 1
    return credits


def effective_quota_for(
    db: Session, employee: Employee, leave_type: LeaveType, year: int,
    reference_date: date | None = None,
) -> tuple[float, str]:
    """Quota after new-employee service rules for the given date."""
    code = code_for(leave_type)
    if code == "LOP":
        return 0.0, "unlimited"
    # Contract employees use one annual leave bucket (stored as EL) with
    # no carry-over; their CL/RH entitlements are disabled.
    contract_days = int(employee.contract_leave_days or 0) if employee else 0
    if employee and employee.employment_type == "Contract" and contract_days > 0:
        if code == "EL":
            return float(contract_days), "contract"
        if code in ("CL", "RH"):
            return 0.0, "contract"
    base_quota, source = quota_for(db, employee, leave_type, year)
    doj = employee.date_of_joining if employee else None
    ref = reference_date or date.today()
    if not doj:
        return base_quota, source
    one_year = _add_months(doj, 12)
    if ref >= one_year:
        # Employees who have completed one year get the full annual quota
        # immediately (CL is still capped at 12 per year).
        if code == "CL":
            return min(base_quota, 12.0), source
        return base_quota, source
    if code == "EL":
        return 0.0, source
    if code == "RH":
        if ref < _add_months(doj, 6):
            return 0.0, source
        return base_quota, source
    if code == "CL":
        earned = float(_monthly_cl_credits(employee, year, ref))
        if base_quota > 0:
            base_quota = min(base_quota, earned)
    return base_quota, source


def leave_type_by_code(db: Session, code: str) -> LeaveType | None:
    upper = code.strip().upper()
    row = db.query(LeaveType).filter(LeaveType.code == upper).first()
    if row:
        return row
    for item in db.query(LeaveType).all():
        if code_for(item) == upper:
            return item
    return None


def quota_for(
    db: Session, employee: Employee, leave_type: LeaveType, year: int
) -> tuple[float, str]:
    """Return the effective quota and its source (employee / global / default)."""
    if employee and employee.id:
        row = (
            db.query(LeaveQuota)
            .filter(
                LeaveQuota.scope == "employee",
                LeaveQuota.scope_value == str(employee.id),
                LeaveQuota.leave_type_id == leave_type.id,
                LeaveQuota.year == year,
            )
            .first()
        )
        if row:
            return float(row.days or 0), "employee"

    row = (
        db.query(LeaveQuota)
        .filter(
            LeaveQuota.scope == "global",
            LeaveQuota.scope_value == "ALL",
            LeaveQuota.leave_type_id == leave_type.id,
            LeaveQuota.year == year,
        )
        .first()
    )
    if row:
        return float(row.days or 0), "global"
    return float(leave_type.max_days_per_year or 0), "default"


def _count_days(
    db: Session,
    employee_id: int,
    leave_type_id: int,
    year: int,
    statuses: set[str],
    exclude_id: int | None = None,
) -> float:
    rows = (
        db.query(LeaveRequest)
        .filter(
            LeaveRequest.employee_id == employee_id,
            LeaveRequest.leave_type_id == leave_type_id,
            LeaveRequest.status.in_(statuses),
            LeaveRequest.from_date <= date(year, 12, 31),
            LeaveRequest.to_date >= date(year, 1, 1),
        )
        .all()
    )
    days: set[date] = set()
    for leave in rows:
        if exclude_id and leave.id == exclude_id:
            continue
        for day in date_span(leave):
            if day.year == year:
                days.add(day)
    return float(len(days))


def leave_balances(
    db: Session, employee: Employee, year: int, leave_type_id: int | None = None,
    reference_date: date | None = None,
) -> list[dict]:
    query = db.query(LeaveType).filter(LeaveType.is_active.is_(True))
    if leave_type_id:
        query = query.filter(LeaveType.id == leave_type_id)
    today = date.today()
    if reference_date is not None:
        ref = reference_date
    elif year < today.year:
        ref = date(year, 12, 31)
    elif year == today.year:
        ref = today
    else:
        ref = date(year, 1, 1)
    rows = []
    for leave_type in query.order_by(LeaveType.name).all():
        quota, source = effective_quota_for(db, employee, leave_type, year, ref)
        used = _count_days(db, employee.id, leave_type.id, year, FINAL_STATUSES)
        pending = _count_days(db, employee.id, leave_type.id, year, ACTIVE_STATUSES)
        code = code_for(leave_type)
        unlimited = code == "LOP" or source == "unlimited"
        if unlimited:
            quota = 0.0
            remaining = 0.0
            source = "unlimited"
        else:
            remaining = max(0.0, quota - used - pending)
        rows.append({
            "employee_id": employee.id,
            "employee_code": employee.employee_code,
            "employee_name": employee.full_name,
            "year": year,
            "leave_type_id": leave_type.id,
            "leave_type_name": leave_type.name,
            "leave_type_code": code,
            "is_paid": bool(leave_type.is_paid),
            "quota": quota,
            "used": used,
            "pending": pending,
            "remaining": remaining,
            "source": source,
            "unlimited": unlimited,
        })
    return rows


def _ensure_lop_after_paid_balances(
    db: Session, employee: Employee, leave_type: LeaveType, year: int,
    reference_date: date, exclude_id: int | None = None,
) -> None:
    """LOP is unlimited, but only once other active paid leave sources are used up."""
    paid_types = (
        db.query(LeaveType)
        .filter(LeaveType.is_active.is_(True), LeaveType.is_paid.is_(True))
        .order_by(LeaveType.id)
        .all()
    )
    available: list[str] = []
    for item in paid_types:
        item_code = code_for(item)
        if item.id == leave_type.id or item_code == "LOP":
            continue
        quota, _source = effective_quota_for(db, employee, item, year, reference_date)
        if quota <= 0:
            continue
        used = _count_days(db, employee.id, item.id, year, FINAL_STATUSES, exclude_id)
        pending = _count_days(db, employee.id, item.id, year, ACTIVE_STATUSES, exclude_id)
        remaining = quota - used - pending
        if remaining > 0:
            available.append(f"{item_code or item.name} {remaining:g}")
    if available:
        raise HTTPException(
            400,
            "Loss of Pay (LOP) is available only after other paid leave balances are exhausted. "
            f"Available: {', '.join(available)}",
        )


def _ensure_quota(
    db: Session, employee: Employee, leave_type: LeaveType, days: float, year: int,
    exclude_id: int | None = None, reference_date: date | None = None,
) -> None:
    code = code_for(leave_type)
    if code == "LOP":
        _ensure_lop_after_paid_balances(
            db, employee, leave_type, year, reference_date or date(year, 1, 1), exclude_id,
        )
        return  # Loss of pay is not quota-bound.
    quota, _ = effective_quota_for(
        db, employee, leave_type, year, reference_date or date(year, 1, 1),
    )
    used = _count_days(db, employee.id, leave_type.id, year, FINAL_STATUSES, exclude_id)
    pending = _count_days(db, employee.id, leave_type.id, year, ACTIVE_STATUSES, exclude_id)
    if used + pending + days > quota:
        if code == "RH":
            raise HTTPException(400, f"Only {quota:g} restricted holidays are allowed per year")
        if code == "CL" and quota == 0:
            if employee.employment_type == "Contract":
                raise HTTPException(
                    400,
                    "Casual Leave is not applicable to contract employees; use their annual Earned Leave entitlement",
                )
            raise HTTPException(
                400,
                "No Casual Leave is available yet - 1 CL is credited after each completed month of service",
            )
        if code == "RH" and quota == 0 and employee.employment_type == "Contract":
            raise HTTPException(
                400,
                "Restricted Holiday is not applicable to contract employees; use their annual Earned Leave entitlement",
            )
        raise HTTPException(
            400,
            f"Insufficient {leave_type.name} balance: quota {quota:g}, "
            f"used {used:g}, pending {pending:g}, requested {days:g}",
        )


def _ensure_cl_continuous_limit(
    db: Session, employee: Employee, leave_type: LeaveType,
    from_date: date, to_date: date, exclude_id: int | None = None,
) -> None:
    if code_for(leave_type) != "CL":
        return
    if (to_date - from_date).days + 1 > 3:
        raise HTTPException(
            400, "Casual Leave can be taken continuously for a maximum of 3 days",
        )
    rows = (
        db.query(LeaveRequest)
        .filter(
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.leave_type_id == leave_type.id,
            LeaveRequest.status.in_(FINAL_STATUSES | ACTIVE_STATUSES),
        )
        .all()
    )
    intervals = [
        (row.from_date, row.to_date) for row in rows
        if not (exclude_id and row.id == exclude_id)
    ]
    intervals.append((from_date, to_date))
    intervals.sort()
    merged: list[list[date]] = []
    for start, end in intervals:
        if merged and start <= merged[-1][1] + timedelta(days=1):
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    for start, end in merged:
        if start <= to_date and end >= from_date and (end - start).days + 1 > 3:
            raise HTTPException(
                400,
                "Casual Leave can be taken continuously for a maximum of 3 days",
            )


def _ensure_restricted_holiday(
    db: Session, employee: Employee, leave_type: LeaveType,
    from_date: date, to_date: date, restricted_holiday_id: int | None,
    exclude_id: int | None = None,
) -> RestrictedHoliday | None:
    if code_for(leave_type) != "RH":
        return None
    if not restricted_holiday_id:
        raise HTTPException(400, "Select a restricted holiday from the HR-maintained list")
    holiday = db.get(RestrictedHoliday, restricted_holiday_id)
    if not holiday or not holiday.is_active:
        raise HTTPException(400, "Selected restricted holiday is not available")
    if holiday.year != from_date.year or holiday.holiday_date != from_date or from_date != to_date:
        raise HTTPException(400, "RH leave must be a single day matching the selected holiday")
    quota, _ = effective_quota_for(db, employee, leave_type, from_date.year, from_date)
    rows = (
        db.query(LeaveRequest)
        .filter(
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.leave_type_id == leave_type.id,
            LeaveRequest.status.in_(FINAL_STATUSES | ACTIVE_STATUSES),
            LeaveRequest.from_date >= date(from_date.year, 1, 1),
            LeaveRequest.to_date <= date(from_date.year, 12, 31),
        )
        .all()
    )
    if exclude_id:
        rows = [row for row in rows if row.id != exclude_id]
    if len(rows) >= quota:
        raise HTTPException(400, f"Only {quota:g} restricted holidays are allowed per year")
    return holiday


def validate_application(
    db: Session,
    employee: Employee,
    leave_type: LeaveType,
    from_date: date,
    to_date: date,
    restricted_holiday_id: int | None = None,
    exclude_id: int | None = None,
) -> RestrictedHoliday | None:
    if to_date < from_date:
        raise HTTPException(400, "to_date must be on or after from_date")
    days = (to_date - from_date).days + 1
    if from_date.year != to_date.year:
        raise HTTPException(400, "Leave applications must stay within one calendar year")
    code = code_for(leave_type)
    doj = employee.date_of_joining
    contract_leave = (
        employee.employment_type == "Contract" and int(employee.contract_leave_days or 0) > 0
    )
    if doj and code == "EL" and not contract_leave and from_date < _add_months(doj, 12):
        raise HTTPException(
            400, "Earned Leave (EL) becomes available only after completing 1 year of service",
        )
    if doj and code == "RH" and from_date < _add_months(doj, 6):
        raise HTTPException(
            400, "Restricted Holiday (RH) is not available during the first 6 months of service",
        )
    _ensure_cl_continuous_limit(db, employee, leave_type, from_date, to_date, exclude_id)
    _ensure_quota(
        db, employee, leave_type, days, from_date.year, exclude_id,
        reference_date=from_date,
    )
    return _ensure_restricted_holiday(
        db, employee, leave_type, from_date, to_date, restricted_holiday_id, exclude_id
    )


COUNSELLING_DEPARTMENT_NAME = "counselling"
COUNSELLING_APPROVER_USERNAMES = frozenset({"suma", "prabhushankar"})


def is_counselling_approver(user: User) -> bool:
    """Named Counselling approvers: Suma (department manager) and Prabhushankar."""
    return (user.username or "").strip().casefold() in COUNSELLING_APPROVER_USERNAMES


def is_counselling_employee(db: Session, employee: Employee | None) -> bool:
    if not employee or not employee.department_id:
        return False
    department = db.get(Department, employee.department_id)
    return bool(
        department
        and (department.name or "").strip().casefold() == COUNSELLING_DEPARTMENT_NAME
    )


def can_approve_leave(db: Session, user: User, employee: Employee | None) -> bool:
    """Counselling leave can only be approved by Suma or Prabhushankar."""
    if is_counselling_employee(db, employee):
        return is_counselling_approver(user)
    return True


def ensure_leave_approver(db: Session, user: User, employee: Employee | None) -> None:
    if not can_approve_leave(db, user, employee):
        raise HTTPException(
            403,
            "Only the Counselling manager (Suma) and Prabhushankar can approve Counselling leave",
        )


def visible_employee_ids(db: Session, user: User) -> list[int] | None:
    """Employees whose leave data this user may see; None means all."""
    if is_admin(user) or can(user, "leave.final_approve") or can(user, "leave.verify"):
        return None
    # Department/team managers must see direct reports even when their role
    # does not include the general employee.view permission.
    if can(user, "leave.manager_approve") and user.employee_id:
        reports = [
            row.id for row in db.query(Employee)
            .filter(Employee.manager_id == user.employee_id).all()
        ]
        ids = {user.employee_id, *reports}
        if is_counselling_approver(user):
            department = (
                db.query(Department)
                .filter(Department.name.ilike(COUNSELLING_DEPARTMENT_NAME))
                .first()
            )
            if department:
                ids.update(
                    row.id for row in db.query(Employee)
                    .filter(Employee.department_id == department.id).all()
                )
        return sorted(ids)
    scoped = user.employee_id if user.employee_id and not can(user, "employee.view") else None
    if scoped:
        return [scoped]
    return None


def can_apply_for(db: Session, user: User, employee: Employee) -> bool:
    if is_admin(user) or can(user, "leave.final_approve") or can(user, "leave.verify"):
        return True
    if user.employee_id == employee.id:
        return True
    if can(user, "leave.manager_approve") and user.employee_id:
        return employee.manager_id == user.employee_id
    return False


def can_manager_approve(db: Session, user: User, employee: Employee) -> bool:
    if is_counselling_employee(db, employee):
        return bool(
            is_counselling_approver(user)
            and (
                is_admin(user)
                or can(user, "leave.manager_approve")
                or can(user, "leave.final_approve")
            )
        )
    if is_admin(user) or can(user, "leave.final_approve"):
        return True
    return bool(
        can(user, "leave.manager_approve")
        and user.employee_id
        and employee.manager_id == user.employee_id
    )


def log_action(
    db: Session, user: User, action: str, leave: LeaveRequest, details: dict | None = None
) -> None:
    db.add(AuditLog(
        user_id=user.id,
        action=action,
        entity="leave_request",
        entity_id=leave.id,
        details={
            "employee_id": leave.employee_id,
            "status": leave.status,
            **(details or {}),
        },
    ))


def _attendance_notes(db: Session, leave: LeaveRequest) -> str:
    punches = (
        db.query(PunchLog)
        .filter(
            PunchLog.employee_id == leave.employee_id,
            PunchLog.punch_time >= leave.from_date,
            PunchLog.punch_time < leave.to_date + timedelta(days=1),
        )
        .order_by(PunchLog.punch_time)
        .all()
    )
    if not punches:
        return "No attendance punches found for the leave dates."
    days = sorted({punch.punch_time.date().isoformat() for punch in punches})
    return f"Attendance punches found on {', '.join(days)}; confirm before final approval."


def verify_leave(
    db: Session, leave: LeaveRequest, user: User, notes: str | None = None
) -> LeaveRequest:
    if leave.status in DECIDED_STATUSES:
        raise HTTPException(400, "Decided leave requests cannot be re-verified")
    employee = db.get(Employee, leave.employee_id)
    leave_type = db.get(LeaveType, leave.leave_type_id)
    if not employee or not leave_type:
        raise HTTPException(400, "Leave request has incomplete employee or leave type data")
    ensure_leave_approver(db, user, employee)
    validate_application(
        db, employee, leave_type, leave.from_date, leave.to_date,
        leave.restricted_holiday_id, exclude_id=leave.id,
    )
    evidence = _attendance_notes(db, leave)
    leave.hr_verified_by = user.id
    leave.hr_verified_at = datetime.now()
    leave.verification_notes = " | ".join(
        part for part in (notes, evidence) if part
    )
    if leave.status == "manager_approved":
        leave.status = "verified"
    log_action(db, user, "leave.hr_verified", leave, {"notes": notes})
    return leave


def manager_approve(
    db: Session, leave: LeaveRequest, user: User
) -> LeaveRequest:
    if leave.status != "pending":
        raise HTTPException(400, "Only pending applications can be manager-approved")
    employee = db.get(Employee, leave.employee_id)
    ensure_leave_approver(db, user, employee)
    if not employee or not can_manager_approve(db, user, employee):
        raise HTTPException(403, "You can only approve leave for your direct reports")
    leave.manager_approved_by = user.id
    leave.manager_approved_at = datetime.now()
    leave.status = "verified" if leave.hr_verified_at else "manager_approved"
    log_action(db, user, "leave.manager_approved", leave)
    return leave


def final_approve(
    db: Session, leave: LeaveRequest, user: User
) -> LeaveRequest:
    """Super Manager / Admin final approval. Can act directly on pending requests
    and can override a departmental manager rejection. Final decisions are locked."""
    if is_final_decided(leave):
        raise HTTPException(400, "This leave request already has a final decision")
    employee = db.get(Employee, leave.employee_id)
    leave_type = db.get(LeaveType, leave.leave_type_id)
    if not employee or not leave_type:
        raise HTTPException(400, "Leave request has incomplete employee or leave type data")
    ensure_leave_approver(db, user, employee)
    validate_application(
        db, employee, leave_type, leave.from_date, leave.to_date,
        leave.restricted_holiday_id, exclude_id=leave.id,
    )
    now = datetime.now()
    leave.status = "approved"
    leave.approved_by = user.id
    leave.final_approved_by = user.id
    leave.final_approved_at = now
    leave.final_decided_by = user.id
    leave.final_decided_at = now
    leave.decided_at = now
    leave.rejected_by = None
    leave.reject_reason = None
    log_action(db, user, "leave.final_approved", leave)
    return leave


def reject_leave(
    db: Session, leave: LeaveRequest, user: User, reason: str
) -> LeaveRequest:
    if is_final_decided(leave):
        raise HTTPException(400, "This leave request already has a final decision")
    final_decider = is_admin(user) or can(user, "leave.final_approve")
    if leave.status == "rejected" and not final_decider:
        raise HTTPException(400, "This leave request is already rejected")
    if not reason or not reason.strip():
        raise HTTPException(400, "A rejection reason is required")
    employee = db.get(Employee, leave.employee_id)
    ensure_leave_approver(db, user, employee)
    now = datetime.now()
    leave.status = "rejected"
    leave.rejected_by = user.id
    leave.reject_reason = reason.strip()
    leave.decided_at = now
    if final_decider:
        leave.final_decided_by = user.id
        leave.final_decided_at = now
        leave.approved_by = None
        leave.final_approved_by = None
        leave.final_approved_at = None
        log_action(
            db, user, "leave.final_rejected", leave,
            {"reason": reason.strip()},
        )
    else:
        log_action(db, user, "leave.rejected", leave, {"reason": reason.strip()})
    return leave
