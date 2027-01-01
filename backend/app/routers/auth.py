from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.auth import (
    clear_session_cookie, create_access_token, get_current_user, hash_password,
    set_session_cookie, user_to_dict, verify_password,
)
from app.database import get_db
from app.models import Employee, User
from app.schemas import ChangePasswordRequest, LoginRequest, OnboardingRequest, RefreshRequest
from app.services.app_usage import record_activity, record_login

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/login")
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
    request: Request = None,
):
    user = db.query(User).filter(User.username == payload.username).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="This account has been disabled")
    user.last_login = datetime.now()
    if request is not None:
        try:
            record_login(db, user, request, now=user.last_login)
        except Exception:
            db.rollback()
            user.last_login = datetime.now()
    db.commit()
    remember = bool(payload.remember)
    token = create_access_token(user.id, remember=remember)
    set_session_cookie(response, token, remember=remember)
    return {
        "access_token": token,
        "token_type": "bearer",
        "remember": remember,
        "user": user_to_dict(user),
    }


@router.get("/me")
def me(
    request: Request = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if request is not None:
        try:
            if record_activity(db, user, request):
                db.commit()
        except Exception:
            db.rollback()
    return user_to_dict(user)


@router.post("/refresh")
def refresh(
    response: Response,
    user: User = Depends(get_current_user),
    payload: RefreshRequest | None = None,
    request: Request = None,
    db: Session = Depends(get_db),
):
    """Extend the session on user activity (15 minutes or 30 days if remembered)."""
    remember = bool(payload.remember) if payload else False
    token = create_access_token(user.id, remember=remember)
    set_session_cookie(response, token, remember=remember)
    if request is not None:
        try:
            if record_activity(db, user, request):
                db.commit()
        except Exception:
            db.rollback()
    return {
        "access_token": token,
        "token_type": "bearer",
        "remember": remember,
        "user": user_to_dict(user),
    }


@router.post("/logout")
def logout(response: Response):
    clear_session_cookie(response)
    return {"message": "Logged out"}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Old password is incorrect")
    if len(payload.new_password) < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters")
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    db.commit()
    return {"message": "Password changed successfully"}


@router.post("/onboarding")
def complete_onboarding(
    payload: OnboardingRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Finish first-login setup: verify password, save personal details, set new password."""
    if not user.employee_id:
        raise HTTPException(400, "This account is not linked to an employee profile")
    employee = db.query(Employee).get(user.employee_id)
    if not employee:
        raise HTTPException(404, "Linked employee profile not found")

    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    if len(payload.new_password) < 6:
        raise HTTPException(400, "New password must be at least 6 characters")

    data = payload.model_dump(
        exclude={"old_password", "new_password"}, exclude_unset=True
    )
    cleaned = {}
    for key, value in data.items():
        cleaned[key] = value.strip() if isinstance(value, str) else value

    if not cleaned.get("first_name"):
        raise HTTPException(400, "First name is required")
    if not cleaned.get("date_of_birth"):
        raise HTTPException(400, "Date of birth is required")

    for key, value in cleaned.items():
        setattr(employee, key, value)

    user.full_name = f"{employee.first_name} {employee.last_name}".strip()
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    user.profile_completed = True
    db.commit()
    return {"message": "Profile completed", "user": user_to_dict(user)}
