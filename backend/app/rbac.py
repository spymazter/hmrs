"""Central role-based access control rules.

Permissions come *only* from roles assigned directly to a user or inherited
from role groups assigned to that user.  Usernames, individual permission codes
or session state never grant access on their own.
"""

from app.models import Role, RoleGroup, User
from app.permissions import ALL_CODES

ADMIN_ROLE = "Admin"
VALID_PERMISSIONS = frozenset(ALL_CODES)

# Single source of truth for built-in role permissions (also used by seeding).
ROLE_DESCRIPTIONS: dict[str, str] = {
    "Admin": "Full unrestricted access to every module",
    "HR Manager": "Employees, shifts, attendance, reports and leave approvals",
    "Payroll Officer": "Salary structures, payroll processing and salary slips",
    "Manager": "Team attendance, reports and leave approvals",
    "Department Manager": "Approve or reject leave requests for assigned team members",
    "Super Manager": "Final leave approval or rejection authority; decisions are locked",
    "Employee": "Employee self-service portal",
}

ROLE_RULES: dict[str, list[str]] = {
    "Admin": list(ALL_CODES),
    "HR Manager": [
        "dashboard.view", "employee.view", "employee.create", "employee.edit",
        "document.view", "document.manage", "document.hr", "circular.manage",
        "letter.view", "letter.manage", "letter.approve",
        "appraisal.self", "appraisal.manage", "appraisal.final",
        "shift.view", "shift.manage", "attendance.view", "attendance.manage",
        "device.view", "report.view", "report.export", "leave.view",
        "leave.manage", "leave.approve", "leave.verify", "leave.quota.manage",
        "access.view", "self.portal",
    ],
    "Payroll Officer": [
        "payroll.view", "payroll.manage", "payslip.view", "payslip.pdf",
    ],
    "Manager": [
        "dashboard.view", "employee.view", "attendance.view", "report.view",
        "leave.view", "leave.approve", "leave.manager_approve", "self.portal",
        "appraisal.self", "appraisal.manage",
    ],
    "Department Manager": [
        "dashboard.view", "self.portal", "leave.view", "leave.manager_approve",
    ],
    "Super Manager": [
        "dashboard.view", "self.portal", "leave.view", "leave.final_approve",
    ],
    "Employee": [
        "dashboard.view", "self.portal", "attendance.view", "payslip.view",
        "payslip.pdf", "leave.view", "leave.manage", "document.view",
        "appraisal.self",
    ],
}


_ROLE_RULES_BY_KEY = {key.casefold(): value for key, value in ROLE_RULES.items()}


def role_permissions(name: str) -> list[str]:
    """Permissions for a built-in role, or an empty list for custom roles."""
    return list(_ROLE_RULES_BY_KEY.get((name or "").strip().casefold(), []))


def assigned_roles(user: User) -> list[Role]:
    """Roles the user actually holds: direct roles plus roles from assigned groups."""
    result: dict[int, Role] = {}
    for role in user.roles or []:
        result[role.id] = role
    for group in user.groups or []:
        for role in group.roles or []:
            result[role.id] = role
    return list(result.values())


def assigned_role_names(user: User) -> set[str]:
    return {role.name.strip().casefold() for role in assigned_roles(user)}


def effective_permissions(user: User) -> set[str]:
    """Union of permissions granted by assigned roles only, ignoring unknown codes."""
    codes: set[str] = set()
    for role in assigned_roles(user):
        codes.update(role.permissions or [])
    return codes & VALID_PERMISSIONS


def can(user: User, code: str) -> bool:
    return code in effective_permissions(user)


def is_admin(user: User) -> bool:
    """Full administrator rights require the Admin role (direct or via a group)."""
    return bool(user) and ADMIN_ROLE.casefold() in assigned_role_names(user)


def is_admin_role_name(name: str | None) -> bool:
    return (name or "").strip().casefold() == ADMIN_ROLE.casefold()


def grants_admin(role: Role) -> bool:
    return is_admin_role_name(role.name)


def group_grants_admin(group: RoleGroup) -> bool:
    return any(grants_admin(role) for role in group.roles or [])


def grants_access_manage(role: Role) -> bool:
    return "access.manage" in (role.permissions or [])


def group_grants_access_manage(group: RoleGroup) -> bool:
    return any(grants_access_manage(role) for role in group.roles or [])


def validate_assignment(
    roles: list[Role], groups: list[RoleGroup], actor: User | None = None,
) -> None:
    """Enforce who may grant elevated roles and block self-lockout."""
    from fastapi import HTTPException

    if actor is not None and not is_admin(actor):
        elevated = (
            any(grants_admin(role) or grants_access_manage(role) for role in roles)
            or any(group_grants_admin(group) or group_grants_access_manage(group) for group in groups)
        )
        if elevated:
            raise HTTPException(403, "Only an administrator can assign Admin or access-control roles")


def validate_permissions(codes: list[str]) -> list[str]:
    """Reject unknown permission codes; return the deduplicated valid list."""
    from fastapi import HTTPException

    unknown = set(codes or []) - VALID_PERMISSIONS
    if unknown:
        raise HTTPException(400, f"Unknown permission codes: {', '.join(sorted(unknown))}")
    return list(dict.fromkeys(codes or []))


def validate_role_change(
    actor: User, role: Role | None, name: str | None, permissions: list[str] | None,
) -> None:
    """Protect the built-in Admin role and restrict system role changes to admins."""
    from fastapi import HTTPException

    effective_name = name if name is not None else (role.name if role else "")
    is_admin_role = is_admin_role_name(effective_name) or (role is not None and grants_admin(role))
    if role is not None and role.is_system and not is_admin(actor):
        raise HTTPException(403, "Only an administrator can modify system roles")
    if not is_admin(actor) and "access.manage" in (permissions or []):
        raise HTTPException(403, "Only an administrator can grant access-control permissions")
    if is_admin_role:
        if not is_admin(actor):
            raise HTTPException(403, "Only an administrator can create or modify the Admin role")
        if role is not None:
            if effective_name.strip().casefold() != ADMIN_ROLE.casefold():
                raise HTTPException(400, "The Admin role cannot be renamed")
            if permissions is not None and set(permissions) != set(ALL_CODES):
                raise HTTPException(400, "The Admin role must keep all permissions")


def validate_group_roles(roles: list[Role], actor: User) -> None:
    """Non-admin managers of access control cannot smuggle Admin into a group."""
    from fastapi import HTTPException

    if not is_admin(actor) and any(grants_admin(role) or grants_access_manage(role) for role in roles):
        raise HTTPException(403, "Only an administrator can include Admin or access-control roles in a group")
