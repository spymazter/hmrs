from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "Vittala HRMS"
    ORGANIZATION_NAME: str = "Vittala International Institute of Ophthalmology"
    APP_VERSION: str = "1.0.0"
    APP_COMMIT: str = "dev"
    SECRET_KEY: str = "please-change-this-secret-key-in-production"
    # Browser session cookie: HttpOnly, Secure (HTTPS only), SameSite=Strict.
    SESSION_COOKIE_NAME: str = "hrms_session"
    SESSION_TIMEOUT_MINUTES: int = 15
    # "Keep me signed in" sessions (used by the Android app / trusted devices).
    REMEMBER_ME_DAYS: int = 30
    COOKIE_SECURE: bool = True

    # Automatic HTTPS renewal (Let's Encrypt TLS-ALPN-01 via lego).
    TLS_RENEW_BEFORE_DAYS: int = 30
    TLS_RENEW_CHECK_HOURS: int = 12

    # Contract employees receive renewal notifications this many days before expiry.
    CONTRACT_RENEWAL_NOTICE_DAYS: int = 60

    # First-login security: new accounts must complete onboarding and set a new
    # password before using the app. Set FORCE_NEW_USER_PASSWORD_RESET=false only
    # as a temporary override for bulk onboarding/testing.
    FORCE_NEW_USER_PASSWORD_RESET: bool = True

    # Software update settings (admin-only System page).
    GITHUB_REPO: str = "spymazter/hmrs"
    GITHUB_TOKEN: str = ""
    UPDATE_IMAGE_REPO: str = "spymazter/hmrs"
    UPDATE_CONTAINER_NAME: str = "hrms"
    SELF_UPDATE_ENABLED: bool = False
    DOCKER_SOCKET: str = "/var/run/docker.sock"
    DOCKER_HOST_SOCKET: str = "/var/run/docker.sock"
    UPDATE_CHECK_TTL_SECONDS: int = 300

    # Used only when the database is created for the first time. For an existing
    # database, reset credentials with: python -m cli.admin reset-password
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "admin123"

    # SQLite by default (persisted through a docker volume).
    DATABASE_URL: str = "sqlite:///./data/hrms.db"

    # Biometric device configuration.
    # DEVICE_MODE: "simulate" (generates demo punches) or "live" (talks to the device).
    DEVICE_MODE: str = "simulate"
    DEVICE_IP: str = "192.168.20.90"
    DEVICE_PORT: int = 4370
    DEVICE_TIMEOUT: int = 5
    DEVICE_SYNC_INTERVAL_MINUTES: int = 10
    AUTO_CREATE_DEVICE_USERS: bool = True
    DEFAULT_SHIFT_NAME: str = "General Shift"

    PDF_DIR: str = "./data/pdfs"
    DOCUMENT_DIR: str = "./data/documents"
    CIRCULAR_DIR: str = "./data/circulars"
    CORS_ORIGINS: str = "*"

    # Attendance/punch logs are kept for at least this many days.  There is no
    # automatic purge inside the window; historical data is never deleted by
    # the normal sync or recompute flows.
    LOG_RETENTION_DAYS: int = 365

    # Automatic daily database backup at local 00:00 and age-based retention.
    BACKUP_RETENTION_DAYS: int = 7
    BACKUP_HOUR: int = 0
    BACKUP_MINUTE: int = 0

    # Advanced attendance engine defaults.  These can be overridden at runtime
    # from the Attendance → Advanced reports → Engine settings panel.
    PAIRING_MODE: str = "strict"  # strict | first_last
    PUNCH_DEBOUNCE_MINUTES: int = 2
    HALF_DAY_HOURS: float = 4.5
    FULL_DAY_HOURS: float = 8.0
    OT_MIN_MINUTES: int = 30
    OT_ROUND_MINUTES: int = 15
    OT_MULTIPLIER: float = 1.5
    HOLIDAY_OT_MULTIPLIER: float = 2.0
    WEEKOFF_OT_MULTIPLIER: float = 2.0
    SANDWICH_RULE: bool = False
    CONTINUOUS_ABSENCE_DAYS: int = 3
    LATE_PENALTY_INSTANCES: int = 3
    LATE_PENALTY_DAYS: float = 0.5

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
