import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, inspect, text
from sqlalchemy.orm import Session

from app.auth import require, require_admin
from app.config import settings
from app.database import engine, get_db
from app.models import (
    AttendanceRecord, AuditLog, PunchLog, User, UserDailyActivity, UserLoginEvent,
)
from app.services.app_usage import active_cutoff
from app.schemas import SoftwareUpdateApplyRequest, TlsCertificateRequest
from app.services import scheduler as scheduler_service
from app.services.docker_api import DockerAPIError
from app.services.software_update import apply_update, software_status
from app.services.tls import (
    cancel_dns_request, continue_dns_request, renew_certificate,
    request_certificate, start_dns_request, tls_status,
)

router = APIRouter(prefix="/api/system", tags=["System"])

BACKUP_NAME = re.compile(r"^hrms_\d{8}_\d{6}(?:_\d+)?\.(?:zip|db)$")
BACKUP_ASSET_DIRS = (
    ("documents", "DOCUMENT_DIR"),
    ("pdfs", "PDF_DIR"),
    ("circulars", "CIRCULAR_DIR"),
)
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
    is_archive = path.suffix.lower() == ".zip"
    return {
        "filename": path.name,
        "size_bytes": stat.st_size,
        "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "format": "archive" if is_archive else "database",
        "includes_files": is_archive,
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
    target = directory / f"hrms_{stamp}.zip"
    counter = 2
    while target.exists():
        target = directory / f"hrms_{stamp}_{counter}.zip"
        counter += 1
    return target


def _asset_directories() -> list[tuple[str, Path]]:
    return [
        (label, Path(getattr(settings, attr)))
        for label, attr in BACKUP_ASSET_DIRS
    ]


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


def _validate_zip_paths(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                normalized = name.replace("\\", "/")
                if normalized.startswith("/") or any(part == ".." for part in normalized.split("/")):
                    raise HTTPException(400, "Backup archive contains an unsafe path")
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, "Selected file is not a valid backup archive") from exc


def _backup_kind(path: Path) -> str:
    if path.suffix.lower() == ".zip" or zipfile.is_zipfile(path):
        _validate_zip_paths(path)
        try:
            with zipfile.ZipFile(path) as archive, tempfile.NamedTemporaryFile(
                dir=path.parent, suffix=".db", delete=False,
            ) as temp_file:
                temp_path = Path(temp_file.name)
                try:
                    with archive.open("hrms.db") as source:
                        shutil.copyfileobj(source, temp_file)
                except KeyError as exc:
                    temp_path.unlink(missing_ok=True)
                    raise HTTPException(400, "Backup archive does not contain the HRMS database") from exc
            try:
                _validate_backup_database(temp_path)
            finally:
                temp_path.unlink(missing_ok=True)
        except zipfile.BadZipFile as exc:
            raise HTTPException(400, "Selected file is not a valid backup archive") from exc
        return "archive"
    _validate_backup_database(path)
    return "database"


def _extract_restore_workspace(backup_path: Path, kind: str, target_dir: Path) -> tuple[Path, Path | None]:
    db_target = target_dir / "hrms.db"
    if kind == "database":
        shutil.copy2(backup_path, db_target)
        return db_target, None
    assets_root = target_dir / "files"
    assets_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(backup_path) as archive:
        with archive.open("hrms.db") as source, db_target.open("wb") as destination:
            shutil.copyfileobj(source, destination)
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith("files/"):
                continue
            relative = info.filename[len("files/"):]
            normalized = relative.replace("\\", "/")
            if not normalized or normalized.startswith("/") or any(
                part == ".." for part in normalized.split("/")
            ):
                continue
            destination = assets_root / normalized
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, destination.open("wb") as target:
                shutil.copyfileobj(source, target)
    return db_target, assets_root


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _replace_asset_directories(assets_root: Path) -> int:
    swapped: list[tuple[Path, Path | None]] = []
    restored_files = 0
    try:
        for label, attr in BACKUP_ASSET_DIRS:
            target = Path(getattr(settings, attr))
            source = assets_root / label
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = target.parent / f".{target.name}.restore-{time.time_ns()}"
            if source.exists():
                shutil.copytree(source, staged)
                restored_files += sum(len(files) for _, _, files in os.walk(source))
            else:
                staged.mkdir(parents=True)
            previous = None
            if target.exists():
                previous = target.parent / f".{target.name}.old-{time.time_ns()}"
                os.replace(target, previous)
            os.replace(staged, target)
            swapped.append((target, previous))
    except Exception:
        for target, previous in reversed(swapped):
            try:
                _remove_path(target)
                if previous is not None and previous.exists():
                    os.replace(previous, target)
            except OSError:
                pass
        raise
    else:
        for _target, previous in swapped:
            if previous is not None:
                try:
                    _remove_path(previous)
                except OSError:
                    pass
    return restored_files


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


@router.get("/app-usage")
def app_usage_summary(
    days: int = Query(30, ge=7, le=90),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Admin-only web vs Android app usage statistics."""
    now = datetime.now()
    today = now.date()
    window_days = max(days, 30)
    first_day = today - timedelta(days=window_days - 1)
    events_start = datetime.combine(first_day, datetime.min.time())
    today_start = datetime.combine(today, datetime.min.time())
    week_start = datetime.combine(today - timedelta(days=6), datetime.min.time())
    month_start = datetime.combine(today - timedelta(days=29), datetime.min.time())

    users = db.query(User).order_by(User.username).all()
    login_events = (
        db.query(UserLoginEvent)
        .filter(UserLoginEvent.created_at >= events_start)
        .all()
    )
    activities = (
        db.query(UserDailyActivity)
        .filter(UserDailyActivity.activity_date >= first_day)
        .all()
    )
    max_event_ids = db.query(func.max(UserLoginEvent.id)).group_by(UserLoginEvent.user_id).subquery()
    latest_login_events = (
        db.query(UserLoginEvent)
        .filter(UserLoginEvent.id.in_(db.query(max_event_ids.c[0])))
        .all()
    )
    latest_login_by_user = {event.user_id: event for event in latest_login_events}
    cutoff = active_cutoff(now)

    def distinct_users(items) -> int:
        return len({item.user_id for item in items})

    def platform_stats(platform: str) -> dict:
        platform_events = [event for event in login_events if event.platform == platform]
        ev_today = [e for e in platform_events if e.created_at >= today_start]
        ev_7d = [e for e in platform_events if e.created_at >= week_start]
        ev_30d = [e for e in platform_events if e.created_at >= month_start]
        act_today = [a for a in activities if a.platform == platform and a.activity_date == today]
        act_7d = [a for a in activities if a.platform == platform and a.activity_date >= today - timedelta(days=6)]
        act_30d = [a for a in activities if a.platform == platform and a.activity_date >= today - timedelta(days=29)]
        return {
            "logins_today": len(ev_today),
            "logins_7d": len(ev_7d),
            "logins_30d": len(ev_30d),
            "login_users_today": distinct_users(ev_today),
            "login_users_7d": distinct_users(ev_7d),
            "login_users_30d": distinct_users(ev_30d),
            "users_today": distinct_users(act_today),
            "users_7d": distinct_users(act_7d),
            "users_30d": distinct_users(act_30d),
        }

    web = platform_stats("web")
    android = platform_stats("android")
    today_events = [e for e in login_events if e.created_at >= today_start]
    week_events = [e for e in login_events if e.created_at >= week_start]
    month_events = [e for e in login_events if e.created_at >= month_start]
    today_activity = [a for a in activities if a.activity_date == today]
    week_activity = [a for a in activities if a.activity_date >= today - timedelta(days=6)]
    month_activity = [a for a in activities if a.activity_date >= today - timedelta(days=29)]
    active_now = len({
        activity.user_id for activity in today_activity
        if activity.last_seen_at is not None and activity.last_seen_at >= cutoff
    })

    trend = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        day_activity = [a for a in activities if a.activity_date == day]
        day_events = [e for e in login_events if e.created_at.date() == day]
        web_users = {a.user_id for a in day_activity if a.platform == "web"}
        android_users = {a.user_id for a in day_activity if a.platform == "android"}
        trend.append({
            "date": day.isoformat(),
            "label": day.strftime("%d %b"),
            "web_users": len(web_users),
            "android_users": len(android_users),
            "total_users": len(web_users | android_users),
            "web_logins": sum(1 for e in day_events if e.platform == "web"),
            "android_logins": sum(1 for e in day_events if e.platform == "android"),
        })

    activity_by_user: dict[int, list[UserDailyActivity]] = {}
    for activity in activities:
        activity_by_user.setdefault(activity.user_id, []).append(activity)
    logins_by_user: dict[int, list[UserLoginEvent]] = {}
    for event in login_events:
        logins_by_user.setdefault(event.user_id, []).append(event)

    user_rows = []
    for user in users:
        latest = latest_login_by_user.get(user.id)
        user_activities = activity_by_user.get(user.id, [])
        last_activity = max(
            user_activities,
            key=lambda item: item.last_seen_at or datetime.min,
            default=None,
        )
        user_events_30d = [
            event for event in logins_by_user.get(user.id, [])
            if event.created_at >= month_start
        ]
        last_seen_at = (
            last_activity.last_seen_at if last_activity and last_activity.last_seen_at
            else (latest.created_at if latest else user.last_login)
        )
        last_seen_platform = (
            last_activity.platform if last_activity and last_activity.last_seen_at
            else (latest.platform if latest else None)
        )
        user_rows.append({
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "employee_code": user.employee.employee_code if user.employee else None,
            "is_active": bool(user.is_active),
            "roles": sorted({
                role.name for group in (user.groups or []) for role in (group.roles or [])
            } | {role.name for role in (user.roles or [])}),
            "last_login": user.last_login.isoformat(timespec="seconds") if user.last_login else None,
            "last_login_platform": latest.platform if latest else None,
            "last_seen_at": last_seen_at.isoformat(timespec="seconds") if last_seen_at else None,
            "last_seen_platform": last_seen_platform,
            "web_logins_30d": sum(1 for e in user_events_30d if e.platform == "web"),
            "android_logins_30d": sum(1 for e in user_events_30d if e.platform == "android"),
        })
    user_rows.sort(key=lambda row: (
        row["last_seen_at"] is None,
        str(row["last_seen_at"] or ""),
        str(row["full_name"] or row["username"]).casefold(),
    ), reverse=False)
    # Most recently seen first, then name.
    user_rows.sort(key=lambda row: (row["last_seen_at"] is not None, str(row["last_seen_at"] or "")), reverse=True)

    earliest_event = db.query(func.min(UserLoginEvent.created_at)).scalar()
    earliest_activity = db.query(func.min(UserDailyActivity.first_seen_at)).scalar()
    starts = [value for value in (earliest_event, earliest_activity) if value is not None]
    tracking_since = min(starts).date().isoformat() if starts else None

    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "period_days": days,
        "tracking_since": tracking_since,
        "totals": {
            "total_accounts": len(users),
            "active_accounts": sum(1 for user in users if user.is_active),
            "active_now": active_now,
            "users_logged_in_today": distinct_users(today_events),
            "users_logged_in_7d": distinct_users(week_events),
            "users_logged_in_30d": distinct_users(month_events),
            "users_active_today": distinct_users(today_activity),
            "users_active_7d": distinct_users(week_activity),
            "users_active_30d": distinct_users(month_activity),
            "web_logins_today": web["logins_today"],
            "web_logins_7d": web["logins_7d"],
            "web_logins_30d": web["logins_30d"],
            "android_logins_today": android["logins_today"],
            "android_logins_7d": android["logins_7d"],
            "android_logins_30d": android["logins_30d"],
            "web_users_30d": web["users_30d"],
            "android_users_30d": android["users_30d"],
        },
        "platforms": {"web": web, "android": android},
        "trend": trend,
        "users": user_rows,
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
    """Create a consistent online snapshot including uploaded files and PDFs."""
    db_file = _database_path()
    if not db_file.is_file():
        raise HTTPException(404, "Database file not found")
    target = _new_backup_target()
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
            for label, directory in _asset_directories():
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
                    "file_counts": file_counts,
                }, indent=2),
            )
        os.replace(temp_archive, target)
    except (sqlite3.Error, OSError) as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(500, f"Backup failed: {exc}") from exc
    finally:
        source.close()
        snapshot.unlink(missing_ok=True)
        temp_archive.unlink(missing_ok=True)

    info = _backup_info(target)
    db.add(AuditLog(
        user_id=admin.id, action="system.backup.create", entity="system",
        details={
            "filename": target.name,
            "size_bytes": info["size_bytes"],
            "file_counts": file_counts,
        },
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
    """Validate a backup, take a safety backup, swap DB + asset files and restart."""
    kind = _backup_kind(backup_path)
    db_file = _database_path()
    if not db_file.is_file():
        raise HTTPException(404, "Live database file not found")

    admin_id = admin.id
    directory = _backup_dir()
    directory.mkdir(parents=True, exist_ok=True)
    restored_files = 0
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=directory) as workspace:
        workspace_path = Path(workspace)
        try:
            db_source, assets_root = _extract_restore_workspace(backup_path, kind, workspace_path)
        except (OSError, zipfile.BadZipFile) as exc:
            raise HTTPException(500, f"Could not prepare restore file: {exc}") from exc

        # Keep a reversible copy of the current database and uploaded files before overwriting.
        safety = create_backup(db, admin)

        temp_path = db_file.with_name(f".{db_file.name}.restore-{time.time_ns()}")
        try:
            shutil.copy2(db_source, temp_path)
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
            if assets_root is not None:
                restored_files = _replace_asset_directories(assets_root)
        except (OSError, shutil.Error) as exc:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(500, f"Restore failed: {exc}") from exc

    _record_restore_audit(db_file, admin_id, source_name, safety["filename"])
    _schedule_restart("backend")
    return {
        "restored": source_name,
        "safety_backup": safety["filename"],
        "restarting": True,
        "documents_restored": restored_files,
        "message": f"Restored {source_name}; backend restarting",
    }


@router.post("/backups/{filename}/restore")
def restore_backup(filename: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """Replace the live database/files with a server-side backup after a safety snapshot."""
    return _perform_restore(_backup_record(filename), filename, db, admin)


@router.post("/backups/restore-upload")
async def restore_uploaded_backup(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Restore from a local backup archive (.zip) or legacy SQLite (.db) file."""
    source_name = os.path.basename((file.filename or "").replace("\\", "/")).strip()
    source_name = (source_name or "uploaded-backup.zip")[:200]
    directory = _backup_dir()
    directory.mkdir(parents=True, exist_ok=True)
    upload_path = directory / f".upload-{time.time_ns()}.bin"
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
