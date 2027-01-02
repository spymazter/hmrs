from datetime import date

import pytest
from fastapi import HTTPException

from app.models import AttendanceRecord, Department, Designation, Employee, Role, User
from app.routers.dashboard import department_headcount
from conftest import sample_db


def _role(db, name):
    role = Role(name=name, permissions=[])
    db.add(role)
    db.flush()
    return role


def _user(db, username, role_name):
    user = User(username=username, password_hash="x", full_name=username)
    user.roles = [_role(db, role_name)]
    db.add(user)
    db.flush()
    return user


def _employee(db, code, department, designation=None, status="active"):
    employee = Employee(
        employee_code=code, first_name=code, last_name="Staff",
        department_id=department.id if department else None,
        designation_id=designation.id if designation else None,
        status=status,
    )
    db.add(employee)
    db.flush()
    return employee


def test_department_headcount_is_admin_and_super_manager_only():
    _, Session = sample_db()
    db = Session()
    try:
        dept = Department(name="LED Headcount Dept", code="LEDHD")
        db.add(dept)
        db.flush()
        designation = Designation(name="Staff Nurse", department_id=dept.id)
        student_designation = Designation(name="Student", department_id=dept.id)
        db.add_all([designation, student_designation])
        db.flush()

        present = _employee(db, "LED001", dept, designation)
        half_day = _employee(db, "LED002", dept, designation)
        on_leave = _employee(db, "LED003", dept, designation)
        absent = _employee(db, "LED004", dept, designation)
        not_marked = _employee(db, "LED005", dept, designation)
        student = _employee(db, "LED006", dept, student_designation)
        inactive = _employee(db, "LED007", dept, designation, status="inactive")
        placeholder = Employee(
            employee_code="LED008", first_name="NN-9008", last_name="",
            department_id=dept.id, designation_id=designation.id, status="active",
        )
        db.add(placeholder)
        db.flush()
        today = date.today()
        for employee, status in (
            (present, "present"), (half_day, "half_day"), (on_leave, "leave"),
            (absent, "absent"), (student, "present"), (inactive, "present"),
            (placeholder, "absent"),
        ):
            db.add(AttendanceRecord(employee_id=employee.id, record_date=today, status=status))
        db.commit()

        admin = _user(db, "led-admin", "Admin")
        super_manager = _user(db, "led-super", "Super Manager")
        hr = _user(db, "led-hr", "HR Manager")
        manager = _user(db, "led-manager", "Manager")
        employee_user = _user(db, "led-employee", "Employee")

        for allowed in (admin, super_manager):
            data = department_headcount(db, allowed)
            row = next(item for item in data["departments"] if item["department_id"] == dept.id)
            assert row["total"] == 6
            assert row["available"] == 2
            assert row["present"] == 1
            assert row["half_day"] == 1
            assert row["on_leave"] == 1
            assert row["absent"] == 2
            assert row["not_marked"] == 1
            assert row["hidden_not_available"] == 1
            assert {person["employee_code"] for person in row["available_staff"]} == {"LED001", "LED002"}
            assert {person["employee_code"] for person in row["not_available_staff"]} == {"LED003", "LED004", "LED005"}
            assert all(person["employee_code"] != "LED006" for person in data["totals"]["available_staff"] + data["totals"]["not_available_staff"])
            assert data["totals"]["available_staff"]
            assert data["totals"]["not_available_staff"]

        for blocked in (hr, manager, employee_user):
            with pytest.raises(HTTPException) as exc:
                department_headcount(db, blocked)
            assert exc.value.status_code == 403
    finally:
        db.close()


def test_department_headcount_excludes_biometric_exempt_employees():
    _, Session = sample_db()
    db = Session()
    try:
        dept = Department(name="Exempt Dept", code="EXEMPT")
        db.add(dept)
        db.flush()
        counted = _employee(db, "EX001", dept)
        exempt = _employee(db, "EX002", dept)
        exempt.biometric_exempt = True
        db.flush()
        db.commit()
        admin = _user(db, "exempt-admin", "Admin")
        data = department_headcount(db, admin)
        row = next(item for item in data["departments"] if item["department_id"] == dept.id)
        assert row["total"] == 1
        assert {person["employee_code"] for person in row["not_available_staff"]} == {"EX001"}
    finally:
        db.close()
