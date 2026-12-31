from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import hash_password, require, user_to_dict
from app.config import settings
from app.database import get_db
from app.models import Role, RoleGroup, User
from app.rbac import (
    group_grants_admin, grants_admin, is_admin, validate_assignment,
    validate_group_roles, validate_permissions, validate_role_change,
)
from app.permissions import PERMISSIONS
from app.schemas import (
    GroupCreate, GroupOut, GroupUpdate, RoleCreate, RoleOut, RoleUpdate,
    UserAssign, UserCreate, UserOut, UserUpdate,
)
from app.services.identity import IdentifierConflict

router = APIRouter(prefix="/api/access", tags=["Access control"])


@router.get("/permissions")
def list_permissions(_=Depends(require("access.view", "access.manage"))):
    return [{"code": code, "label": label, "module": module} for code, label, module in PERMISSIONS]


# Roles ---------------------------------------------------------------------
@router.get("/roles", response_model=list[RoleOut])
def list_roles(db: Session = Depends(get_db), _=Depends(require("access.view", "access.manage"))):
    return db.query(Role).order_by(Role.id).all()


@router.post("/roles", response_model=RoleOut, status_code=201)
def create_role(payload: RoleCreate, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    if db.query(Role).filter(Role.name == payload.name).first():
        raise HTTPException(400, "Role name already exists")
    data = payload.model_dump()
    data["permissions"] = validate_permissions(data.get("permissions") or [])
    validate_role_change(actor, None, data["name"], data["permissions"])
    role = Role(**data)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


@router.put("/roles/{role_id}", response_model=RoleOut)
def update_role(role_id: int, payload: RoleUpdate, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    role = db.query(Role).get(role_id)
    if not role:
        raise HTTPException(404, "Role not found")
    data = payload.model_dump(exclude_unset=True)
    if "permissions" in data and data["permissions"] is not None:
        data["permissions"] = validate_permissions(data["permissions"])
    validate_role_change(actor, role, data.get("name"), data.get("permissions"))
    for key, value in data.items():
        setattr(role, key, value)
    db.commit()
    db.refresh(role)
    return role


@router.delete("/roles/{role_id}", status_code=204)
def delete_role(role_id: int, db: Session = Depends(get_db), _=Depends(require("access.manage"))):
    role = db.query(Role).get(role_id)
    if not role:
        raise HTTPException(404, "Role not found")
    db.delete(role)
    db.commit()


# Role groups ---------------------------------------------------------------
@router.get("/groups", response_model=list[GroupOut])
def list_groups(db: Session = Depends(get_db), _=Depends(require("access.view", "access.manage"))):
    return db.query(RoleGroup).order_by(RoleGroup.id).all()


def _resolve_group_roles(db: Session, role_ids: list[int], actor: User) -> list[Role]:
    role_ids = list(dict.fromkeys(role_ids or []))
    roles = db.query(Role).filter(Role.id.in_(role_ids)).all() if role_ids else []
    if len(roles) != len(role_ids):
        raise HTTPException(400, "One or more roles in the group do not exist")
    validate_group_roles(roles, actor)
    return roles


@router.post("/groups", response_model=GroupOut, status_code=201)
def create_group(payload: GroupCreate, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    if db.query(RoleGroup).filter(RoleGroup.name == payload.name).first():
        raise HTTPException(400, "Group name already exists")
    group = RoleGroup(name=payload.name, description=payload.description)
    group.roles = _resolve_group_roles(db, payload.role_ids, actor)
    db.add(group)
    db.commit()
    db.refresh(group)
    return group


@router.put("/groups/{group_id}", response_model=GroupOut)
def update_group(group_id: int, payload: GroupUpdate, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    group = db.query(RoleGroup).get(group_id)
    if not group:
        raise HTTPException(404, "Group not found")
    if payload.name is not None:
        group.name = payload.name
    if payload.description is not None:
        group.description = payload.description
    if payload.role_ids is not None:
        group.roles = _resolve_group_roles(db, payload.role_ids, actor)
    db.commit()
    db.refresh(group)
    return group


@router.delete("/groups/{group_id}", status_code=204)
def delete_group(group_id: int, db: Session = Depends(get_db), _=Depends(require("access.manage"))):
    group = db.query(RoleGroup).get(group_id)
    if not group:
        raise HTTPException(404, "Group not found")
    db.delete(group)
    db.commit()


# Users ---------------------------------------------------------------------
@router.get("/users", response_model=list[dict])
def list_users(db: Session = Depends(get_db), _=Depends(require("access.view", "access.manage"))):
    return [user_to_dict(u) for u in db.query(User).order_by(User.id).all()]


def _clean_email(value) -> str | None:
    """Blank emails become NULL so SQLite's UNIQUE index allows multiple users without one."""
    return (value or "").strip() or None


def _resolve_assignments(db: Session, role_ids: list[int], group_ids: list[int], actor: User):
    """Resolve only existing, explicitly requested roles/groups and enforce RBAC."""
    role_ids = list(dict.fromkeys(role_ids or []))
    group_ids = list(dict.fromkeys(group_ids or []))
    roles = db.query(Role).filter(Role.id.in_(role_ids)).all() if role_ids else []
    groups = db.query(RoleGroup).filter(RoleGroup.id.in_(group_ids)).all() if group_ids else []
    if len(roles) != len(role_ids) or len(groups) != len(group_ids):
        raise HTTPException(400, "One or more assigned roles or groups do not exist")
    validate_assignment(roles, groups, actor)
    return roles, groups


@router.post("/users", response_model=dict, status_code=201)
def create_user(payload: UserCreate, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(400, "Username already exists")
    email = _clean_email(payload.email)
    if email and db.query(User).filter(User.email == email).first():
        raise HTTPException(400, "Email is already in use by another user")
    roles, groups = _resolve_assignments(db, payload.role_ids, payload.group_ids, actor)
    needs_setup = settings.FORCE_NEW_USER_PASSWORD_RESET and bool(payload.employee_id)
    user = User(
        username=payload.username, email=email,
        full_name=payload.full_name, is_active=payload.is_active,
        employee_id=payload.employee_id,
        password_hash=hash_password(payload.password),
        must_change_password=needs_setup,
        profile_completed=not needs_setup,
    )
    user.roles = roles
    user.groups = groups
    db.add(user)
    try:
        db.commit()
    except IdentifierConflict as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, "Username, email or linked employee is already in use") from exc
    db.refresh(user)
    return user_to_dict(user)


@router.put("/users/{user_id}", response_model=dict)
def update_user(user_id: int, payload: UserUpdate, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    user = db.query(User).get(user_id)
    if not user:
        raise HTTPException(404, "User not found")
    if actor.id == user.id and payload.is_active is False:
        raise HTTPException(400, "You cannot disable your own account")
    data = payload.model_dump(exclude_unset=True)
    password = data.pop("password", None)
    if "email" in data:
        email = _clean_email(data["email"])
        if email and db.query(User).filter(User.email == email, User.id != user.id).first():
            raise HTTPException(400, "Email is already in use by another user")
        data["email"] = email
    for key, value in data.items():
        setattr(user, key, value)

    if "employee_id" in data:
        if data["employee_id"]:
            needs_setup = settings.FORCE_NEW_USER_PASSWORD_RESET
            user.profile_completed = not needs_setup
            user.must_change_password = needs_setup
        else:
            user.profile_completed = True
            user.must_change_password = False
    if password:
        user.password_hash = hash_password(password)
        if user.employee_id and settings.FORCE_NEW_USER_PASSWORD_RESET:
            user.must_change_password = True
    try:
        db.commit()
    except IdentifierConflict as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, "Email or linked employee is already in use") from exc
    db.refresh(user)
    return user_to_dict(user)


@router.post("/users/{user_id}/assign", response_model=dict)
def assign_roles(user_id: int, payload: UserAssign, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    user = db.query(User).get(user_id)
    if not user:
        raise HTTPException(404, "User not found")
    roles, groups = _resolve_assignments(db, payload.role_ids, payload.group_ids, actor)
    if actor.id == user.id and not (
        any(grants_admin(r) for r in roles) or any(group_grants_admin(g) for g in groups)
    ):
        raise HTTPException(400, "You cannot remove your own Admin access")
    user.roles = roles
    user.groups = groups
    db.commit()
    db.refresh(user)
    return user_to_dict(user)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: int, db: Session = Depends(get_db), actor=Depends(require("access.manage"))):
    user = db.query(User).get(user_id)
    if not user:
        raise HTTPException(404, "User not found")
    if actor.id == user.id:
        raise HTTPException(400, "You cannot delete your own account")
    db.delete(user)
    db.commit()
