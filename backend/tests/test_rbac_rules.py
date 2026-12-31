import json
import pytest
from fastapi import HTTPException

from app.auth import hash_password, is_admin, is_hr, scoped_employee_ids, user_to_dict
from app.database import _sync_rbac_role_rules
from app.models import Employee, Role, RoleGroup, User
from app.permissions import ALL_CODES
from app.rbac import ROLE_RULES, effective_permissions
from app.routers import access
from app.schemas import (
    GroupCreate, GroupUpdate, RoleCreate, RoleUpdate, UserAssign, UserCreate,
)
from conftest import sample_db


def _role(db, name, permissions=None, is_system=False):
    role = Role(name=name, permissions=list(permissions or []), is_system=is_system)
    db.add(role)
    db.flush()
    return role


def _user(db, username, roles=(), groups=(), employee=None):
    user = User(
        username=username, password_hash=hash_password("pass123"), full_name=username,
        employee_id=employee.id if employee else None,
    )
    user.roles = list(roles)
    user.groups = list(groups)
    db.add(user)
    db.flush()
    return user


def test_payroll_officer_role_only_has_payroll_and_slip_permissions():
    expected = {"payroll.view", "payroll.manage", "payslip.view", "payslip.pdf"}
    assert set(ROLE_RULES["Payroll Officer"]) == expected

    _, Session = sample_db()
    db = Session()
    try:
        role = _role(db, "Payroll Officer", ROLE_RULES["Payroll Officer"], is_system=True)
        payroll_user = _user(db, "payroll-only", roles=[role])

        assert effective_permissions(payroll_user) == expected
        assert not is_admin(payroll_user)
        assert not is_hr(payroll_user)

        from app.auth import require
        payroll_gate = require("payroll.view", "payroll.manage")
        assert payroll_gate(payroll_user) is payroll_user
        for blocked in ("dashboard.view", "self.portal", "employee.view", "attendance.view",
                        "report.view", "leave.view", "access.view", "access.manage"):
            gate = require(blocked)
            with pytest.raises(HTTPException) as exc:
                gate(payroll_user)
            assert exc.value.status_code == 403
    finally:
        db.close()


def test_hr_manager_role_is_limited_to_documents_and_basic_employee_view():
    expected = {
        "dashboard.view", "employee.view", "document.view", "document.manage",
        "document.hr",
    }
    assert set(ROLE_RULES["HR Manager"]) == expected

    _, Session = sample_db()
    db = Session()
    try:
        role = _role(db, "HR Manager", ROLE_RULES["HR Manager"], is_system=True)
        hr_user = _user(db, "hr-only", roles=[role])
        assert effective_permissions(hr_user) == expected
        assert not is_admin(hr_user)
        assert is_hr(hr_user)

        from app.auth import require
        for allowed in ("dashboard.view", "employee.view", "document.view", "document.manage"):
            gate = require(allowed)
            assert gate(hr_user) is hr_user
        for blocked in (
            "employee.create", "employee.edit", "attendance.view", "attendance.manage",
            "report.view", "report.export", "leave.view", "leave.approve",
            "leave.verify", "leave.quota.manage", "shift.view", "shift.manage",
            "access.view", "access.manage", "payroll.view", "circular.manage",
            "letter.view", "letter.manage", "appraisal.manage", "self.portal",
        ):
            gate = require(blocked)
            with pytest.raises(HTTPException) as exc:
                gate(hr_user)
            assert exc.value.status_code == 403
    finally:
        db.close()


def test_builtin_role_rules_only_grant_admin_to_admin_role():
    assert set(ROLE_RULES["Admin"]) == set(ALL_CODES)
    for name, codes in ROLE_RULES.items():
        if name != "Admin":
            assert "access.manage" not in codes
            assert set(codes) <= set(ALL_CODES)


def test_permissions_and_admin_status_come_only_from_assigned_roles():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "Admin", ROLE_RULES["Admin"], is_system=True)
        employee_role = _role(db, "Employee", ROLE_RULES["Employee"] + ["bogus.code"])
        group = RoleGroup(name="Management", roles=[_role(db, "Manager", ROLE_RULES["Manager"])])
        db.add(group)
        employee = Employee(employee_code="RBAC001", first_name="Test", last_name="User")
        db.add(employee)
        db.flush()

        # Username alone never grants admin rights.
        plain_admin_name = _user(db, "admin", roles=[employee_role], employee=employee)
        assert not is_admin(plain_admin_name)
        assert "bogus.code" not in effective_permissions(plain_admin_name)
        assert not is_hr(plain_admin_name)
        assert scoped_employee_ids(db, plain_admin_name) == [employee.id]

        admin = _user(db, "boss", roles=[admin_role])
        assert is_admin(admin)
        assert effective_permissions(admin) == set(ALL_CODES)
        assert scoped_employee_ids(db, admin) is None

        other_employee = Employee(employee_code="RBAC002", first_name="Team", last_name="Lead")
        db.add(other_employee)
        db.flush()
        grouped = _user(db, "team-lead", groups=[group], employee=other_employee)
        assert not is_admin(grouped)
        assert "leave.manager_approve" in effective_permissions(grouped)
        assert user_to_dict(grouped)["effective_roles"][0]["name"] == "Manager"
        assert user_to_dict(grouped)["is_admin"] is False

        # No broad role and no employee link -> empty scope, not all employees.
        no_role = _user(db, "nobody")
        assert scoped_employee_ids(db, no_role) == []
    finally:
        db.close()


def test_sync_role_rules_restores_builtins_and_drops_unknown_codes():
    target_engine, Session = sample_db()
    db = Session()
    try:
        role = _role(db, "HR Manager", ["unknown.code"])
        custom = _role(db, "Custom", ["dashboard.view", "unknown.code"])
        db.commit()
        _sync_rbac_role_rules(target_engine)
        db.expire_all()
        assert set(db.get(Role, role.id).permissions) == set(ROLE_RULES["HR Manager"])
        assert db.get(Role, custom.id).permissions == ["dashboard.view"]
    finally:
        db.close()


def test_non_admin_access_manager_cannot_grant_admin_or_create_admin_role():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "Admin", ALL_CODES, is_system=True)
        employee_role = _role(db, "Employee", ROLE_RULES["Employee"])
        manager_role = _role(db, "AccessManager", ["access.manage", "access.view"])
        full_access = RoleGroup(name="Full Access", roles=[admin_role])
        plain_group = RoleGroup(name="Staff", roles=[employee_role])
        db.add(full_access)
        db.add(plain_group)
        actor = _user(db, "delegated", roles=[manager_role])
        target = _user(db, "target", roles=[employee_role])
        db.commit()

        with pytest.raises(HTTPException) as exc:
            access.assign_roles(
                target.id, UserAssign(role_ids=[admin_role.id], group_ids=[]), db, actor,
            )
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            access.assign_roles(
                target.id, UserAssign(role_ids=[], group_ids=[full_access.id]), db, actor,
            )
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            access.create_user(
                UserCreate(username="new-admin", password="pass123", role_ids=[admin_role.id]), db, actor,
            )
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            access.create_role(
                RoleCreate(name="Super Admin", permissions=["access.manage"]), db, actor,
            )
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            access.create_group(
                GroupCreate(name="Elevated", role_ids=[admin_role.id]), db, actor,
            )
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            access.update_group(
                plain_group.id, GroupUpdate(role_ids=[admin_role.id]), db, actor,
            )
        assert exc.value.status_code == 403

        # Allowed assignment resolves only explicitly requested roles.
        updated = access.assign_roles(
            target.id, UserAssign(role_ids=[employee_role.id], group_ids=[plain_group.id]), db, actor,
        )
        assert [r["name"] for r in updated["roles"]] == ["Employee"]
        assert [r["name"] for r in updated["effective_roles"]] == ["Employee"]

        with pytest.raises(HTTPException) as exc:
            access.assign_roles(
                target.id, UserAssign(role_ids=[99999], group_ids=[]), db, actor,
            )
        assert exc.value.status_code == 400
    finally:
        db.close()


def test_admin_assignments_validate_permissions_and_prevent_self_lockout():
    _, Session = sample_db()
    db = Session()
    try:
        admin_role = _role(db, "Admin", ALL_CODES, is_system=True)
        employee_role = _role(db, "Employee", ROLE_RULES["Employee"])
        admin = _user(db, "admin", roles=[admin_role])
        other = _user(db, "other", roles=[admin_role])
        db.commit()

        with pytest.raises(HTTPException) as exc:
            access.create_role(
                RoleCreate(name="Bad", permissions=["not.a.permission"]), db, admin,
            )
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            access.update_role(
                admin_role.id, RoleUpdate(permissions=["dashboard.view"]), db, admin,
            )
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            access.update_role(admin_role.id, RoleUpdate(name="Root"), db, admin)
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            access.assign_roles(
                admin.id, UserAssign(role_ids=[employee_role.id], group_ids=[]), db, admin,
            )
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            access.delete_user(admin.id, db, admin)
        assert exc.value.status_code == 400

        removed = access.delete_user(other.id, db, admin)
        assert removed is None
    finally:
        db.close()
