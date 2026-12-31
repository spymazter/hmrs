from app.auth import hash_password
from app.models import Employee, Role, User
from app.rbac import ROLE_RULES
from app.routers import employees as employees_router
from conftest import sample_db


def test_basic_employee_viewers_cannot_see_salary_statutory_or_bank_fields():
    _, Session = sample_db()
    db = Session()
    try:
        target = Employee(
            employee_code="VIS001", first_name="Sensitive", last_name="Person",
            phone="9999999999", ctc=950000, pf_number="PF123",
            uan="UAN123", pan_number="ABCDE1234F", bank_account="123456789",
            bank_ifsc="HDFC0000001",
        )
        db.add(target)
        db.flush()
        hr_role = Role(name="HR Manager", permissions=ROLE_RULES["HR Manager"], is_system=True)
        admin_role = Role(name="Admin", permissions=ROLE_RULES["Admin"], is_system=True)
        employee_role = Role(name="Employee", permissions=ROLE_RULES["Employee"], is_system=True)
        db.add_all([hr_role, admin_role, employee_role])
        db.flush()
        hr_user = User(
            username="hr-view", password_hash=hash_password("pass"),
            full_name="HR Viewer", roles=[hr_role],
        )
        admin = User(
            username="admin-view", password_hash=hash_password("pass"),
            full_name="Admin Viewer", roles=[admin_role],
        )
        own_user = User(
            username="self-view", password_hash=hash_password("pass"),
            full_name="Self Viewer", roles=[employee_role], employee_id=target.id,
        )
        db.add_all([hr_user, admin, own_user])
        db.commit()

        listing = employees_router.list_employees(
            search="VIS001", department_id=None, status=None, skip=0, limit=10,
            db=db, user=hr_user,
        )
        assert listing["total"] == 1
        row = listing["items"][0]
        assert row["phone"] == "9999999999"
        for field in employees_router.EMPLOYEE_SENSITIVE_FIELDS:
            assert row[field] is None

        redacted = employees_router.get_employee(target.id, db, hr_user)
        assert redacted["pf_number"] is None
        assert redacted["bank_account"] is None

        visible = employees_router.get_employee(target.id, db, admin)
        assert visible["pf_number"] == "PF123"
        assert visible["bank_account"] == "123456789"

        own = employees_router.get_employee(target.id, db, own_user)
        assert own["pf_number"] == "PF123"
    finally:
        db.close()
