from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Employee, Role, RoleGroup, User
from app.rbac import assigned_roles, assigned_role_names, can, effective_permissions, is_admin

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_access_token(user_id: int, remember: bool = False) -> str:
    if remember:
        expire = datetime.now(timezone.utc) + timedelta(days=settings.REMEMBER_ME_DAYS)
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=settings.SESSION_TIMEOUT_MINUTES)
    payload = {
        "sub": str(user_id),
        "exp": expire,
        "iat": datetime.now(timezone.utc),
        "remember": bool(remember),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


def session_max_age(remember: bool = False) -> int:
    if remember:
        return settings.REMEMBER_ME_DAYS * 24 * 60 * 60
    return settings.SESSION_TIMEOUT_MINUTES * 60


def set_session_cookie(response: Response, token: str, remember: bool = False) -> None:
    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=token,
        max_age=session_max_age(remember),
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="strict",
    )


def _extract_token(
    request: Request,
    bearer: str | None = Depends(oauth2_scheme),
) -> str | None:
    """Prefer Authorization: Bearer (API clients); otherwise use the secure cookie."""
    return bearer or request.cookies.get(settings.SESSION_COOKIE_NAME)


def is_hr(user: User) -> bool:
    """HR/admin access to confidential documents.

    Deliberately based on direct roles/permissions only: a role group that
    happens to include the HR Manager role must not expose HR-only files to
    managers or payroll officers.
    """
    names = {role.name.strip().casefold() for role in (user.roles or [])}
    direct_codes: set[str] = set()
    for role in user.roles or []:
        direct_codes.update(role.permissions or [])
    return bool(names & {"hr manager", "admin"}) or "document.hr" in direct_codes


def _has_broad_employee_access(user: User) -> bool:
    return bool(
        is_admin(user)
        or can(user, "access.manage")
        or can(user, "employee.create")
        or can(user, "employee.edit")
        or can(user, "attendance.manage")
        or can(user, "leave.final_approve")
        or can(user, "leave.verify")
        or can(user, "payroll.manage")
        or can(user, "shift.manage")
        or can(user, "device.manage")
    )


def scoped_employee_ids(db: Session, user: User | None) -> list[int] | None:
    """Employee IDs visible to this user; None means all employees.

    Managers/team leads are restricted to their own employee record plus direct
    reports. HR/Admin/broad-access users see all employees. Self-service users
    without employee-wide view access see only themselves.
    """
    if user is None or not isinstance(user, User):
        # Internal callers / test stubs are not RBAC principals.
        return None
    if not user.employee_id:
        if _has_broad_employee_access(user):
            return None
        # Deny by default: no assigned broad role means no employee visibility.
        return []

    if not can(user, "employee.view"):
        return [user.employee_id]

    if _has_broad_employee_access(user):
        return None

    if can(user, "leave.manager_approve") or can(user, "attendance.view") or can(user, "report.view"):
        report_ids = [
            row.id for row in db.query(Employee.id)
            .filter(Employee.manager_id == user.employee_id).all()
        ]
        return sorted({user.employee_id, *report_ids})

    return [user.employee_id]


def scoped_employee_id(user: User) -> int | None:
    """Legacy self-only scope helper.

    Prefer ``scoped_employee_ids`` for team-aware scoping. This remains for
    callers that only need the self-service-only case.
    """
    if user.employee_id and not can(user, "employee.view"):
        return user.employee_id
    return None


def payroll_scoped_employee_id(user: User) -> int | None:
    """Employees see only their own slips; payroll/HR/managers see all."""
    privileged = any(can(user, code) for code in ("payroll.view", "employee.view", "report.view"))
    return user.employee_id if user.employee_id and not privileged else None


def get_current_user(
    token: str | None = Depends(_extract_token), db: Session = Depends(get_db)
) -> User:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_error
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        user_id = int(payload.get("sub"))
    except (jwt.PyJWTError, TypeError, ValueError):
        raise credentials_error

    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.is_active:
        raise credentials_error
    return user


def require(*codes: str):
    """Dependency factory: user must have at least one of the given permissions."""
    def checker(user: User = Depends(get_current_user)) -> User:
        if not any(can(user, code) for code in codes):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action",
            )
        return user
    return checker


def require_admin(user: User = Depends(get_current_user)) -> User:
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def user_to_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name,
        "is_active": user.is_active,
        "employee_id": user.employee_id,
        "must_change_password": bool(user.must_change_password),
        "profile_completed": bool(user.profile_completed),
        "roles": [{"id": r.id, "name": r.name} for r in user.roles],
        "groups": [{"id": g.id, "name": g.name} for g in user.groups],
        "effective_roles": [{"id": r.id, "name": r.name} for r in assigned_roles(user)],
        "permissions": sorted(effective_permissions(user)),
        "is_admin": is_admin(user),
        "is_hr": is_hr(user),
    }
