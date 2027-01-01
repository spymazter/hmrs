"""Consistent online HRMS backups, daily schedule helper and retention pruning."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from app.config import settings
from app.models import AuditLog, User

BACKUP_NAME = re.compile(r"^hrms_\d{8}_\d{6}(?:_\d+)?\.(?:zip|db)$")
BACKUP_ASSET_DIRS = (
    ("documents", "DOCUMENT_DIR"),
    ("pdfs", "PDF_DIR"),
    ("circulars", "CIRCULAR_DIR"),
)


def database_path() -> Path:
    url = settings.DATABASE_URL
    if not url.startswith("sqlite:///"):
        raise RuntimeError("Online database backup is supported for SQLite only")
    return Path(url.replace("sqlite:///", "", 1)).resolve()


def backup_dir() -> Path:
    return database_path().parent / "backups"


def backup_info(path: Path) -> dict:
    stat = path.stat()
    is_archive = path.suffix.lower() == ".zip"
    return {
        "filename": path.name,
        "size_bytes": stat.st_size,
        "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "format": "archive" if is_archive else "database",
        "includes_files": is_archive,
    }


def asset_directories() -> list[tuple[str, Path]]:
    return [
        (label, Path(getattr(settings, attr)))
        for label, attr in BACKUP_ASSET_DIRS
    ]


def new_backup_target() -> Path:
    directory = backup_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = directory / f"hrms_{stamp}.zip"
    counter = 2
    while target.exists():
        target = directory / f"hrms_{stamp}_{counter}.zip"
        counter += 1
    return target


def create_backup_archive(
    db, admin_id: int | None = None, trigger: str = "manual",
) -> dict:
    """Create a consistent online backup archive and audit it."""
    db_file = database_path()
    if not db_file.is_file():
        raise FileNotFoundError("Database file not found")
    target = new_backup_target()
    stamp = time.time_ns()
    snapshot = target.with_name(f".{target.name}.{stamp}.db")
    temp_archive = target.with_name(f".{target.name}.{stamp}.tmp")

    source = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        destination = sqlite3.connect(str(snapshot))
        try:
            source.backup(destination)
        finally:
            destination.close()
        file_counts: dict[str, int] = {}
        with zipfile.ZipFile(temp_archive, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, arcname="hrms.db")
            for label, directory in asset_directories():
                count = 0
                if directory.is_dir():
                    for root, dirs, files in os.walk(directory):
                        dirs.sort()
                        for filename in sorted(files):
                            file_path = Path(root) / filename
                            if not file_path.is_file():
                                continue
                            relative = file_path.relative_to(directory).as_posix()
                            archive.write(file_path, arcname=f"files/{label}/{relative}")
                            count += 1
                file_counts[label] = count
            archive.writestr(
                "manifest.json",
                json.dumps({
                    "format": "hrms-backup-v1",
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "database": "hrms.db",
                    "trigger": trigger,
                    "file_counts": file_counts,
                }, indent=2),
            )
        os.replace(temp_archive, target)
    except (sqlite3.Error, OSError):
        target.unlink(missing_ok=True)
        raise
    finally:
        source.close()
        snapshot.unlink(missing_ok=True)
        temp_archive.unlink(missing_ok=True)

    info = backup_info(target)
    db.add(AuditLog(
        user_id=admin_id,
        action="system.backup.create",
        entity="system",
        details={
            "filename": target.name,
            "size_bytes": info["size_bytes"],
            "file_counts": file_counts,
            "trigger": trigger,
        },
    ))
    db.commit()
    return info


def prune_old_backups(
    retention_days: int | None = None, now: datetime | None = None,
) -> list[str]:
    """Delete backup archives older than the retention window."""
    days = int(retention_days if retention_days is not None else settings.BACKUP_RETENTION_DAYS)
    if days < 1:
        days = 1
    now = now or datetime.now()
    cutoff = (now - timedelta(days=days)).timestamp()
    directory = backup_dir()
    if not directory.is_dir():
        return []
    removed: list[str] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or not BACKUP_NAME.match(path.name):
            continue
        try:
            if path.stat().st_mtime <= cutoff:
                path.unlink(missing_ok=True)
                removed.append(path.name)
        except OSError:
            continue
    return removed


def scheduled_daily_backup() -> dict:
    """Scheduler entry point: create the daily 00:00 backup and apply 7-day retention."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        info = create_backup_archive(db, admin_id=None, trigger="scheduled")
        removed = prune_old_backups()
        db.add(AuditLog(
            user_id=None,
            action="system.backup.scheduled",
            entity="system",
            details={
                "filename": info["filename"],
                "size_bytes": info["size_bytes"],
                "retention_days": settings.BACKUP_RETENTION_DAYS,
                "removed": removed,
            },
        ))
        db.commit()
        return {
            "status": "ok",
            "filename": info["filename"],
            "size_bytes": info["size_bytes"],
            "removed": removed,
            "retention_days": settings.BACKUP_RETENTION_DAYS,
        }
    except Exception as exc:
        try:
            db.rollback()
            db.add(AuditLog(
                user_id=None,
                action="system.backup.scheduled_failed",
                entity="system",
                details={"error": str(exc)[:500]},
            ))
            db.commit()
        except Exception:
            db.rollback()
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()
