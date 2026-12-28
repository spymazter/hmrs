"""Idempotent database seeding: defaults and the initial administrator account."""

from datetime import date, time

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import settings
from app.database import Base, engine, run_migrations
from app.models import (
    AppSetting, Department, Designation, Device, Holiday, LeaveQuota,
    LeaveType, PayrollPeriod, PunchLog, Role, RoleGroup, Shift, User,
)
from app.rbac import role_permissions
from app.services.attendance import recompute_records


ROLE_DEFINITIONS = {
    "Admin": "Full unrestricted access to every module",
    "HR Manager": "Employees, shifts, attendance, reports and leave approvals",
    "Payroll Officer": "Salary structures, payroll processing and salary slips",
    "Manager": "Team attendance, reports and leave approvals",
    "Employee": "Employee self-service portal",
}

GROUP_DEFINITIONS = {
    "HR & Payroll Admin": ["HR Manager", "Payroll Officer"],
    "Management": ["Manager", "HR Manager"],
    "Full Access": ["Admin"],
}

DEPARTMENTS = [
    ("Engineering", "ENG", "Rahul Verma"),
    ("Human Resources", "HR", "Priya Sharma"),
    ("Finance", "FIN", "Anil Mehta"),
    ("Sales", "SAL", "Neha Kapoor"),
    ("Operations", "OPS", "Vikram Rao"),
]

DESIGNATIONS = [
    ("Software Engineer", "Engineering"),
    ("Senior Engineer", "Engineering"),
    ("HR Executive", "Human Resources"),
    ("Accountant", "Finance"),
    ("Sales Executive", "Sales"),
    ("Operations Manager", "Operations"),
]

SHIFTS = [
    ("General Shift", time(9, 0), time(18, 0), 15, 8.0, [6], "#4f46e5"),
    ("Morning Shift", time(7, 0), time(16, 0), 10, 8.0, [5, 6], "#0ea5e9"),
    ("Evening Shift", time(14, 0), time(23, 0), 10, 8.0, [5, 6], "#f59e0b"),
]

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin123"


def _initial_admin_credentials() -> tuple[str, str]:
    username = (settings.ADMIN_USERNAME or ADMIN_USERNAME).strip() or ADMIN_USERNAME
    password = (settings.ADMIN_PASSWORD or ADMIN_PASSWORD).strip() or ADMIN_PASSWORD
    return username, password


def seed_database() -> None:
    Base.metadata.create_all(bind=engine)
    # Seed the initial database before running upgrade migrations. On an
    # existing installation _seed() is a no-op because users already exist;
    # on a fresh database this avoids migrations pre-inserting default rows
    # (e.g. Restricted Holiday / LOP leave types) that _seed would duplicate.
    db = SessionLocalWrapper()
    try:
        _seed(db)
    finally:
        db.close()
    run_migrations()
    db = SessionLocalWrapper()
    try:
        _recompute_history_once(db)
    finally:
        db.close()


def _recompute_history_once(db: Session) -> None:
    """Upgrade historical records to the corrected in/out pairing logic once."""
    marker_key = "attendance_engine_v9"
    if db.query(AppSetting).filter(AppSetting.key == marker_key).first():
        return

    first_punch = db.query(func.min(PunchLog.punch_time)).scalar()
    if first_punch:
        recompute_records(db, first_punch.date(), date.today())

    db.merge(AppSetting(key=marker_key, value=date.today().isoformat()))
    db.commit()


def SessionLocalWrapper():
    from app.database import SessionLocal
    return SessionLocal()


def _seed(db: Session) -> None:
    if db.query(User).count() > 0:
        return

    roles = {}
    for name, description in ROLE_DEFINITIONS.items():
        role = Role(name=name, description=description, permissions=role_permissions(name), is_system=True)
        db.add(role)
        roles[name] = role
    db.flush()

    groups = {}
    for name, role_names in GROUP_DEFINITIONS.items():
        group = RoleGroup(name=name, description=f"Combined role group: {', '.join(role_names)}")
        group.roles = [roles[r] for r in role_names]
        db.add(group)
        groups[name] = group
    db.flush()

    departments = {}
    for name, code, head in DEPARTMENTS:
        dept = Department(name=name, code=code, head=head)
        db.add(dept)
        departments[name] = dept
    db.flush()

    designations = {}
    for name, dept_name in DESIGNATIONS:
        desig = Designation(name=name, department_id=departments[dept_name].id)
        db.add(desig)
        designations[name] = desig
    db.flush()

    shifts = {}
    for name, start, end, grace, min_hours, week_off, color in SHIFTS:
        shift = Shift(
            name=name, start_time=start, end_time=end, grace_minutes=grace,
            min_hours_for_full_day=min_hours, half_day_hours=4.0,
            week_off_days=week_off, color=color,
        )
        db.add(shift)
        shifts[name] = shift
    db.flush()

    admin_username, admin_password = _initial_admin_credentials()
    admin = User(
        username=admin_username,
        email=f"{admin_username}@company.com",
        full_name="System Administrator",
        password_hash=hash_password(admin_password),
        employee_id=None,
        is_active=True,
        profile_completed=True,
    )
    admin.roles = [roles["Admin"]]
    admin.groups = [groups["Full Access"]]
    db.add(admin)

    leave_types = {}
    for name, code, quota, paid in (
        ("Casual Leave", "CL", 12, True),
        ("Earned Leave", "EL", 18, True),
        ("Restricted Holiday", "RH", 2, True),
        ("Loss of Pay", "LOP", 0, False),
    ):
        # Upgrade migrations may already have inserted RH/LOP on a database
        # whose first startup failed part-way through seeding; reuse them.
        item = db.query(LeaveType).filter(LeaveType.code == code).first()
        if not item:
            item = db.query(LeaveType).filter(func.lower(LeaveType.name) == name.lower()).first()
        if not item:
            item = LeaveType(name=name, code=code, is_paid=paid, max_days_per_year=quota)
            db.add(item)
            db.flush()
        elif not item.code:
            item.code = code
        leave_types[code] = item
    db.flush()
    quota_year = date.today().year
    for code, quota in (("CL", 12), ("EL", 18), ("RH", 2), ("LOP", 0)):
        exists = db.query(LeaveQuota).filter(
            LeaveQuota.scope == "global", LeaveQuota.scope_value == "ALL",
            LeaveQuota.leave_type_id == leave_types[code].id,
            LeaveQuota.year == quota_year,
        ).first()
        if not exists:
            db.add(LeaveQuota(
                scope="global", scope_value="ALL", leave_type_id=leave_types[code].id,
                year=quota_year, days=quota,
            ))

    year = date.today().year
    for month, day, name in [
        (1, 1, "New Year's Day"), (1, 26, "Republic Day"), (5, 1, "Labour Day"),
        (8, 15, "Independence Day"), (10, 2, "Gandhi Jayanti"), (12, 25, "Christmas"),
    ]:
        db.add(Holiday(holiday_date=date(year, month, day), name=name))

    db.add(Device(
        name="Main Biometric Device",
        ip_address=settings.DEVICE_IP,
        port=settings.DEVICE_PORT,
        is_active=True,
        mode=settings.DEVICE_MODE,
    ))

    from datetime import timedelta
    from app.utils import month_bounds
    today = date.today()
    first_day = today.replace(day=1)
    prev_month_end = first_day - timedelta(days=1)
    month, year_no = (prev_month_end.month, prev_month_end.year)
    start, end = month_bounds(year_no, month)
    db.add(PayrollPeriod(
        name=start.strftime("%B %Y"), month=month, year=year_no,
        start_date=start, end_date=end, status="draft",
    ))

    db.commit()
