import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, inspect, text
from sqlalchemy.orm import Session

from app.auth import require, require_admin
from app.config import settings
from app.database import engine, get_db
from app.models import AttendanceRecord, AuditLog, PunchLog, User
from app.schemas import SoftwareUpdateApplyRequest, TlsCertificateRequest
from app.services import scheduler as scheduler_service
from app.services.docker_api import DockerAPIError
from app.services.software_update import apply_update, software_status
from app.services.tls import (
    cancel_dns_request, continue_dns_request, renew_certificate,
    request_certificate, start_dns_request, tls_status,
)

router = APIRouter(prefix="/api/system", tags=["System"])

BACKUP_NAME = re.compile(r"^hrms_\d{8}_\d{6}(?:_\d+)?\.db$")
MAX_RESTORE_UPLOAD_BYTES = 1024 * 1024 * 1024
SERVICE_LINE = re.compile(r"^(\S+)\s+(\S+)(?:\s+pid\s+(\d+),\s+uptime\s+(.+?))?\s*$")


def _database_path() -> Path:
    url = settings.DATABASE_URL
    if not url.startswith("sqlite:///"):
        raise HTTPException(400, "Online database backup is supported for SQLite only")
    return Path(url.replace("sqlite:///", "", 1)).resolve()


def _backup_dir() -> Path:
    return _database_path().parent / "backups"


def _backup_info(path: Path) -> dict:
    stat = path.stat()
    return {
        "filename": path.name,
        "size_bytes": stat.st_size,
        "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
    }


def _list_backups() -> list[dict]:
    directory = _backup_dir()
    if not directory.exists():
        return []
    files = [p for p in directory.iterdir() if p.is_file() and BACKUP_NAME.match(p.name)]
    return [_backup_info(p) for p in sorted(files, key=lambda p: p.name, reverse=True)]


def _backup_record(filename: str) -> Path:
    if not BACKUP_NAME.match(filename):
        raise HTTPException(400, "Invalid backup filename")
    path = (_backup_dir() / filename).resolve()
    if path.parent != _backup_dir().resolve() or not path.is_file():
        raise HTTPException(404, "Backup not found")
    return path


def _new_backup_target() -> Path:
    directory = _backup_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = directory / f"hrms_{stamp}.db"
    counter = 2
    while target.exists():
        target = directory / f"hrms_{stamp}_{counter}.db"
        counter += 1
    return target


def _validate_backup_database(path: Path) -> None:
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            check = connection.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise HTTPException(400, "Selected backup failed the SQLite integrity check")
            tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if not {"users", "employees", "roles"} <= tables:
                raise HTTPException(400, "Selected file is not an HRMS database backup")
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise HTTPException(400, f"Could not read selected backup: {exc}") from exc


def _schedule_restart(service_name: str) -> None:
    script = (
        "import subprocess, sys, time; "
        "time.sleep(0.7); "
        "subprocess.run(['supervisorctl', 'restart', sys.argv[1]], check=False)"
    )
    subprocess.Popen(
        [sys.executable, "-c", script, service_name],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _record_restore_audit(
    db_file: Path, admin_id: int, filename: str, safety_filename: str,
) -> None:
    connection = sqlite3.connect(str(db_file))
    try:
        has_audit = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_logs'"
        ).fetchone()
        if not has_audit:
            return
        user = connection.execute(
            "SELECT 1 FROM users WHERE id = ?", (admin_id,),
        ).fetchone()
        connection.execute(
            "INSERT INTO audit_logs (user_id, action, entity, details, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                admin_id if user else None,
                "system.backup.restore",
                "system",
                json.dumps({"filename": filename, "safety_backup": safety_filename}),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f"),
            ),
        )
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
    finally:
        connection.close()


def _supervisorctl(*args: str) -> tuple[int, str]:
    try:
        result = subprocess.run(
            ["supervisorctl", *args],
            capture_output=True, text=True, timeout=15, check=False,
        )
        return result.returncode, (result.stdout or result.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def _services() -> list[dict]:
    _code, output = _supervisorctl("status")
    services = []
    for line in output.splitlines():
        match = SERVICE_LINE.match(line.strip())
        if not match:
            continue
        name, status, pid, uptime = match.groups()
        services.append({
            "name": name,
            "status": status,
            "pid": int(pid) if pid else None,
            "uptime": uptime,
        })
    return services


def _meminfo() -> dict:
    values = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                values[key] = int(parts[0]) // 1024  # kB -> MB
    except OSError:
        return {}
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", values.get("MemFree", 0))
    used = max(0, total - available)
    return {
        "total_mb": total,
        "available_mb": available,
        "used_mb": used,
        "used_percent": round(used * 100 / total, 1) if total else 0,
    }


def _load_avg() -> list[float]:
    try:
        return [float(x) for x in Path("/proc/loadavg").read_text().split()[:3]]
    except (OSError, ValueError):
        return []


@router.get("/log-coverage")
def log_coverage(db: Session = Depends(get_db), _=Depends(require("report.view", "attendance.view", "dashboard.view"))):
    """Report how much attendance history is stored and the retention policy."""
    punch_from, punch_to, punch_count = db.query(
        func.min(PunchLog.punch_time), func.max(PunchLog.punch_time), func.count(PunchLog.id)
    ).one()
    record_from, record_to, record_count = db.query(
        func.min(AttendanceRecord.record_date), func.max(AttendanceRecord.record_date),
        func.count(AttendanceRecord.id),
    ).one()

    return {
        "retention_days": settings.LOG_RETENTION_DAYS,
        "retention_until": (date.today() - timedelta(days=settings.LOG_RETENTION_DAYS)).isoformat(),
        "punch_from": punch_from.date().isoformat() if punch_from else None,
        "punch_to": punch_to.date().isoformat() if punch_to else None,
        "punch_count": punch_count,
        "record_from": record_from.isoformat() if record_from else None,
        "record_to": record_to.isoformat() if record_to else None,
        "record_count": record_count,
    }


@router.get("/stats")
def system_stats(db: Session = Depends(get_db), _=Depends(require_admin)):
    """Admin-only runtime, database and service overview."""
    db_file = _database_path()
    disk = shutil.disk_usage(str(db_file.parent))
    tables = set(inspect(engine).get_table_names())
    interesting = [
        "employees", "attendance_records", "punch_logs", "salary_structures",
        "payslips", "payroll_periods", "leave_requests", "users",
    ]
    counts = {}
    for table in interesting:
        if table in tables:
            counts[table] = db.execute(text(f"SELECT count(*) FROM {table}")).scalar() or 0

    db_size = db_file.stat().st_size if db_file.exists() else 0
    wal = db_file.with_name(db_file.name + "-wal")
    shm = db_file.with_name(db_file.name + "-shm")
    sqlite_version = sqlite3.sqlite_version

    return {
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "commit": settings.APP_COMMIT,
        "server_time": datetime.now().isoformat(timespec="seconds"),
        "host_uptime_seconds": round(float(Path("/proc/uptime").read_text().split()[0])) if Path("/proc/uptime").exists() else None,
        "python_version": sys.version.split()[0],
        "sqlite_version": sqlite_version,
        "cpu_count": os.cpu_count() or 1,
        "load_avg": _load_avg(),
        "memory": _meminfo(),
        "disk": {
            "path": str(db_file.parent),
            "total_bytes": disk.total,
            "used_bytes": disk.used,
            "free_bytes": disk.free,
            "used_percent": round(disk.used * 100 / disk.total, 1) if disk.total else 0,
        },
        "database": {
            "path": str(db_file),
            "size_bytes": db_size,
            "wal_bytes": wal.stat().st_size if wal.exists() else 0,
            "shm_bytes": shm.stat().st_size if shm.exists() else 0,
            "table_counts": counts,
            "backup_count": len(_list_backups()),
        },
        "scheduler": {
            "running": bool(scheduler_service._scheduler and scheduler_service._scheduler.running),
            "jobs": [
                {"id": job.id, "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None}
                for job in (
                    scheduler_service._scheduler.get_jobs()
                    if scheduler_service._scheduler and scheduler_service._scheduler.running
                    else []
                )
            ],
        },
        "services": _services(),
    }


@router.get("/software")
def software_info(refresh: bool = False, _=Depends(require_admin)):
    """Current build plus latest GitHub release and self-update capability."""
    return software_status(refresh=refresh)


@router.post("/software/apply")
def software_apply(
    payload: SoftwareUpdateApplyRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    try:
        return apply_update(db, admin, payload.version)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except DockerAPIError as exc:
        raise HTTPException(502, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/tls")
def https_status(_=Depends(require_admin)):
    return tls_status()


@router.post("/tls/request")
def https_request(
    payload: TlsCertificateRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    challenge = (payload.challenge or "http").strip().lower()
    try:
        if challenge == "dns":
            return start_dns_request(
                db, admin, payload.domain, payload.email, payload.staging,
            )
        if challenge != "http":
            raise ValueError("Unknown challenge type")
        return request_certificate(
            db, admin, payload.domain, payload.email, payload.staging,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Let's Encrypt request timed out") from exc
    except (RuntimeError, OSError) as exc:
        raise HTTPException(400, f"Certificate request failed: {exc}") from exc


@router.post("/tls/dns/continue")
def https_dns_continue(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    try:
        return continue_dns_request(db, admin)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/tls/dns/cancel")
def https_dns_cancel(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    try:
        return cancel_dns_request(db, admin)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/tls/renew")
def https_renew(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    try:
        return renew_certificate(db, admin)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Let's Encrypt renewal timed out") from exc
    except (RuntimeError, OSError) as exc:
        raise HTTPException(400, f"Certificate renewal failed: {exc}") from exc


@router.get("/backups")
def list_backups(_=Depends(require_admin)):
    return _list_backups()


@router.post("/backups", status_code=201)
def create_backup(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """Create a consistent online SQLite snapshot (including WAL data)."""
    db_file = _database_path()
    if not db_file.is_file():
        raise HTTPException(404, "Database file not found")
    target = _new_backup_target()
    name = target.name

    source = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        destination = sqlite3.connect(str(target))
        try:
            source.backup(destination)
        finally:
            destination.close()
    except sqlite3.Error as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(500, f"Backup failed: {exc}") from exc
    finally:
        source.close()

    info = _backup_info(target)
    db.add(AuditLog(
        user_id=admin.id, action="system.backup.create", entity="system",
        details={"filename": name, "size_bytes": info["size_bytes"]},
    ))
    db.commit()
    return info


@router.get("/backups/{filename}/download")
def download_backup(filename: str, _=Depends(require_admin)):
    path = _backup_record(filename)
    return FileResponse(
        str(path), media_type="application/octet-stream", filename=filename,
    )


@router.delete("/backups/{filename}")
def delete_backup(filename: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    path = _backup_record(filename)
    path.unlink()
    db.add(AuditLog(
        user_id=admin.id, action="system.backup.delete", entity="system",
        details={"filename": filename},
    ))
    db.commit()
    return {"deleted": filename}


def _perform_restore(
    backup_path: Path, source_name: str, db: Session, admin: User,
) -> dict:
    """Validate a backup file, take a safety backup, swap the live DB and restart."""
    _validate_backup_database(backup_path)
    db_file = _database_path()
    if not db_file.is_file():
        raise HTTPException(404, "Live database file not found")

    admin_id = admin.id
    # Keep a reversible copy of the current database before overwriting it.
    safety = create_backup(db, admin)

    temp_path = db_file.with_name(f".{db_file.name}.restore-{time.time_ns()}")
    try:
        shutil.copy2(backup_path, temp_path)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(500, f"Could not prepare restore file: {exc}") from exc

    try:
        # Close the request session and stop background writers before swapping files.
        db.close()
        scheduler_service.shutdown_scheduler()
        engine.dispose()
        os.replace(temp_path, db_file)
        for suffix in ("-wal", "-shm"):
            db_file.with_name(db_file.name + suffix).unlink(missing_ok=True)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(500, f"Restore failed: {exc}") from exc

    _record_restore_audit(db_file, admin_id, source_name, safety["filename"])
    _schedule_restart("backend")
    return {
        "restored": source_name,
        "safety_backup": safety["filename"],
        "restarting": True,
        "message": f"Restored {source_name}; backend restarting",
    }


@router.post("/backups/{filename}/restore")
def restore_backup(filename: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """Replace the live database with a server-side backup after a safety snapshot."""
    return _perform_restore(_backup_record(filename), filename, db, admin)


@router.post("/backups/restore-upload")
async def restore_uploaded_backup(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Restore from a local .db backup chosen by the administrator."""
    source_name = os.path.basename((file.filename or "").replace("\\", "/")).strip()
    source_name = (source_name or "uploaded-backup.db")[:200]
    directory = _backup_dir()
    directory.mkdir(parents=True, exist_ok=True)
    upload_path = directory / f".upload-{time.time_ns()}.db"
    size = 0
    try:
        with upload_path.open("wb") as target:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_RESTORE_UPLOAD_BYTES:
                    raise HTTPException(413, "Backup file is too large (max 1 GB)")
                target.write(chunk)
        if size == 0:
            raise HTTPException(400, "Uploaded backup file is empty")
        return _perform_restore(upload_path, source_name, db, admin)
    finally:
        await file.close()
        upload_path.unlink(missing_ok=True)


@router.post("/services/{name}/restart")
def restart_service(name: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """Restart a supervised service from a detached process so this request completes."""
    known = {item["name"] for item in _services()}
    if name not in known:
        raise HTTPException(404, f"Unknown service '{name}'")

    _schedule_restart(name)
    db.add(AuditLog(
        user_id=admin.id, action=f"system.service.restart.{name}", entity="system",
        details={"service": name},
    ))
    db.commit()
    return {"service": name, "restarting": True, "message": f"Restart of {name} initiated"}
