import asyncio
import io
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

from app.auth import hash_password
from app.models import AuditLog, Role, User
from app.permissions import ALL_CODES
from app.routers import system
from conftest import sample_db


def _backup_env(monkeypatch, tmp_path, db_file):
    monkeypatch.setattr(system.settings, "DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setattr(system.settings, "DOCUMENT_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(system.settings, "PDF_DIR", str(tmp_path / "pdfs"))
    monkeypatch.setattr(system.settings, "CIRCULAR_DIR", str(tmp_path / "circulars"))


def _backup_database_bytes(path: Path) -> bytes:
    with zipfile.ZipFile(path) as archive:
        return archive.read("hrms.db")


def _extract_backup_database(path: Path, destination: Path) -> None:
    destination.write_bytes(_backup_database_bytes(path))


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
    _backup_env(monkeypatch, tmp_path, db_file)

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

        info_path = system._backup_record(backup_path.name)
        assert info_path.suffix == ".zip"
        with zipfile.ZipFile(info_path) as archive:
            assert {"hrms.db", "manifest.json"} <= set(archive.namelist())
        restored_db = tmp_path / "restored-check.db"
        _extract_backup_database(info_path, restored_db)
        restored = sqlite3.connect(restored_db)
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


def test_restore_backup_replaces_database_and_keeps_safety_copy(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    con = sqlite3.connect(db_file)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
    con.execute("CREATE TABLE roles (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute(
        "CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, user_id INTEGER, "
        "action TEXT, entity TEXT, details TEXT, created_at TEXT)"
    )
    con.execute("INSERT INTO employees VALUES (1, 'Asha')")
    con.commit()
    con.close()
    _backup_env(monkeypatch, tmp_path, db_file)
    restarted = []
    monkeypatch.setattr(system, "_schedule_restart", lambda name: restarted.append(name))

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "restore-admin", "access.manage")
        info = system.create_backup(db, admin)

        con = sqlite3.connect(db_file)
        con.execute("UPDATE employees SET name = 'Changed' WHERE id = 1")
        con.commit()
        con.close()

        result = system.restore_backup(info["filename"], db, admin)
        assert result["restored"] == info["filename"]
        assert result["restarting"] is True
        assert restarted == ["backend"]
        assert result["safety_backup"] != info["filename"]
        assert system.BACKUP_NAME.match(result["safety_backup"])

        safety = system._backup_record(result["safety_backup"])
        safety_db = tmp_path / "safety-check.db"
        _extract_backup_database(safety, safety_db)
        con = sqlite3.connect(safety_db)
        try:
            assert con.execute("SELECT name FROM employees WHERE id = 1").fetchone() == ("Changed",)
        finally:
            con.close()

        con = sqlite3.connect(db_file)
        try:
            assert con.execute("SELECT name FROM employees WHERE id = 1").fetchone() == ("Asha",)
            assert con.execute(
                "SELECT action FROM audit_logs ORDER BY id DESC LIMIT 1"
            ).fetchone() == ("system.backup.restore",)
        finally:
            con.close()

        names = [item["filename"] for item in system.list_backups()]
        assert info["filename"] in names
        assert result["safety_backup"] in names
    finally:
        db.close()


def test_restore_uploaded_backup_from_local_file(monkeypatch, tmp_path):
    def make_db(path, name):
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)")
        con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
        con.execute("CREATE TABLE roles (id INTEGER PRIMARY KEY, name TEXT)")
        con.execute(
            "CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, user_id INTEGER, "
            "action TEXT, entity TEXT, details TEXT, created_at TEXT)"
        )
        con.execute("INSERT INTO employees VALUES (1, ?)", (name,))
        con.commit()
        con.close()

    db_file = tmp_path / "hrms.db"
    make_db(db_file, "Current")
    uploaded_source = tmp_path / "local-good.db"
    make_db(uploaded_source, "Imported")
    data = uploaded_source.read_bytes()

    _backup_env(monkeypatch, tmp_path, db_file)
    restarted = []
    monkeypatch.setattr(system, "_schedule_restart", lambda name: restarted.append(name))

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "upload-restore-admin", "access.manage")
        upload = UploadFile(filename=r"C:\fakepath\from-laptop.db", file=io.BytesIO(data))
        result = asyncio.run(system.restore_uploaded_backup(upload, db, admin))
        assert result["restored"] == "from-laptop.db"
        assert result["restarting"] is True
        assert restarted == ["backend"]

        con = sqlite3.connect(db_file)
        try:
            assert con.execute("SELECT name FROM employees WHERE id = 1").fetchone() == ("Imported",)
            assert con.execute(
                "SELECT action FROM audit_logs ORDER BY id DESC LIMIT 1"
            ).fetchone() == ("system.backup.restore",)
        finally:
            con.close()

        safety = system._backup_record(result["safety_backup"])
        safety_db = tmp_path / "safety-upload-check.db"
        _extract_backup_database(safety, safety_db)
        con = sqlite3.connect(safety_db)
        try:
            assert con.execute("SELECT name FROM employees WHERE id = 1").fetchone() == ("Current",)
        finally:
            con.close()
        assert not list((tmp_path / "backups").glob(".upload-*"))
    finally:
        db.close()


def test_restore_rejects_invalid_backup_file(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY)")
    con.commit()
    con.close()
    _backup_env(monkeypatch, tmp_path, db_file)
    backups = tmp_path / "backups"
    backups.mkdir()
    bad = backups / "hrms_20260101_000000.db"
    bad.write_bytes(b"this is not a sqlite database")

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "bad-restore-admin", "access.manage")
        with pytest.raises(HTTPException) as exc:
            system.restore_backup(bad.name, db, admin)
        assert exc.value.status_code == 400
    finally:
        db.close()


def test_backup_archive_includes_uploaded_documents_and_restores_them(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
    con.execute("CREATE TABLE roles (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute(
        "CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, user_id INTEGER, "
        "action TEXT, entity TEXT, details TEXT, created_at TEXT)"
    )
    con.execute("INSERT INTO employees VALUES (1, 'Asha')")
    con.commit()
    con.close()
    _backup_env(monkeypatch, tmp_path, db_file)
    documents = tmp_path / "documents"
    pdfs = tmp_path / "pdfs"
    documents.mkdir()
    pdfs.mkdir()
    (documents / "1_pan_card.jpg").write_bytes(b"pan-document-bytes")
    (pdfs / "payslip_1.pdf").write_bytes(b"payslip-pdf-bytes")
    restarted = []
    monkeypatch.setattr(system, "_schedule_restart", lambda name: restarted.append(name))

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "docs-backup-admin", "access.manage")
        info = system.create_backup(db, admin)
        backup = system._backup_record(info["filename"])
        assert backup.suffix == ".zip"
        assert info["includes_files"] is True
        with zipfile.ZipFile(backup) as archive:
            names = set(archive.namelist())
            assert "files/documents/1_pan_card.jpg" in names
            assert "files/pdfs/payslip_1.pdf" in names
            assert archive.read("files/documents/1_pan_card.jpg") == b"pan-document-bytes"

        # Simulate a later loss/change of uploaded files, then restore the archive.
        (documents / "1_pan_card.jpg").write_bytes(b"changed")
        (documents / "extra_untracked.jpg").write_bytes(b"extra")
        result = system.restore_backup(info["filename"], db, admin)
        assert result["restored"] == info["filename"]
        assert result["documents_restored"] == 2
        assert restarted == ["backend"]
        assert (documents / "1_pan_card.jpg").read_bytes() == b"pan-document-bytes"
        assert not (documents / "extra_untracked.jpg").exists()
        assert (pdfs / "payslip_1.pdf").read_bytes() == b"payslip-pdf-bytes"
    finally:
        db.close()


def test_restore_uploaded_zip_archive(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
    con.execute("CREATE TABLE roles (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute(
        "CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, user_id INTEGER, "
        "action TEXT, entity TEXT, details TEXT, created_at TEXT)"
    )
    con.execute("INSERT INTO employees VALUES (1, 'Current')")
    con.commit()
    con.close()
    _backup_env(monkeypatch, tmp_path, db_file)
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "old.jpg").write_bytes(b"old")
    monkeypatch.setattr(system, "_schedule_restart", lambda name: None)

    _, Session = sample_db()
    db = Session()
    try:
        admin = _user(db, "zip-restore-admin", "access.manage")
        info = system.create_backup(db, admin)
        archive_bytes = system._backup_record(info["filename"]).read_bytes()
        # Modify current state after taking the backup.
        (docs / "old.jpg").write_bytes(b"changed")
        con = sqlite3.connect(db_file)
        con.execute("UPDATE employees SET name = 'Changed' WHERE id = 1")
        con.commit()
        con.close()

        upload = UploadFile(filename="from-laptop.zip", file=io.BytesIO(archive_bytes))
        result = asyncio.run(system.restore_uploaded_backup(upload, db, admin))
        assert result["restored"] == "from-laptop.zip"
        assert result["documents_restored"] == 1
        assert (docs / "old.jpg").read_bytes() == b"old"
        con = sqlite3.connect(db_file)
        try:
            assert con.execute("SELECT name FROM employees WHERE id = 1").fetchone() == ("Current",)
        finally:
            con.close()
        assert not list((tmp_path / "backups").glob(".upload-*"))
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
