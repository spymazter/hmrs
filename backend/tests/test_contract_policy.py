from datetime import date

from app.models import AuditLog, Employee, Role, User
from app.routers import leaves as leaves_router
from app.services.leave_workflow import leave_balances
from conftest import sample_db


def test_contract_policy_management_updates_leave_and_biometric_exception():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = Role(name="Admin", permissions=["leave.quota.manage", "leave.final_approve"])
        db.add(admin_role)
        db.flush()
        admin = User(username="policy-admin", full_name="Policy Admin", password_hash="x")
        admin.roles = [admin_role]
        db.add(admin)
        db.flush()
        employee = Employee(
            employee_code="CP001", first_name="Contract", last_name="Doktor",
            employment_type="Contract", contract_leave_days=24, status="active",
            device_user_id="9901",
        )
        db.add(employee)
        db.commit()

        rows = leaves_router.list_contract_policies(db, admin)
        assert any(row["employee_code"] == "CP001" for row in rows)

        updated = leaves_router.update_contract_policy(
            employee.id,
            leaves_router.ContractPolicyUpdate(
                employment_type="Contract",
                contract_leave_days=18,
                contract_end_date=date(2027, 12, 31),
                biometric_exempt=True,
                biometric_exempt_note="Does not punch device",
            ),
            db, admin,
        )
        assert updated["contract_leave_days"] == 18
        assert updated["biometric_exempt"] is True
        assert updated["biometric_exempt_note"] == "Does not punch device"
        assert updated["contract_end_date"] == "2027-12-31"
        assert db.query(AuditLog).filter(AuditLog.action == "employee.contract_policy.updated").count() == 1

        balances = {
            row["leave_type_code"]: row
            for row in leave_balances(db, employee, 2027, reference_date=date(2027, 1, 2))
        }
        assert balances["EL"]["quota"] == 18
        assert balances["CL"]["quota"] == 0
        assert balances["RH"]["quota"] == 0
    finally:
        db.close()
