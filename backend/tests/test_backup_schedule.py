import json
import os
import sqlite3
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from app.config import settings
from app.database import SessionLocal as AppSessionLocal
from app.models import AuditLog
from app.services import backups
from app.services import scheduler as scheduler_service
from conftest import sample_db


def _make_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute("INSERT INTO employees VALUES (1, 'Asha')")
    con.commit()
    con.close()


def _backup_env(monkeypatch, tmp_path, db_file):
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setattr(settings, "DOCUMENT_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(settings, "PDF_DIR", str(tmp_path / "pdfs"))
    monkeypatch.setattr(settings, "CIRCULAR_DIR", str(tmp_path / "circulars"))


def test_scheduled_backup_archive_and_seven_day_retention(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    _make_db(db_file)
    _backup_env(monkeypatch, tmp_path, db_file)
    monkeypatch.setattr(settings, "BACKUP_RETENTION_DAYS", 7)

    _, Session = sample_db()
    db = Session()
    try:
        info = backups.create_backup_archive(db, trigger="scheduled")
        assert backups.BACKUP_NAME.match(info["filename"])
        backup_path = backups.backup_dir() / info["filename"]
        with zipfile.ZipFile(backup_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["trigger"] == "scheduled"
            assert "hrms.db" in archive.namelist()

        now = datetime.now()
        old_name = "hrms_20260101_000000.zip"
        old_path = backups.backup_dir() / old_name
        old_path.write_bytes(b"old")
        old_time = (now - timedelta(days=8)).timestamp()
        os.utime(old_path, (old_time, old_time))
        recent_name = "hrms_20260102_000000.zip"
        recent_path = backups.backup_dir() / recent_name
        recent_path.write_bytes(b"recent")
        recent_time = (now - timedelta(days=6)).timestamp()
        os.utime(recent_path, (recent_time, recent_time))

        removed = backups.prune_old_backups(7, now=now)
        assert old_name in removed
        assert not old_path.exists()
        assert recent_path.exists()
        assert backup_path.exists()
    finally:
        db.close()


def test_scheduled_daily_backup_creates_archive_and_audit(monkeypatch, tmp_path):
    db_file = tmp_path / "hrms.db"
    _make_db(db_file)
    _backup_env(monkeypatch, tmp_path, db_file)

    _, Session = sample_db()
    db = Session()
    db.bind = db.get_bind()
    # Redirect the scheduler's SessionLocal to this sample test database session.
    import app.database as database_module
    class _SessionProxy:
        def __new__(cls):
            return db
    monkeypatch.setattr(database_module, "SessionLocal", lambda: db)

    result = backups.scheduled_daily_backup()
    assert result["status"] == "ok"
    assert result["retention_days"] == settings.BACKUP_RETENTION_DAYS
    assert (backups.backup_dir() / result["filename"]).is_file()
    log = db.query(AuditLog).filter(AuditLog.action == "system.backup.scheduled").order_by(AuditLog.id.desc()).first()
    assert log is not None
    assert log.details["filename"] == result["filename"]


def test_scheduler_registers_midnight_daily_backup_job():
    # Build the real scheduler in a stopped test instance to inspect the job trigger.
    from apscheduler.schedulers.background import BackgroundScheduler
    from zoneinfo import ZoneInfo

    scheduler_service.shutdown_scheduler()
    scheduler_service._scheduler = None
    # start_scheduler registers jobs and starts; inspect immediate state and shut down.
    scheduler_service.start_scheduler()
    try:
        job = scheduler_service._scheduler.get_job("daily-backup")
        assert job is not None
        trigger_text = str(job.trigger)
        assert "hour='0'" in trigger_text
        assert "minute='0'" in trigger_text
    finally:
        scheduler_service.shutdown_scheduler()
        scheduler_service._scheduler = None
