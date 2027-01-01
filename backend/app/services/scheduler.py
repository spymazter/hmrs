import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from app.config import settings

_scheduler: BackgroundScheduler | None = None


def scheduled_sync():
    from app.database import SessionLocal
    from app.models import Device
    from app.services.audit import log_system_action
    from app.services.biometric import sync_device

    db = SessionLocal()
    try:
        for device in db.query(Device).filter(Device.is_active.is_(True)).all():
            try:
                result = sync_device(db, device)
                if result.get("success") and (result.get("new_punches") or result.get("new_employees")):
                    log_system_action(
                        db,
                        "system.scheduled_sync",
                        "punch_log",
                        details={
                            "device_id": device.id,
                            "new_punches": result.get("new_punches", 0),
                            "new_employees": result.get("new_employees", 0),
                            "message": result.get("message", ""),
                        },
                    )
                    db.commit()
            except Exception:
                db.rollback()
    except Exception:
        pass
    finally:
        db.close()


def scheduled_tls_renewal():
    """Check certificate expiry and renew automatically via TLS-ALPN-01 when due."""
    from app.services import tls

    try:
        result = tls.auto_renew_tls_if_due()
        return result
    except Exception:
        return {"status": "error"}


def scheduled_email_reports():
    """Send any email report schedules that are due at the current local minute."""
    try:
        from app.services.email_reports import run_due_email_reports
        return run_due_email_reports()
    except Exception:
        return []


def scheduled_daily_backup():
    """Create the daily 00:00 backup and remove backups older than retention."""
    try:
        from app.services.backups import scheduled_daily_backup as run_backup
        return run_backup()
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def start_scheduler():
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return
    _scheduler = BackgroundScheduler(timezone="UTC")
    _scheduler.add_job(
        scheduled_sync,
        trigger="interval",
        minutes=max(1, settings.DEVICE_SYNC_INTERVAL_MINUTES),
        id="biometric-sync",
        replace_existing=True,
        next_run_time=datetime.now() + timedelta(seconds=20),
    )
    _scheduler.add_job(
        scheduled_tls_renewal,
        trigger="interval",
        hours=max(1, settings.TLS_RENEW_CHECK_HOURS),
        id="tls-auto-renew",
        replace_existing=True,
        next_run_time=datetime.now() + timedelta(seconds=60),
    )
    _scheduler.add_job(
        scheduled_email_reports,
        trigger="interval",
        seconds=30,
        id="email-report-scheduler",
        replace_existing=True,
        next_run_time=datetime.now() + timedelta(seconds=30),
        max_instances=1,
        coalesce=True,
    )
    local_tz = ZoneInfo(os.environ.get("TZ") or "Asia/Kolkata")
    _scheduler.add_job(
        scheduled_daily_backup,
        trigger="cron",
        hour=settings.BACKUP_HOUR,
        minute=settings.BACKUP_MINUTE,
        timezone=local_tz,
        id="daily-backup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.start()


def shutdown_scheduler():
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
