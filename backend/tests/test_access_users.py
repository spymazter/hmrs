import pytest
from fastapi import HTTPException

from app.auth import hash_password
from app.models import Role, User
from app.routers import access
from app.schemas import UserCreate, UserUpdate
from conftest import sample_db


def _admin(db):
    role = Role(name="AccessAdmin", permissions=["access.manage"])
    db.add(role)
    db.flush()
    user = User(username="access-admin", password_hash=hash_password("admin-pass"), full_name="Admin")
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def test_multiple_users_can_be_created_with_blank_email():
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        role = Role(name="Employee")
        db.add(role)
        db.commit()

        first = access.create_user(
            UserCreate(username="first", password="pass123", email="", role_ids=[role.id]), db, admin,
        )
        second = access.create_user(
            UserCreate(username="second", password="pass123", email="", role_ids=[role.id]), db, admin,
        )
        assert first["email"] is None
        assert second["email"] is None
        assert db.query(User).filter(User.username.in_(["first", "second"])).count() == 2
    finally:
        db.close()


def test_duplicate_non_blank_email_returns_400():
    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        first = access.create_user(
            UserCreate(username="first", password="pass123", email="asha@example.com"), db, admin,
        )
        second = access.create_user(
            UserCreate(username="second", password="pass123"), db, admin,
        )
        with pytest.raises(HTTPException) as exc:
            access.create_user(
                UserCreate(username="third", password="pass123", email="asha@example.com"), db, admin,
            )
        assert exc.value.status_code == 400
        assert "Email" in exc.value.detail

        with pytest.raises(HTTPException) as update_exc:
            access.update_user(second["id"], UserUpdate(email="asha@example.com"), db, admin)
        assert update_exc.value.status_code == 400

        updated = access.update_user(first["id"], UserUpdate(email=""), db, admin)
        assert updated["email"] is None
        assert access.update_user(second["id"], UserUpdate(email="asha@example.com"), db, admin)["email"] == "asha@example.com"
    finally:
        db.close()
