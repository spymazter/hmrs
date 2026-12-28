"""Administrator account recovery CLI.

Examples::

    # Interactive prompt inside the container
    docker exec -it hrms python -m cli.admin reset-password

    # Non-interactive reset
    docker exec hrms python -m cli.admin reset-password --password "NewPass123"
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from app.auth import hash_password
from app.database import SessionLocal
from app.models import User


def reset_user_password(db, username: str, password: str) -> User | None:
    """Reset a user's password and re-enable the account. Returns None if missing."""
    user = db.query(User).filter(User.username == username).first()
    if not user:
        return None
    user.password_hash = hash_password(password)
    user.is_active = True
    user.must_change_password = False
    user.profile_completed = True
    db.commit()
    db.refresh(user)
    return user


def _resolve_password(value: str | None) -> str:
    password = value or os.environ.get("ADMIN_PASSWORD")
    if not password and sys.stdin.isatty():
        password = getpass.getpass("New admin password: ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise ValueError("Passwords do not match")
    if not password:
        raise ValueError("Provide --password, set ADMIN_PASSWORD, or run interactively")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters")
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HRMS administrator account tools")
    sub = parser.add_subparsers(dest="command", required=True)
    reset = sub.add_parser("reset-password", help="Reset a user's password and re-enable the account")
    reset.add_argument("--username", default="admin", help="Username to reset (default: admin)")
    reset.add_argument("--password", help="New password (or set ADMIN_PASSWORD / prompt interactively)")
    args = parser.parse_args(argv)

    try:
        password = _resolve_password(args.password)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    db = SessionLocal()
    try:
        user = reset_user_password(db, args.username, password)
        if not user:
            print(f"User '{args.username}' was not found in this database", file=sys.stderr)
            return 1
        print(f"Password reset for '{user.username}'")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
