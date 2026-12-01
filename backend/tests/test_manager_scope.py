from datetime import date

from app.auth import scoped_employee_ids
from app.models import Employee, Role, User
from app.routers import advanced_reports, attendance, reports
from app.services.attendance import recompute_records
from conftest import sample_db
from scripts.generate_sample_data import SAMPLE_END as END, SAMPLE_START as START


MANAGER_PERMISSIONS = [
    "dashboard.view", "self.portal", "employee.view", "attendance.view",
    "report.view", "leave.view", "leave.approve", "leave.manager_approve",
]


def _manager_scope():
    _, Session = sample_db()
    db = Session()
    role = Role(name="Manager", permissions=list(MANAGER_PERMISSIONS))
    db.add(role)
    db.flush()

    manager = db.query(Employee).filter_by(employee_code="SMP001").one()
    report_a = db.query(Employee).filter_by(employee_code="SMP002").one()
    report_b = db.query(Employee).filter_by(employee_code="SMP003").one()
    outsider = db.query(Employee).filter_by(employee_code="SMP004").one()
    report_a.manager_id = manager.id
    report_b.manager_id = manager.id

    user = User(
        username="manager", password_hash="x", full_name="Manager",
        employee_id=manager.id,
    )
    user.roles = [role]
    db.add(user)
    db.commit()
    recompute_records(db, START, END)
    return db, user, manager, report_a, report_b, outsider


def test_manager_scope_is_self_and_direct_reports():
    db, user, manager, report_a, report_b, _outsider = _manager_scope()
    try:
        assert scoped_employee_ids(db, user) == sorted([
            manager.id, report_a.id, report_b.id,
        ])
    finally:
        db.close()


def test_manager_attendance_views_are_team_scoped():
    db, user, _manager, _report_a, _report_b, _outsider = _manager_scope()
    try:
        records = attendance.list_records(
            from_date=START.isoformat(), to_date=END.isoformat(),
            limit=500, db=db, user=user,
        )
        logs = attendance.list_logs(
            from_date=START.isoformat(), to_date=END.isoformat(),
            limit=500, db=db, user=user,
        )
        today = attendance.today_summary(db=db, user=user)
        assert records["total"] > 0
        assert logs["total"] > 0
        allowed = set(scoped_employee_ids(db, user))
        assert {item.employee_id for item in records["items"]} <= allowed
        assert {item.employee_id for item in logs["items"]} <= allowed
        assert set(today) >= {"present", "absent", "half_day", "late", "on_leave"}

        explicit = attendance.list_records(
            from_date=START.isoformat(), to_date=END.isoformat(),
            employee_id=_outsider.id, limit=500, db=db, user=user,
        )
        assert explicit["total"] == 0
    finally:
        db.close()


def test_manager_regular_and_advanced_reports_are_team_scoped():
    db, user, _manager, _report_a, _report_b, _outsider = _manager_scope()
    try:
        daily = reports.daily_report(
            date_str=START.isoformat(), db=db, user=user,
        )
        assert daily["rows"]
        assert {row["employee_code"] for row in daily["rows"]} <= {"SMP001", "SMP002", "SMP003"}

        advanced = advanced_reports.advanced_report(
            report="daily_basic",
            from_date=START.isoformat(), to_date=END.isoformat(),
            department_id=None, location_id=None, designation_id=None,
            shift_id=None, employee_code=None, db=db, user=user,
        )
        assert advanced["rows"]
        assert {row["employee_code"] for row in advanced["rows"]} <= {"SMP001", "SMP002", "SMP003"}

        monthly = reports.monthly_report(year=START.year, month=START.month, db=db, user=user)
        assert {row["employee_code"] for row in monthly["rows"]} <= {"SMP001", "SMP002", "SMP003"}
    finally:
        db.close()
