import sqlite3
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.auth import hash_password
from app.models import AuditLog, Role, User
from app.permissions import ALL_CODES
from app.routers import system
from conftest import sample_db


def _user(db, username, permission):
    if permission == "access.manage":
        role = Role(name="Admin", permissions=list(ALL_CODES), is_system=True)
    else:
        role = Role(name=f"Role-{username}", permissions=[permission])
    db.add(role)
    db.flush()
    user = User(username=username, password_hash=hash_password("pass"), full_name=username)
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def test_system_stats_admin_only(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY)")
    con.execute("INSERT INTO employees VALUES (1)")
    con.commit()
    con.close()
    monkeypatch.setattr(system.settings, "DATABASE_URL", f"sqlite:///{db_file}")

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "sysadmin", "access.manage")
        employee = _user(db, "staff", "self.portal")

        with pytest.raises(HTTPException) as exc:
            system.require_admin(employee)
        assert exc.value.status_code == 403
        assert system.require_admin(admin) == admin

        stats = system.system_stats(db, admin)
        assert stats["database"]["size_bytes"] > 0
        assert "services" in stats
        assert "memory" in stats
        assert "disk" in stats
        assert stats["scheduler"] is not None
    finally:
        db.close()


def test_backup_captures_wal_data_and_can_be_downloaded_and_deleted(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    con = sqlite3.connect(db_file)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)")
    con.commit()
    # Keep an uncheckpointed WAL transaction: a plain file copy would miss this.
    con.execute("INSERT INTO employees VALUES (1, 'Asha')")
    con.commit()
    monkeypatch.setattr(system.settings, "DATABASE_URL", f"sqlite:///{db_file}")

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "backup-admin", "access.manage")
        info = system.create_backup(db, admin)
        assert system.BACKUP_NAME.match(info["filename"])
        assert info["size_bytes"] > 0

        backup_path = Path(info["filename"])
        assert system._backup_record(backup_path.name).is_file()
        assert [b["filename"] for b in system.list_backups()] == [backup_path.name]

        restored = sqlite3.connect(system._backup_record(backup_path.name))
        try:
            assert restored.execute("SELECT name FROM employees WHERE id = 1").fetchone() == ("Asha",)
        finally:
            restored.close()

        response = system.download_backup(backup_path.name, admin)
        assert Path(response.path).name == backup_path.name

        assert system.delete_backup(backup_path.name, db, admin) == {"deleted": backup_path.name}
        assert system.list_backups() == []
        with pytest.raises(HTTPException) as exc:
            system._backup_record("../hrms.db")
        assert exc.value.status_code == 400
    finally:
        db.close()


def test_restart_service_detached_and_audited(monkeypatch):
    monkeypatch.setattr(system, "_services", lambda: [{"name": "backend", "status": "RUNNING"}, {"name": "nginx", "status": "RUNNING"}])
    calls = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(system.subprocess, "Popen", FakePopen)

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "restart-admin", "access.manage")

        with pytest.raises(HTTPException) as exc:
            system.restart_service("rm -rf", db, admin)
        assert exc.value.status_code == 404

        result = system.restart_service("backend", db, admin)
        assert result["service"] == "backend"
        assert result["restarting"] is True
        assert len(calls) == 1
        args, kwargs = calls[0]
        assert "supervisorctl" in args[2]
        assert "backend" in args
        assert kwargs["start_new_session"] is True
        assert db.query(AuditLog).filter(AuditLog.action == "system.service.restart.backend").count() == 1
    finally:
        db.close()
