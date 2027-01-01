import io
from datetime import date, datetime

from openpyxl import load_workbook

from app.models import Department, Employee, LeaveRequest, LeaveType, Role, User
from app.routers import leaves as leaves_router
from conftest import sample_db


def _admin(db):
    role = Role(name="ReckonerAdmin", permissions=["leave.quota.manage", "leave.view"])
    db.add(role)
    db.flush()
    user = User(username="reckoner-admin", password_hash="x", full_name="Reckoner Admin")
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def test_ready_reckoner_summary_register_and_xlsx_export():
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        cl = db.query(LeaveType).filter(LeaveType.code == "CL").first()
        el = db.query(LeaveType).filter(LeaveType.code == "EL").first()
        dept = Department(name="Accounts", code="ACC")
        db.add(dept)
        db.flush()
        regular = Employee(
            employee_code="RR001", first_name="Regular", last_name="Employee",
            department_id=dept.id, date_of_joining=date(2024, 1, 15),
            employment_type="Permanent", staff_category="Employee",
            status="active", device_user_id="9801",
        )
        consultant = Employee(
            employee_code="RR002", first_name="Consultant", last_name="Doctor",
            date_of_joining=date(2024, 1, 15), employment_type="Contract",
            contract_end_date=date(2027, 12, 31), staff_category="Consultant",
            status="active", device_user_id="9802",
        )
        new_joiner = Employee(
            employee_code="RR003", first_name="New", last_name="Joiner",
            date_of_joining=date(2026, 5, 6), employment_type="Permanent",
            staff_category="Employee", status="active", device_user_id="9803",
        )
        db.add_all([regular, consultant, new_joiner])
        db.flush()
        db.add_all([
            LeaveRequest(
                employee_id=regular.id, leave_type_id=cl.id,
                from_date=date(2026, 11, 2), to_date=date(2026, 11, 3),
                status="approved", reason="Family function", is_full_day=True,
                approved_by=admin.id, final_approved_by=admin.id,
                final_approved_at=datetime(2026, 11, 1, 10, 0),
            ),
            LeaveRequest(
                employee_id=regular.id, leave_type_id=cl.id,
                from_date=date(2026, 12, 1), to_date=date(2026, 12, 1),
                status="pending", reason="Pending leave", is_full_day=True,
            ),
        ])
        db.commit()

        data = leaves_router.ready_reckoner(2026, "json", db, admin)
        assert data["year"] == 2026
        summary = {row["staff_id"]: row for row in data["summary"]}
        assert summary["RR001"]["category"] == "Employee"
        assert summary["RR001"]["cl_entitled"] == 12
        assert summary["RR001"]["cl_taken"] == 2
        assert summary["RR001"]["cl_balance"] == 10
        assert summary["RR001"]["overall_status"] == "Active"
        assert summary["RR002"]["category"] == "Consultant"

        # New employee rules are reflected in entitlements.
        assert summary["RR003"]["cl_entitled"] == 7
        assert summary["RR003"]["el_entitled"] == 0
        assert summary["RR003"]["rh_entitled"] == 2

        register = [
            row for row in data["register"]
            if row["staff_id"] in {"RR001", "RR002", "RR003"}
        ]
        assert len(register) == 2
        assert {row["approval_status"] for row in register} == {"Approved", "Pending"}
        approved_row = next(row for row in register if row["approval_status"] == "Approved")
        assert approved_row["staff_id"] == "RR001"
        assert approved_row["days"] == 2
        assert approved_row["approved_by"] == "Reckoner Admin"

        response = leaves_router.ready_reckoner(2026, "xlsx", db, admin)
        assert response.status_code == 200
        assert "VIIO_HR_Ready_Reckoner_Leave_Summary_2026.xlsx" in response.headers["Content-Disposition"]
        book = load_workbook(io.BytesIO(response.body), data_only=True)
        assert book.sheetnames == ["HR Ready Reckoner", "Employee Master", "Leave Register", "Leave Summary"]
        summary_sheet = book["Leave Summary"]
        headers = [cell.value for cell in summary_sheet[1]]
        assert headers == [
            "Staff ID", "Full Name", "Category", "Department",
            "CL Entitled", "CL Taken", "CL Balance", "EL Entitled", "EL Taken", "EL Balance",
            "RH Entitled", "RH Taken", "RH Balance", "Overall Status",
        ]
        rows = list(summary_sheet.iter_rows(min_row=2, values_only=True))
        by_id = {row[0]: row for row in rows}
        assert {"RR001", "RR002", "RR003"} <= set(by_id)
        rr001 = by_id["RR001"]
        assert rr001[4:7] == (12, 2, 10)
        register_sheet = book["Leave Register"]
        register_rows = list(register_sheet.iter_rows(min_row=2, values_only=True))
        assert sum(1 for row in register_rows if row[1] == "RR001") == 2
    finally:
        db.close()
