from datetime import date, timedelta

import pytest
from fastapi import HTTPException

from app.models import Employee, Role, User
from app.routers import employees as employees_router, notifications
from app.schemas import EmployeeCreate
from conftest import sample_db


def _user(db, username, employee=None, role_name="Employee", permissions=None):
    role = db.query(Role).filter(Role.name == role_name).first()
    if role is None:
        role = Role(name=role_name, permissions=list(permissions or []))
        db.add(role)
        db.flush()
    user = User(
        username=username, password_hash="x", full_name=username,
        employee_id=employee.id if employee else None,
    )
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def test_contract_renewal_notifications_are_visible_to_employee_and_hr():
    _, Session = sample_db()
    db = Session()
    try:
        today = date.today()
        due = Employee(
            employee_code="CON001", first_name="Contract", last_name="Due",
            date_of_joining=today - timedelta(days=200),
            employment_type="Contract", contract_end_date=today + timedelta(days=20),
            status="active", device_user_id="9501",
        )
        expired = Employee(
            employee_code="CON002", first_name="Contract", last_name="Expired",
            date_of_joining=today - timedelta(days=300),
            employment_type="Contract", contract_end_date=today - timedelta(days=3),
            status="active", device_user_id="9502",
        )
        future = Employee(
            employee_code="CON003", first_name="Contract", last_name="Far",
            date_of_joining=today - timedelta(days=30),
            employment_type="Contract", contract_end_date=today + timedelta(days=120),
            status="active", device_user_id="9503",
        )
        permanent = Employee(
            employee_code="PER001", first_name="Permanent", last_name="Staff",
            date_of_joining=today - timedelta(days=400),
            employment_type="Permanent", status="active", device_user_id="9504",
        )
        db.add_all([due, expired, future, permanent])
        db.flush()
        staff_user = _user(db, "contract-staff", due)
        other_user = _user(db, "other-staff", expired)
        hr_user = _user(db, "hr-contract", role_name="HR Manager", permissions=["employee.view"])
        db.commit()

        own = notifications.list_notifications(db, staff_user)
        assert own["count"] == 1
        item = own["items"][0]
        assert item["employee_id"] == due.id
        assert item["is_self"] is True
        assert item["days_remaining"] == 20
        assert item["status"] == "upcoming"

        expired_view = notifications.list_notifications(db, other_user)
        assert expired_view["count"] == 1
        assert expired_view["items"][0]["employee_id"] == expired.id
        assert expired_view["items"][0]["status"] == "expired"
        assert expired_view["items"][0]["severity"] == "danger"

        hr = notifications.list_notifications(db, hr_user)
        assert hr["count"] == 2
        assert {row["employee_id"] for row in hr["items"]} == {due.id, expired.id}
        assert future.id not in {row["employee_id"] for row in hr["items"]}
        assert permanent.id not in {row["employee_id"] for row in hr["items"]}

        super_user = _user(
            db, "super-contract", role_name="SuperManagerView",
            permissions=["leave.final_approve"],
        )
        super_view = notifications.list_notifications(db, super_user)
        assert super_view["count"] == 2
        assert {row["employee_id"] for row in super_view["items"]} == {due.id, expired.id}
    finally:
        db.close()


def test_employee_contract_fields_require_end_date():
    _, Session = sample_db()
    db = Session()
    try:
        role = Role(name="EmpCreator", permissions=["employee.create", "employee.edit"])
        db.add(role)
        db.flush()
        admin = User(username="emp-creator", password_hash="x", full_name="Creator")
        admin.roles = [role]
        db.add(admin)
        db.flush()

        with pytest.raises(HTTPException) as exc:
            employees_router.create_employee(
                EmployeeCreate(
                    employee_code="CON010", first_name="No", last_name="EndDate",
                    employment_type="Contract",
                ),
                db, admin,
            )
        assert exc.value.status_code == 400

        created = employees_router.create_employee(
            EmployeeCreate(
                employee_code="CON011", first_name="Has", last_name="EndDate",
                employment_type="contract", contract_end_date=date(2027, 3, 31),
            ),
            db, admin,
        )
        assert created.employment_type == "Contract"
        assert created.contract_end_date == date(2027, 3, 31)
    finally:
        db.close()
