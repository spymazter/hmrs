"""Idempotently configure the two-level leave reporting hierarchy and manager logins.

Run inside the HRMS container:

    python /app/scripts/setup_leave_hierarchy.py
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func

from app.auth import hash_password
from app.config import settings
from app.database import SessionLocal
from app.models import Employee, Role, User
from app.rbac import ROLE_DESCRIPTIONS, role_permissions

TEMP_PASSWORD = "Welcome@123!"

SUPER_CODE = "DEV-622"  # Prabhushankar Gowda

# Departmental managers: employee code -> (login username, display name)
MANAGERS = {
    "DEV-308": ("asha", "Asha M."),
    "DEV-314": ("sindhu", "Dr Sindhu B. S."),
    "DEV-665": ("geetha", "Geetha"),
    "DEV-289": ("indira", "Indira Rao"),
    "EMP004": ("suma", "V. N. Suma Manjunath"),
    "DEV-690": ("arun", "Arun Kumar S. T."),
    "DEV-426": ("bhargavi", "Dr Bhargavi Murali"),
    "DEV-698": ("vandana", "Vandana Sayra"),
}

MANAGER_DEPARTMENTS = {
    "DEV-308": ("House Keeping", "Driver", "Reception"),
    "DEV-314": (),
    "DEV-665": ("OT",),
    "DEV-289": ("Accounts",),
    "EMP004": ("CONSELLING",),
    "DEV-690": ("CLINICAL TRIAL",),
    "DEV-426": ("COLLEGE",),
    "DEV-698": ("Consultant", "Ophtometrist"),
    "DEV-622": ("NURSING", "LAB", "IT department", "Pharmacy", "PROSTHESIS"),
}

MANAGER_DESIGNATIONS = {
    "DEV-308": ("Billing Asst", "OT Stores Assistant"),
    "DEV-314": ("Patient Care Assistant",),
    "DEV-665": (),
    "DEV-289": (),
    "EMP004": (),
    "DEV-690": (),
    "DEV-426": (),
    "DEV-698": (),
    "DEV-622": ("Laboratory Technician",),
}


def _norm(value: str | None) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _ensure_role(db, name: str) -> Role:
    role = db.query(Role).filter(func.lower(Role.name) == name.lower()).first()
    if not role:
        role = Role(
            name=name,
            description=ROLE_DESCRIPTIONS.get(name, ""),
            permissions=role_permissions(name),
            is_system=True,
        )
        db.add(role)
        db.flush()
    return role


def _ensure_manager_user(db, employee: Employee, username: str, role: Role, keep_roles=()):
    user = (
        db.query(User).filter(func.lower(User.username) == username.lower()).first()
        or db.query(User).filter(User.employee_id == employee.id).first()
    )
    created = False
    if not user:
        user = User(
            username=username,
            email=None,
            full_name=employee.full_name,
            password_hash=hash_password(TEMP_PASSWORD),
            employee_id=employee.id,
            is_active=True,
            must_change_password=settings.FORCE_NEW_USER_PASSWORD_RESET,
            profile_completed=not settings.FORCE_NEW_USER_PASSWORD_RESET,
        )
        db.add(user)
        db.flush()
        created = True
    else:
        user.employee_id = employee.id
        user.is_active = True
        if not settings.FORCE_NEW_USER_PASSWORD_RESET:
            user.must_change_password = False
            user.profile_completed = True
    current = {r.name.casefold(): r for r in user.roles}
    for keep in keep_roles:
        current.setdefault(keep.name.casefold(), keep)
    current[role.name.casefold()] = role
    user.roles = list(current.values())
    return user, created


def main() -> int:
    db = SessionLocal()
    try:
        employees = {e.employee_code: e for e in db.query(Employee).all()}
        employee_by_id = {e.id: e for e in employees.values()}
        missing = [code for code in (SUPER_CODE, *MANAGERS) if code not in employees]
        if missing:
            print("Missing manager employee codes:", ", ".join(missing))
            return 1

        super_employee = employees[SUPER_CODE]
        managers = {code: employees[code] for code in MANAGERS}
        manager_ids = {e.id for e in managers.values()} | {super_employee.id}

        # Make sure the two new roles exist.
        dept_role = _ensure_role(db, "Department Manager")
        super_role = _ensure_role(db, "Super Manager")
        admin_role = _ensure_role(db, "Admin")

        # Every departmental manager reports to Prabhushankar.
        super_employee.manager_id = None
        for employee in managers.values():
            employee.manager_id = super_employee.id

        counts = Counter()

        def assign(employee: Employee | None, manager_code: str, label: str) -> None:
            if not employee or employee.id in manager_ids:
                return
            manager = employees[manager_code]
            if employee.manager_id == manager.id:
                return
            employee.manager_id = manager.id
            counts[manager_code] += 1

        # Assign employees by department (exact department names).
        dept_index: dict[str, list[Employee]] = {}
        for employee in employees.values():
            if employee.department:
                dept_index.setdefault(_norm(employee.department.name), []).append(employee)
        for manager_code, department_names in MANAGER_DEPARTMENTS.items():
            for dept_name in department_names:
                for employee in dept_index.get(_norm(dept_name), []):
                    assign(employee, manager_code, f"dept:{dept_name}")

        # Assign employees by designation for role-based teams.
        desig_index: dict[str, list[Employee]] = {}
        for employee in employees.values():
            if employee.designation:
                desig_index.setdefault(_norm(employee.designation.name), []).append(employee)
        for manager_code, designation_names in MANAGER_DESIGNATIONS.items():
            for designation_name in designation_names:
                for employee in desig_index.get(_norm(designation_name), []):
                    assign(employee, manager_code, f"desig:{designation_name}")

        # Housekeepers without a department belong to House Keeping (Asha).
        for employee in employees.values():
            if (
                employee.id not in manager_ids
                and employee.department is None
                and employee.designation
                and _norm(employee.designation.name) == "housekeeper"
            ):
                assign(employee, "DEV-308", "desig:Housekeeper")

        # Counseling designations outside OT report to Suma.
        for employee in employees.values():
            if employee.id in manager_ids or not employee.designation:
                continue
            desig = _norm(employee.designation.name)
            dept = _norm(employee.department.name) if employee.department else ""
            if "counsellor" in desig and dept != "ot":
                assign(employee, "EMP004", "desig:Counsellor")

        # Vandana also manages all optometrists/consultants outside the Consultant department.
        for employee in employees.values():
            if employee.id in manager_ids or not employee.designation:
                continue
            desig = _norm(employee.designation.name)
            if desig.startswith("optometrist") or (
                desig == "consultant"
            ):
                assign(employee, "DEV-698", "desig:Consultant/Optometrist")

        # Laboratory technicians without a department belong to LAB (Prabhu).
        for employee in employees.values():
            if employee.id in manager_ids or employee.department or not employee.designation:
                continue
            if "laboratory technician" in _norm(employee.designation.name):
                assign(employee, SUPER_CODE, "desig:Laboratory Technician")

        # Create/update manager login accounts.
        created_users = []
        updated_users = []
        for code, (username, _display) in MANAGERS.items():
            employee = employees[code]
            keep = [admin_role] if username == "asha" else []
            if code == "DEV-308":
                user, created = _ensure_manager_user(
                    db, employee, username, dept_role, keep_roles=[admin_role],
                )
            else:
                user, created = _ensure_manager_user(db, employee, username, dept_role)
            (created_users if created else updated_users).append(username)
        super_user, super_created = _ensure_manager_user(
            db, super_employee, "prabhushankar", super_role, keep_roles=[admin_role],
        )
        (created_users if super_created else updated_users).append("prabhushankar")

        db.commit()

        print("Roles ensured: Department Manager, Super Manager")
        print("Managers reporting to", super_employee.full_name, ":", ", ".join(
            f"{e.full_name} ({e.employee_code})" for e in managers.values()
        ))
        print("Direct-report counts:", dict(counts))
        print("Users created:", ", ".join(created_users) or "none")
        print("Users updated:", ", ".join(updated_users) or "none")
        print("Temporary password for new accounts:", TEMP_PASSWORD)

        unassigned = [
            e for e in employees.values()
            if e.manager_id is None and e.id not in manager_ids
            and e.status == "active"
        ]
        print("Unassigned active employees:", len(unassigned))
        by_dept = Counter(
            (e.department.name if e.department else "(no department)")
            for e in unassigned
        )
        print("Unassigned by department:", dict(by_dept))
        for dept_name in ("PRO", "Telephone", "Security", "PROJECT", "OPD", "(no department)"):
            examples = [
                f"{e.employee_code} {e.full_name}"
                for e in unassigned
                if (e.department.name if e.department else "(no department)") == dept_name
            ][:8]
            if examples:
                print(f"  {dept_name}: {', '.join(examples)}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
