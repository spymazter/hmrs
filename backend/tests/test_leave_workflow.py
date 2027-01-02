import asyncio
import io
from datetime import date, datetime, time, timedelta

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    AttendanceRecord, Department, Employee, LeaveRequest, LeaveType,
    PayrollPeriod, PunchLog, RestrictedHoliday, Role, SalaryStructure,
    Shift, User,
)
from app.routers import leaves as leaves_router, master as master_router
from app.schemas import (
    LeaveQuotaIn, LeaveRejectIn, LeaveRequestCreate, LeaveVerifyIn,
    RestrictedHolidayIn,
)
from app.services.leave_workflow import leave_balances
from app.services.payroll import process_payroll
from conftest import sample_db

ALL_LEAVE_CODES = [
    "leave.view", "leave.manage", "leave.approve", "leave.manager_approve",
    "leave.verify", "leave.final_approve", "leave.quota.manage", "access.manage",
]


def _role(db, name, permissions):
    role = Role(name=name, permissions=list(permissions))
    db.add(role)
    db.flush()
    return role


def _employee(db, code, uid, shift=None, manager=None, doj=date(2024, 1, 1)):
    employee = Employee(
        employee_code=code, first_name=code, last_name="Test",
        device_user_id=uid, status="active", shift_id=shift.id if shift else None,
        manager_id=manager.id if manager else None,
        date_of_joining=doj,
    )
    db.add(employee)
    db.flush()
    return employee


def _user(db, username, role, employee=None):
    user = User(
        username=username, password_hash="x", full_name=username,
        employee_id=employee.id if employee else None,
    )
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def _leave_type(db, code):
    return db.query(LeaveType).filter(LeaveType.code == code).first()


def _apply(db, user, employee, leave_type, start, end, rh_id=None):
    return leaves_router.apply_leave(
        LeaveRequestCreate(
            employee_id=employee.id, leave_type_id=leave_type.id,
            from_date=start, to_date=end, reason="Test leave",
            restricted_holiday_id=rh_id,
        ),
        db, user,
    )


def test_employee_manager_hr_admin_workflow():
    _, Session = sample_db()
    db = Session()
    try:
        manager_role = _role(db, "Manager", [
            "dashboard.view", "employee.view", "leave.view", "leave.manager_approve",
        ])
        hr_role = _role(db, "HR", ["employee.view", "leave.view", "leave.verify"])
        admin_role = _role(db, "Admin", ALL_LEAVE_CODES)
        general = db.query(Shift).filter(Shift.name == "General").first()
        manager_emp = _employee(db, "MGR001", "9001", general)
        report = _employee(db, "REP001", "9002", general, manager_emp)
        outsider = _employee(db, "OUT001", "9003", general)
        manager = _user(db, "mgr", manager_role, manager_emp)
        hr = _user(db, "hr", hr_role)
        admin = _user(db, "admin", admin_role)
        employee_role = _role(db, "Employee", ["self.portal", "leave.view", "leave.manage"])
        report_user = _user(db, "rep", employee_role, report)
        casual = _leave_type(db, "CL")

        leave = _apply(db, report_user, report, casual, date(2026, 11, 2), date(2026, 11, 3))
        assert leave.status == "pending"

        approved = leaves_router.manager_approve_leave(leave.id, db, manager)
        assert approved.status == "manager_approved"
        assert approved.manager_approved_by == manager.id

        verified = leaves_router.verify_leave_request(
            leave.id, LeaveVerifyIn(notes="Checked punches"), db, hr
        )
        assert verified.status == "verified"
        assert verified.hr_verified_at is not None
        assert "Checked punches" in verified.verification_notes

        final = leaves_router.final_approve_leave(leave.id, db, admin)
        assert final.status == "approved"
        assert final.final_approved_by == admin.id
        assert final.approved_by == admin.id
    finally:
        db.close()


def test_stages_enforce_scope_and_hr_verification():
    _, Session = sample_db()
    db = Session()
    try:
        manager_role = _role(db, "Manager", ["employee.view", "leave.view", "leave.manager_approve"])
        admin_role = _role(db, "Admin", ALL_LEAVE_CODES)
        general = db.query(Shift).filter(Shift.name == "General").first()
        manager_emp = _employee(db, "MGR002", "9011", general)
        report = _employee(db, "REP002", "9012", general, manager_emp)
        outsider = _employee(db, "OUT002", "9013", general)
        manager = _user(db, "mgr2", manager_role, manager_emp)
        admin = _user(db, "admin2", admin_role)
        casual = _leave_type(db, "CL")

        other_leave = _apply(db, admin, outsider, casual, date(2026, 11, 4), date(2026, 11, 4))
        with pytest.raises(HTTPException) as exc:
            leaves_router.manager_approve_leave(other_leave.id, db, manager)
        assert exc.value.status_code == 403

        own_leave = _apply(db, admin, report, casual, date(2026, 11, 5), date(2026, 11, 5))
        leaves_router.manager_approve_leave(own_leave.id, db, manager)
        # HR verification is optional: final approval can proceed without it.
        final = leaves_router.final_approve_leave(own_leave.id, db, admin)
        assert final.status == "approved"
        assert final.final_decided_by == admin.id
        assert final.final_decided_at is not None
        # Final decision cannot be overridden by the departmental manager.
        with pytest.raises(HTTPException) as exc:
            leaves_router.reject_leave_request(
                own_leave.id, LeaveRejectIn(reason="Try override"), db, manager,
            )
        assert exc.value.status_code == 400
    finally:
        db.close()


def test_super_manager_direct_decision_override_and_final_lock():
    _, Session = sample_db()
    db = Session()
    try:
        dept_role = _role(db, "Department Manager", [
            "dashboard.view", "self.portal", "leave.view", "leave.manager_approve",
        ])
        super_role = _role(db, "Super Manager", [
            "dashboard.view", "self.portal", "leave.view", "leave.final_approve",
        ])
        employee_role = _role(db, "Employee", ["self.portal", "leave.view", "leave.manage"])
        general = db.query(Shift).filter(Shift.name == "General").first()
        manager_emp = _employee(db, "MGR003", "9301", general)
        super_emp = _employee(db, "SUP003", "9302", general)
        report = _employee(db, "REP003", "9303", general, manager_emp)
        manager = _user(db, "deptmgr", dept_role, manager_emp)
        superuser = _user(db, "supermgr", super_role, super_emp)
        report_user = _user(db, "rep3", employee_role, report)
        casual = _leave_type(db, "CL")

        # Super Manager can approve directly while still pending.
        direct = _apply(db, report_user, report, casual, date(2026, 11, 10), date(2026, 11, 10))
        approved = leaves_router.final_approve_leave(direct.id, db, superuser)
        assert approved.status == "approved"
        assert approved.final_decided_by == superuser.id
        assert approved.manager_approved_at is None

        # Departmental manager rejection can be overridden by Super Manager.
        rejected = _apply(db, report_user, report, casual, date(2026, 11, 11), date(2026, 11, 11))
        leaves_router.reject_leave_request(
            rejected.id, LeaveRejectIn(reason="Team busy"), db, manager,
        )
        db.refresh(rejected)
        assert rejected.status == "rejected"
        assert rejected.final_decided_at is None
        overridden = leaves_router.final_approve_leave(rejected.id, db, superuser)
        assert overridden.status == "approved"
        assert overridden.final_decided_by == superuser.id
        assert overridden.reject_reason is None

        # Super Manager final rejection is locked; departmental manager cannot approve/reject.
        locked = _apply(db, report_user, report, casual, date(2026, 11, 12), date(2026, 11, 12))
        leaves_router.manager_approve_leave(locked.id, db, manager)
        leaves_router.reject_leave_request(
            locked.id, LeaveRejectIn(reason="Final no"), db, superuser,
        )
        db.refresh(locked)
        assert locked.status == "rejected"
        assert locked.final_decided_by == superuser.id
        with pytest.raises(HTTPException) as exc:
            leaves_router.manager_approve_leave(locked.id, db, manager)
        assert exc.value.status_code == 400
        with pytest.raises(HTTPException) as exc:
            leaves_router.reject_leave_request(
                locked.id, LeaveRejectIn(reason="Override"), db, manager,
            )
        assert exc.value.status_code == 400
        with pytest.raises(HTTPException) as exc:
            leaves_router.final_approve_leave(locked.id, db, superuser)
        assert exc.value.status_code == 400
    finally:
        db.close()


def test_counselling_leave_only_suma_and_prabhushankar_can_approve():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "Admin", ALL_LEAVE_CODES)
        manager_role = _role(db, "Department Manager", [
            "dashboard.view", "self.portal", "leave.view", "leave.manager_approve",
        ])
        employee_role = _role(db, "Employee", ["self.portal", "leave.view", "leave.manage"])
        general = db.query(Shift).filter(Shift.name == "General").first()
        counselling = Department(name="COUNSELLING")
        db.add(counselling)
        db.flush()

        suma_emp = _employee(db, "EMP004", "9401", general)
        suma_emp.department_id = counselling.id
        prabhu_emp = _employee(db, "DEV-622", "9402", general)
        asha_emp = _employee(db, "DEV-308", "9403", general)
        geetha_emp = _employee(db, "DEV-665", "9404", general)
        report = _employee(db, "DEV-684", "9405", general, suma_emp)
        report.department_id = counselling.id
        geetha_report = _employee(db, "DEV-696", "9406", general, geetha_emp)
        geetha_report.department_id = counselling.id
        other = _employee(db, "DEV-999", "9407", general)

        suma = _user(db, "suma", manager_role, suma_emp)
        prabhushankar = _user(db, "prabhushankar", admin_role, prabhu_emp)
        asha = _user(db, "asha", admin_role, asha_emp)
        geetha = _user(db, "geetha", manager_role, geetha_emp)
        report_user = _user(db, "anusha", employee_role, report)
        casual = _leave_type(db, "CL")
        db.commit()

        # Suma sees all Counselling employees, including one assigned to another manager.
        from app.services.leave_workflow import visible_employee_ids
        assert {geetha_report.id, report.id}.issubset(set(visible_employee_ids(db, suma)))

        leave = _apply(db, report_user, report, casual, date(2027, 1, 4), date(2027, 1, 4))
        # Asha (admin) and Geetha (allotted manager) cannot approve Counselling leave.
        for blocked in (asha, geetha):
            with pytest.raises(HTTPException) as exc:
                leaves_router.manager_approve_leave(leave.id, db, blocked)
            assert exc.value.status_code == 403

        # Suma can approve the Counselling request.
        approved = leaves_router.manager_approve_leave(leave.id, db, suma)
        assert approved.status == "manager_approved"
        assert approved.manager_approved_by == suma.id

        # Asha cannot verify, finally approve or reject Counselling leave.
        with pytest.raises(HTTPException) as exc:
            leaves_router.verify_leave_request(
                leave.id, LeaveVerifyIn(notes="Asha check"), db, asha,
            )
        assert exc.value.status_code == 403
        with pytest.raises(HTTPException) as exc:
            leaves_router.final_approve_leave(leave.id, db, asha)
        assert exc.value.status_code == 403
        with pytest.raises(HTTPException) as exc:
            leaves_router.reject_leave_request(
                leave.id, LeaveRejectIn(reason="Asha reject"), db, asha,
            )
        assert exc.value.status_code == 403

        # Prabhushankar can verify and finally approve.
        verified = leaves_router.verify_leave_request(
            leave.id, LeaveVerifyIn(notes="Checked"), db, prabhushankar,
        )
        assert verified.status == "verified"
        final = leaves_router.final_approve_leave(leave.id, db, prabhushankar)
        assert final.status == "approved"

        # Suma can also handle a Counselling employee assigned to another manager.
        geetha_leave = _apply(db, asha, geetha_report, casual, date(2027, 1, 5), date(2027, 1, 5))
        with pytest.raises(HTTPException) as exc:
            leaves_router.manager_approve_leave(geetha_leave.id, db, geetha)
        assert exc.value.status_code == 403
        handled = leaves_router.manager_approve_leave(geetha_leave.id, db, suma)
        assert handled.status == "manager_approved"

        # Non-Counselling leave can still be approved by Asha as before.
        other_leave = _apply(db, asha, other, casual, date(2027, 1, 6), date(2027, 1, 6))
        assert leaves_router.manager_approve_leave(other_leave.id, db, asha).status == "manager_approved"
    finally:
        db.close()


def test_hr_yearly_quota_upload_and_balances():
    _, Session = sample_db()
    db = Session()
    try:
        hr_role = _role(db, "HR", ["employee.view", "leave.view", "leave.quota.manage"])
        hr = _user(db, "hr-quota", hr_role)
        employee = _employee(db, "Q001", "9021")
        earned = _leave_type(db, "EL")
        casual = _leave_type(db, "CL")

        leaves_router.upsert_quota(
            LeaveQuotaIn(employee_id=employee.id, leave_type_id=earned.id, year=2026, days=20),
            db, hr,
        )
        balances = leaves_router.list_balances(2026, employee.id, db, hr)
        earned_balance = next(row for row in balances if row["leave_type_code"] == "EL")
        casual_balance = next(row for row in balances if row["leave_type_code"] == "CL")
        assert earned_balance["quota"] == 20
        assert earned_balance["source"] == "employee"
        assert casual_balance["quota"] == 12

        content = (
            "Employee Code,Leave Code,Year,Days\n"
            "Q001,CL,2026,15\n"
            f"{employee.employee_code},EL,2026,21\n"
        ).encode()
        file = UploadFile(filename="quotas.csv", file=io.BytesIO(content))
        result = asyncio.run(leaves_router.upload_quotas(file, db, hr))
        assert result["skipped"] == []
        balances = leaves_router.list_balances(2026, employee.id, db, hr)
        # CL is credited at 1 day per completed month, capped at 12 per year.
        assert next(row for row in balances if row["leave_type_code"] == "CL")["quota"] == 12
        assert next(row for row in balances if row["leave_type_code"] == "EL")["quota"] == 21
    finally:
        db.close()


def test_rh_list_limits_two_days_per_year():
    _, Session = sample_db()
    db = Session()
    try:
        hr_role = _role(db, "HR", ["employee.view", "leave.view", "leave.quota.manage"])
        admin_role = _role(db, "Admin", ALL_LEAVE_CODES)
        hr = _user(db, "hr-rh", hr_role)
        admin = _user(db, "admin-rh", admin_role)
        employee = _employee(db, "RH001", "9031")
        rh_type = _leave_type(db, "RH")

        first = leaves_router.create_restricted_holiday(
            RestrictedHolidayIn(year=2026, holiday_date=date(2026, 11, 12), name="Diwali RH"),
            db, hr,
        )
        second = leaves_router.create_restricted_holiday(
            RestrictedHolidayIn(year=2026, holiday_date=date(2026, 12, 24), name="Christmas RH"),
            db, hr,
        )
        _apply(db, admin, employee, rh_type, first.holiday_date, first.holiday_date, rh_id=first.id)
        _apply(db, admin, employee, rh_type, second.holiday_date, second.holiday_date, rh_id=second.id)
        with pytest.raises(HTTPException, match="Only 2 restricted holidays"):
            _apply(db, admin, employee, rh_type, date(2026, 11, 13), date(2026, 11, 13), rh_id=first.id)
    finally:
        db.close()


def test_full_day_lop_reduces_payroll_and_appears_on_payslip(monkeypatch, tmp_path):
    from app.config import settings

    monkeypatch.setattr(settings, "PDF_DIR", str(tmp_path))
    _, Session = sample_db()
    db = Session()
    try:
        period = PayrollPeriod(
            name="October 2026", month=10, year=2026,
            start_date=date(2026, 10, 1), end_date=date(2026, 10, 31),
        )
        db.add(period)
        db.flush()
        for employee in db.query(Employee).all():
            db.add(SalaryStructure(
                employee_id=employee.id, effective_from=date(2026, 1, 1),
                basic=50000, hra=20000, special_allowance=10000, conveyance=1600,
                provident_fund=6000, professional_tax=200,
            ))
        db.commit()

        baseline = process_payroll(db, period, scope="all", replace_existing=True)
        assert baseline["processed"] >= 1

        employee = db.query(Employee).filter(Employee.employee_code == "SMP001").first()
        lop_type = _leave_type(db, "LOP")
        leave = LeaveRequest(
            employee_id=employee.id, leave_type_id=lop_type.id,
            from_date=date(2026, 10, 9), to_date=date(2026, 10, 9),
            status="approved", is_full_day=True, reason="Personal work",
        )
        db.add(leave)
        db.commit()

        from app.models import Payslip
        from app.services.attendance import recompute_records

        recompute_records(db, date(2026, 10, 1), date(2026, 10, 31))
        result = process_payroll(db, period, scope="all", replace_existing=True)
        assert result["processed"] >= 1
        payslip = db.query(Payslip).filter(
            Payslip.employee_id == employee.id, Payslip.period_id == period.id
        ).first()
        assert payslip.lop_days == 1
        assert payslip.lop_amount > 0
        assert payslip.gross_salary < 81000
    finally:
        db.close()


def test_sick_leave_is_retired_from_leave_management():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "AdminRetiredSL", ALL_LEAVE_CODES)
        admin = _user(db, "admin-retired-sl", admin_role)
        employee = _employee(db, "SL001", "9101")

        assert "SL" not in {t.code for t in master_router.list_leave_types(db, None)}
        assert "SL" not in {
            row["leave_type_code"] for row in leave_balances(db, employee, 2026)
        }

        # A legacy SL row is kept for old records but cannot be used or mapped.
        sick = LeaveType(name="Sick Leave", code="SL", is_active=False)
        db.add(sick)
        db.flush()
        with pytest.raises(HTTPException) as exc:
            _apply(db, admin, employee, sick, date(2026, 11, 1), date(2026, 11, 1))
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            leaves_router.upsert_quota(
                LeaveQuotaIn(leave_type_id=sick.id, year=2026, days=5), db, admin
            )
        assert exc.value.status_code == 404
        assert sick.id not in {
            quota.leave_type_id for quota in leaves_router.list_quotas(2026, None, db, admin)
        }
    finally:
        db.close()


def test_leave_requests_can_be_scoped_to_one_employee():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "AdminScope", ALL_LEAVE_CODES)
        admin = _user(db, "admin-scope", admin_role)
        general = db.query(Shift).filter(Shift.name == "General").first()
        first = _employee(db, "SCP001", "9201", general)
        second = _employee(db, "SCP002", "9202", general)
        casual = _leave_type(db, "CL")
        _apply(db, admin, first, casual, date(2026, 11, 2), date(2026, 11, 2))
        _apply(db, admin, second, casual, date(2026, 11, 3), date(2026, 11, 3))

        rows = leaves_router.list_requests(None, first.id, db, admin)
        assert {row.employee_id for row in rows} == {first.id}

        employee_role = _role(db, "EmployeeScope", ["self.portal", "leave.view", "leave.manage"])
        first_user = _user(db, "scope-first", employee_role, first)
        with pytest.raises(HTTPException) as exc:
            leaves_router.list_requests(None, second.id, db, first_user)
        assert exc.value.status_code == 403
    finally:
        db.close()


def test_new_employee_cl_monthly_accrual_and_three_day_limit():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "AdminCLRule", ALL_LEAVE_CODES)
        admin = _user(db, "admin-cl-rule", admin_role)
        employee = _employee(db, "NEWCL1", "9401", doj=date(2026, 5, 6))
        casual = _leave_type(db, "CL")

        # No CL before completing the first month of service.
        with pytest.raises(HTTPException, match="No Casual Leave is available yet"):
            _apply(db, admin, employee, casual, date(2026, 6, 5), date(2026, 6, 5))

        # First CL is credited after completing 1 month (June 6).
        first = _apply(db, admin, employee, casual, date(2026, 6, 6), date(2026, 6, 6))
        assert first.status == "pending"

        balances = {
            row["leave_type_code"]: row
            for row in leave_balances(db, employee, 2026, reference_date=date(2026, 12, 31))
        }
        assert balances["CL"]["quota"] == 7
        assert balances["EL"]["quota"] == 0
        assert balances["RH"]["quota"] == 2

        earlier = {
            row["leave_type_code"]: row
            for row in leave_balances(db, employee, 2026, reference_date=date(2026, 11, 5))
        }
        assert earlier["CL"]["quota"] == 5
        assert earlier["RH"]["quota"] == 0

        # A continuous CL request cannot exceed 3 days.
        with pytest.raises(HTTPException, match="maximum of 3 days"):
            _apply(db, admin, employee, casual, date(2026, 12, 10), date(2026, 12, 13))

        three_days = _apply(db, admin, employee, casual, date(2026, 12, 10), date(2026, 12, 12))
        assert three_days.status == "pending"

        # Splitting adjacent days cannot bypass the 3 continuous days limit.
        with pytest.raises(HTTPException, match="maximum of 3 days"):
            _apply(db, admin, employee, casual, date(2026, 12, 13), date(2026, 12, 13))
    finally:
        db.close()


def test_department_manager_without_employee_view_sees_direct_reports_leave():
    _, Session = sample_db()
    db = Session()
    try:
        manager_role = _role(db, "Department Manager", [
            "dashboard.view", "self.portal", "leave.view", "leave.manager_approve",
        ])
        employee_role = _role(db, "Employee", ["self.portal", "leave.view", "leave.manage"])
        manager_emp = _employee(db, "DEPTSUM", "9461", doj=date(2024, 1, 1))
        report = _employee(db, "DEPTREP", "9462", doj=date(2024, 1, 1), manager=manager_emp)
        other = _employee(db, "DEPTOTH", "9463", doj=date(2024, 1, 1))
        manager = _user(db, "dept-suma", manager_role, manager_emp)
        report_user = _user(db, "dept-anusha", employee_role, report)
        db.commit()
        casual = _leave_type(db, "CL")
        req = _apply(db, report_user, report, casual, date(2027, 1, 4), date(2027, 1, 4))
        db.add(LeaveRequest(
            employee_id=other.id, leave_type_id=casual.id,
            from_date=date(2027, 1, 5), to_date=date(2027, 1, 5), status="pending",
        ))
        db.commit()

        from app.services.leave_workflow import visible_employee_ids
        assert visible_employee_ids(db, manager) == sorted([manager_emp.id, report.id])
        rows = leaves_router.list_requests(None, None, db, manager)
        assert {row.id for row in rows} == {req.id}
    finally:
        db.close()


def test_completed_one_year_employees_get_full_cl_el_rh_balances():
    _, Session = sample_db()
    db = Session()
    try:
        completed = _employee(db, "ONEYEAR1", "9421", doj=date(2025, 12, 31))
        balances = {
            row["leave_type_code"]: row
            for row in leave_balances(db, completed, 2027, reference_date=date(2027, 1, 1))
        }
        assert balances["CL"]["quota"] == 12
        assert balances["EL"]["quota"] == 18
        assert balances["RH"]["quota"] == 2

        mid_year = _employee(db, "ONEYEAR2", "9422", doj=date(2026, 5, 6))
        before = {
            row["leave_type_code"]: row
            for row in leave_balances(db, mid_year, 2027, reference_date=date(2027, 5, 5))
        }
        assert before["CL"]["quota"] == 4
        assert before["EL"]["quota"] == 0
        on_anniversary = {
            row["leave_type_code"]: row
            for row in leave_balances(db, mid_year, 2027, reference_date=date(2027, 5, 6))
        }
        assert on_anniversary["CL"]["quota"] == 12
        assert on_anniversary["EL"]["quota"] == 18
        assert on_anniversary["RH"]["quota"] == 2
    finally:
        db.close()


def test_lop_is_unlimited_only_after_paid_leave_balances_exhausted():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "AdminLopRule", ALL_LEAVE_CODES)
        admin = _user(db, "admin-lop-rule", admin_role)
        lop = _leave_type(db, "LOP")
        lop.max_days_per_year = 30  # legacy database value must not cap or display LOP

        paid_employee = _employee(db, "LOPPAID1", "9431", doj=date(2024, 1, 1))
        with pytest.raises(HTTPException, match="paid leave balances are exhausted"):
            _apply(db, admin, paid_employee, lop, date(2027, 1, 2), date(2027, 1, 3))

        fresh_employee = _employee(db, "LOPNEW1", "9432", doj=date(2026, 12, 28))
        # 40 days is above the old fixed 30-day limit and must be allowed.
        request = _apply(db, admin, fresh_employee, lop, date(2027, 1, 2), date(2027, 2, 10))
        assert request.status == "pending"

        balances = {
            row["leave_type_code"]: row
            for row in leave_balances(db, fresh_employee, 2027, reference_date=date(2027, 1, 2))
        }
        assert balances["LOP"]["unlimited"] is True
        assert balances["LOP"]["source"] == "unlimited"
        assert balances["LOP"]["quota"] == 0
    finally:
        db.close()


def test_contract_consultant_annual_leave_policy_has_no_carryover_or_cl_rh():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "AdminContractLeave", ALL_LEAVE_CODES)
        admin = _user(db, "admin-contract-leave", admin_role)
        consultant = _employee(db, "CONSULT24", "9451", doj=date(2026, 5, 6))
        consultant.employment_type = "Contract"
        consultant.contract_leave_days = 24
        staff = _employee(db, "CONTRACT18", "9452", doj=date(2026, 11, 24))
        staff.employment_type = "Contract"
        staff.contract_leave_days = 18
        db.flush()

        for employee, days in ((consultant, 24), (staff, 18)):
            balances = {
                row["leave_type_code"]: row
                for row in leave_balances(db, employee, 2027, reference_date=date(2027, 1, 2))
            }
            assert balances["EL"]["quota"] == days
            assert balances["EL"]["source"] == "contract"
            assert balances["CL"]["quota"] == 0
            assert balances["RH"]["quota"] == 0
            assert balances["LOP"]["unlimited"] is True

        earned = _leave_type(db, "EL")
        casual = _leave_type(db, "CL")
        # Contract annual leave is available immediately (no 1-year restriction).
        request = _apply(db, admin, staff, earned, date(2027, 1, 4), date(2027, 1, 5))
        assert request.status == "pending"
        with pytest.raises(HTTPException, match="not applicable to contract employees"):
            _apply(db, admin, staff, casual, date(2027, 1, 6), date(2027, 1, 6))
    finally:
        db.close()


def test_new_employee_el_after_one_year_and_no_rh_first_six_months():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "AdminServiceRule", ALL_LEAVE_CODES)
        admin = _user(db, "admin-service-rule", admin_role)
        employee = _employee(db, "NEWEL1", "9411", doj=date(2026, 5, 6))
        earned = _leave_type(db, "EL")

        with pytest.raises(HTTPException, match="after completing 1 year"):
            _apply(db, admin, employee, earned, date(2026, 12, 1), date(2026, 12, 1))
        with pytest.raises(HTTPException, match="after completing 1 year"):
            _apply(db, admin, employee, earned, date(2027, 5, 5), date(2027, 5, 5))

        one_year_leave = _apply(db, admin, employee, earned, date(2027, 5, 6), date(2027, 5, 6))
        assert one_year_leave.status == "pending"

        rh_employee = _employee(db, "NEWRH1", "9412", doj=date(2026, 11, 24))
        rh_type = _leave_type(db, "RH")
        before = RestrictedHoliday(
            name="RH before 6 months", holiday_date=date(2027, 5, 23),
            year=2027, is_active=True,
        )
        on_day = RestrictedHoliday(
            name="RH after 6 months", holiday_date=date(2027, 5, 24),
            year=2027, is_active=True,
        )
        db.add_all([before, on_day])
        db.flush()
        with pytest.raises(HTTPException, match="first 6 months"):
            _apply(db, admin, rh_employee, rh_type, before.holiday_date, before.holiday_date, rh_id=before.id)
        allowed = _apply(db, admin, rh_employee, rh_type, on_day.holiday_date, on_day.holiday_date, rh_id=on_day.id)
        assert allowed.status == "pending"

        balances = {
            row["leave_type_code"]: row
            for row in leave_balances(db, rh_employee, 2027, reference_date=date(2027, 5, 23))
        }
        assert balances["RH"]["quota"] == 0
        balances_after = {
            row["leave_type_code"]: row
            for row in leave_balances(db, rh_employee, 2027, reference_date=date(2027, 5, 24))
        }
        assert balances_after["RH"]["quota"] == 2
    finally:
        db.close()
