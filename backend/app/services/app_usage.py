"""Login and web/Android app usage tracking for the Admin usage dashboard."""

from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.models import User, UserDailyActivity, UserLoginEvent

ACTIVE_NOW_MINUTES = 15
ACTIVITY_TOUCH_SECONDS = 60


def detect_platform(request) -> str:
    """Return 'android' for the Android WebView app, otherwise 'web'."""
    if request is None:
        return "web"
    try:
        user_agent = request.headers.get("user-agent", "") or ""
    except Exception:
        user_agent = ""
    return "android" if "hrmsandroid" in user_agent.lower() else "web"


def client_ip(request) -> str | None:
    if request is None:
        return None
    try:
        forwarded = request.headers.get("x-forwarded-for") or request.headers.get("x-real-ip")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
        client = getattr(request, "client", None)
        host = getattr(client, "host", None) if client else None
        return str(host)[:64] if host else None
    except Exception:
        return None


def user_agent_text(request) -> str | None:
    if request is None:
        return None
    try:
        value = request.headers.get("user-agent")
        return str(value)[:500] if value else None
    except Exception:
        return None


def _daily_row(db: Session, user_id: int, platform: str, day: date):
    return (
        db.query(UserDailyActivity)
        .filter(
            UserDailyActivity.user_id == user_id,
            UserDailyActivity.platform == platform,
            UserDailyActivity.activity_date == day,
        )
        .first()
    )


def _touch_daily(
    db: Session, user: User, platform: str, now: datetime, login: bool,
) -> None:
    day = now.date()
    row = _daily_row(db, user.id, platform, day)
    if row is None:
        row = UserDailyActivity(
            user_id=user.id,
            activity_date=day,
            platform=platform,
            first_seen_at=now,
            last_seen_at=now,
            login_count=1 if login else 0,
        )
        db.add(row)
        return
    if login:
        row.login_count = (row.login_count or 0) + 1
    if (
        login
        or row.last_seen_at is None
        or (now - row.last_seen_at).total_seconds() >= ACTIVITY_TOUCH_SECONDS
        or row.last_seen_at < row.first_seen_at
    ):
        row.last_seen_at = now


def record_login(
    db: Session, user: User, request, now: datetime | None = None,
) -> None:
    """Record a successful login and update the user's daily activity row."""
    now = now or datetime.now()
    platform = detect_platform(request)
    db.add(UserLoginEvent(
        user_id=user.id,
        platform=platform,
        user_agent=user_agent_text(request),
        ip_address=client_ip(request),
        created_at=now,
    ))
    _touch_daily(db, user, platform, now, login=True)


def record_activity(
    db: Session, user: User, request, now: datetime | None = None,
) -> bool:
    """Record authenticated session activity (throttled per user/platform/minute)."""
    if request is None:
        return False
    now = now or datetime.now()
    platform = detect_platform(request)
    day = now.date()
    row = _daily_row(db, user.id, platform, day)
    if row is not None and row.last_seen_at is not None:
        if (now - row.last_seen_at).total_seconds() < ACTIVITY_TOUCH_SECONDS:
            return False
    _touch_daily(db, user, platform, now, login=False)
    return True


def active_cutoff(now: datetime | None = None) -> datetime:
    return (now or datetime.now()) - timedelta(minutes=ACTIVE_NOW_MINUTES)
