"""Initial admin credentials and password recovery CLI."""

from app.auth import hash_password, verify_password
from app import seed
from app.models import User
from cli.admin import reset_user_password
from conftest import sample_db


def test_reset_user_password_reenables_account_and_updates_hash():
    _, Session = sample_db()
    db = Session()
    try:
        user = User(
            username="admin", full_name="Administrator",
            password_hash=hash_password("old-password"),
            is_active=False, must_change_password=True, profile_completed=False,
        )
        db.add(user)
        db.commit()

        reset = reset_user_password(db, "admin", "new-password")
        assert reset is not None
        assert reset.is_active is True
        assert reset.must_change_password is False
        assert reset.profile_completed is True
        assert verify_password("new-password", reset.password_hash)
        assert not verify_password("old-password", reset.password_hash)
        assert reset_user_password(db, "missing-user", "new-password") is None
    finally:
        db.close()


def test_initial_admin_credentials_use_environment_settings(monkeypatch):
    monkeypatch.setattr(seed.settings, "ADMIN_USERNAME", "  root  ")
    monkeypatch.setattr(seed.settings, "ADMIN_PASSWORD", "  Secret123  ")
    assert seed._initial_admin_credentials() == ("root", "Secret123")

    monkeypatch.setattr(seed.settings, "ADMIN_USERNAME", "   ")
    monkeypatch.setattr(seed.settings, "ADMIN_PASSWORD", "")
    assert seed._initial_admin_credentials() == ("admin", "admin123")
