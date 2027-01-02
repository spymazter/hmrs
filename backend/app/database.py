import json
import os
from datetime import date

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from app.config import settings

DATABASE_URL = settings.DATABASE_URL
IS_SQLITE = DATABASE_URL.startswith("sqlite")

if IS_SQLITE:
    db_path = DATABASE_URL.replace("sqlite:///", "", 1)
    directory = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(directory, exist_ok=True)

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if IS_SQLITE else {},
    pool_pre_ping=True,
)

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# Lightweight, idempotent column migrations for the SQLite database.  This keeps
# existing installations working without losing any attendance/payroll data.
_COLUMN_MIGRATIONS = {
    "attendance_records": {
        "lunch_in": "DATETIME",
        "lunch_out": "DATETIME",
    },
    "employees": {
        "alternate_phone": "VARCHAR(30)",
        "date_of_birth": "DATE",
        "blood_group": "VARCHAR(10)",
        "emergency_contact_name": "VARCHAR(100)",
        "emergency_contact_phone": "VARCHAR(30)",
        "emergency_contact_relationship": "VARCHAR(50)",
        "address": "TEXT",
        "nominee_name": "VARCHAR(100)",
        "nominee_relationship": "VARCHAR(50)",
        "location_id": "INTEGER",
        "shift_group_id": "INTEGER",
        "identity_key": "VARCHAR(64)",
        "ctc": "FLOAT",
        "probation_months": "INTEGER",
        "confirmation_date": "DATE",
        "father_or_spouse_name": "VARCHAR(120)",
        "pan_number": "VARCHAR(30)",
        "aadhaar_number": "VARCHAR(40)",
        "pf_number": "VARCHAR(50)",
        "esi_number": "VARCHAR(50)",
        "uan": "VARCHAR(30)",
        "bank_name": "VARCHAR(120)",
        "bank_account": "VARCHAR(50)",
        "bank_ifsc": "VARCHAR(20)",
        "employment_type": "VARCHAR(30) DEFAULT 'Permanent'",
        "contract_end_date": "DATE",
        "contract_leave_days": "INTEGER",
        "biometric_exempt": "BOOLEAN DEFAULT 0",
        "biometric_exempt_note": "VARCHAR(255)",
        "staff_category": "VARCHAR(30) DEFAULT 'Employee'",
    },
    "letters": {
        "body_snapshot": "TEXT",
    },
    "employee_documents": {
        "letter_id": "INTEGER",
    },
    "users": {
        "profile_completed": "BOOLEAN DEFAULT 0 NOT NULL",
        "identity_key": "VARCHAR(64)",
    },
    "shifts": {
        "shift_type": "VARCHAR(20) DEFAULT 'fixed'",
        "target_hours": "FLOAT",
        "break_minutes": "INTEGER DEFAULT 0",
        "rotation_group": "VARCHAR(50)",
        "shift_group_id": "INTEGER",
    },
    "shift_groups": {
        "designation_ids": "JSON DEFAULT '[]'",
    },
    "punch_logs": {
        "verify_mode": "VARCHAR(30)",
        "device_serial": "VARCHAR(100)",
    },
    "devices": {
        "serial_number": "VARCHAR(100)",
        "location_id": "INTEGER",
    },
    "device_sync_jobs": {
        "full_history": "BOOLEAN DEFAULT 0",
    },
    "leave_types": {
        "code": "VARCHAR(20)",
        "is_active": "BOOLEAN DEFAULT 1",
    },
    "leave_requests": {
        "manager_approved_by": "INTEGER",
        "manager_approved_at": "DATETIME",
        "hr_verified_by": "INTEGER",
        "hr_verified_at": "DATETIME",
        "verification_notes": "TEXT",
        "final_approved_by": "INTEGER",
        "final_approved_at": "DATETIME",
        "final_decided_by": "INTEGER",
        "final_decided_at": "DATETIME",
        "rejected_by": "INTEGER",
        "reject_reason": "TEXT",
        "decided_at": "DATETIME",
        "is_full_day": "BOOLEAN DEFAULT 1",
        "restricted_holiday_id": "INTEGER",
    },
    "payslips": {
        "da": "FLOAT DEFAULT 0",
        "conveyance": "FLOAT DEFAULT 0",
        "medical_allowance": "FLOAT DEFAULT 0",
        "special_allowance": "FLOAT DEFAULT 0",
        "lop_days": "FLOAT DEFAULT 0",
        "lop_amount": "FLOAT DEFAULT 0",
        "professional_charges": "FLOAT DEFAULT 0",
        "advance_deduction": "FLOAT DEFAULT 0",
    },
    "salary_advances": {
        "opening_recovered": "FLOAT DEFAULT 0",
    },
    "salary_structures": {
        "da": "FLOAT DEFAULT 0",
        "medical_allowance": "FLOAT DEFAULT 0",
        "tds_percentage": "FLOAT DEFAULT 0",
        "is_professional_fee": "BOOLEAN DEFAULT 0",
        "professional_charges": "FLOAT DEFAULT 0",
    },
}


def _migrate_identity_reservations() -> None:
    """Make employee codes, device UIDs and user links permanent identities."""
    statements = [
        "UPDATE employees SET identity_key = lower(hex(randomblob(16))) "
        "WHERE identity_key IS NULL OR identity_key = ''",
        "UPDATE users SET identity_key = lower(hex(randomblob(16))) "
        "WHERE identity_key IS NULL OR identity_key = ''",
        """
        CREATE TABLE IF NOT EXISTS identifier_reservations (
            id INTEGER PRIMARY KEY,
            kind VARCHAR(40) NOT NULL,
            value VARCHAR(100) NOT NULL,
            owner_key VARCHAR(64) NOT NULL,
            employee_id INTEGER,
            user_id INTEGER,
            created_at DATETIME NOT NULL,
            CONSTRAINT uq_identifier_reservation UNIQUE (kind, value)
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_identifier_reservations_owner "
        "ON identifier_reservations (owner_key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_employees_identity_key "
        "ON employees (identity_key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_identity_key "
        "ON users (identity_key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_employee_id "
        "ON users (employee_id) WHERE employee_id IS NOT NULL",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_employees_employee_code_ci "
        "ON employees (lower(trim(employee_code)))",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_employees_device_user_id_ci "
        "ON employees (lower(trim(device_user_id))) "
        "WHERE device_user_id IS NOT NULL AND trim(device_user_id) <> ''",
        """
        INSERT OR IGNORE INTO identifier_reservations
            (kind, value, owner_key, employee_id, created_at)
        SELECT 'employee_code', lower(trim(employee_code)), identity_key,
               id, datetime('now')
        FROM employees
        WHERE employee_code IS NOT NULL AND trim(employee_code) <> ''
          AND identity_key IS NOT NULL AND identity_key <> ''
        """,
        """
        INSERT OR IGNORE INTO identifier_reservations
            (kind, value, owner_key, employee_id, created_at)
        SELECT 'device_user_id', lower(trim(device_user_id)), identity_key,
               id, datetime('now')
        FROM employees
        WHERE device_user_id IS NOT NULL AND trim(device_user_id) <> ''
          AND identity_key IS NOT NULL AND identity_key <> ''
        """,
        """
        INSERT OR IGNORE INTO identifier_reservations
            (kind, value, owner_key, employee_id, user_id, created_at)
        SELECT 'user_employee', e.identity_key, u.identity_key,
               e.id, u.id, datetime('now')
        FROM users u JOIN employees e ON e.id = u.employee_id
        WHERE u.employee_id IS NOT NULL
          AND e.identity_key IS NOT NULL AND e.identity_key <> ''
          AND u.identity_key IS NOT NULL AND u.identity_key <> ''
        """,
    ]
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def _grant_document_permissions() -> None:
    """Give existing installs the new employee-document permissions."""
    grants = {
        "admin": {"document.view", "document.manage", "document.hr"},
        "hr manager": {"document.view", "document.manage", "document.hr"},
        "employee": {"document.view"},
    }
    with engine.begin() as connection:
        rows = connection.execute(text("SELECT id, name, permissions FROM roles")).fetchall()
        for row in rows:
            wanted = grants.get((row.name or "").strip().casefold())
            if not wanted:
                continue
            try:
                permissions = json.loads(row.permissions or "[]")
            except (TypeError, ValueError):
                permissions = []
            updated = list(permissions)
            for code in sorted(wanted):
                if code not in updated:
                    updated.append(code)
            if updated != permissions:
                connection.execute(
                    text("UPDATE roles SET permissions = :permissions WHERE id = :id"),
                    {"permissions": json.dumps(updated), "id": row.id},
                )


def _has_marker(key: str) -> bool:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT 1 FROM app_settings WHERE key = :key"), {"key": key}
        ).first() is not None


def _set_marker(key: str, value: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (:key, :value, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')"
        ), {"key": key, "value": value})


def _create_leave_tables() -> None:
    """Create leave quota / restricted-holiday tables on existing installs."""
    statements = [
        """
        CREATE TABLE IF NOT EXISTS leave_quotas (
            id INTEGER PRIMARY KEY,
            scope VARCHAR(20) NOT NULL DEFAULT 'global',
            scope_value VARCHAR(50) NOT NULL DEFAULT 'ALL',
            employee_id INTEGER,
            leave_type_id INTEGER NOT NULL,
            year INTEGER NOT NULL,
            days FLOAT DEFAULT 0,
            updated_by INTEGER,
            updated_at DATETIME,
            CONSTRAINT uq_leave_quota_scope UNIQUE (scope, scope_value, leave_type_id, year),
            FOREIGN KEY(employee_id) REFERENCES employees(id) ON DELETE CASCADE,
            FOREIGN KEY(leave_type_id) REFERENCES leave_types(id) ON DELETE CASCADE,
            FOREIGN KEY(updated_by) REFERENCES users(id) ON DELETE SET NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS restricted_holidays (
            id INTEGER PRIMARY KEY,
            year INTEGER NOT NULL,
            holiday_date DATE NOT NULL,
            name VARCHAR(150) NOT NULL,
            reason TEXT,
            is_active BOOLEAN DEFAULT 1,
            created_by INTEGER,
            created_at DATETIME,
            CONSTRAINT uq_restricted_holiday_date UNIQUE (holiday_date),
            FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE SET NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_restricted_holidays_year ON restricted_holidays (year)",
    ]
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def _seed_leave_defaults() -> None:
    """Seed stable leave codes and the statutory yearly quotas without touching requests."""
    key = "leave_workflow_defaults_v1"
    if _has_marker(key):
        return
    with engine.begin() as connection:
        for name, code in (
            ("Casual Leave", "CL"), ("Sick Leave", "SL"), ("Earned Leave", "EL"),
            ("Unpaid Leave", "LOP"), ("Loss of Pay", "LOP"),
        ):
            connection.execute(text(
                "UPDATE leave_types SET code = :code "
                "WHERE lower(trim(name)) = :name AND (code IS NULL OR trim(code) = '') "
                "AND NOT EXISTS (SELECT 1 FROM leave_types other WHERE other.code = :code)"
            ), {"code": code, "name": name.casefold()})

        for name, code, quota, paid, color in (
            ("Restricted Holiday", "RH", 2, 1, "#8b5cf6"),
            ("Loss of Pay", "LOP", 0, 0, "#ef4444"),
        ):
            connection.execute(text(
                "INSERT INTO leave_types (name, code, is_paid, max_days_per_year, color) "
                "SELECT :name, :code, :paid, :quota, :color "
                "WHERE NOT EXISTS (SELECT 1 FROM leave_types "
                "WHERE code = :code OR lower(trim(name)) = lower(:name))"
            ), {"name": name, "code": code, "paid": paid, "quota": quota, "color": color})

        connection.execute(text(
            "UPDATE leave_types SET max_days_per_year = 18 "
            "WHERE code = 'EL' OR lower(trim(name)) = 'earned leave'"
        ))

        year = date.today().year
        for code, quota in (("CL", 12), ("EL", 18), ("RH", 2), ("LOP", 0)):
            row = connection.execute(
                text("SELECT id FROM leave_types WHERE code = :code"), {"code": code}
            ).first()
            if not row:
                continue
            connection.execute(text(
                "INSERT INTO leave_quotas (scope, scope_value, leave_type_id, year, days, updated_at) "
                "VALUES ('global', 'ALL', :leave_type_id, :year, :days, datetime('now')) "
                "ON CONFLICT(scope, scope_value, leave_type_id, year) DO NOTHING"
            ), {"leave_type_id": row.id, "year": year, "days": quota})
    _set_marker(key, date.today().isoformat())


def _retire_sick_leave() -> None:
    """Take Sick Leave out of the active catalogue, keeping historical rows intact."""
    key = "sick_leave_retired_v1"
    if _has_marker(key):
        return
    with engine.begin() as connection:
        connection.execute(text("UPDATE leave_types SET is_active = 1 WHERE is_active IS NULL"))
        connection.execute(text(
            "UPDATE leave_types SET is_active = 0 "
            "WHERE code = 'SL' OR lower(trim(name)) = 'sick leave'"
        ))
        connection.execute(text(
            "DELETE FROM leave_quotas WHERE leave_type_id IN "
            "(SELECT id FROM leave_types WHERE code = 'SL' OR lower(trim(name)) = 'sick leave')"
        ))
    _set_marker(key, date.today().isoformat())


def _grant_leave_permissions() -> None:
    """Give existing installs the staged leave workflow permissions."""
    all_codes = {
        "leave.manager_approve", "leave.verify", "leave.final_approve",
        "leave.quota.manage",
    }
    grants = {
        "admin": all_codes,
        "hr manager": {"leave.verify", "leave.quota.manage"},
        "manager": {"leave.manager_approve"},
    }
    with engine.begin() as connection:
        rows = connection.execute(text("SELECT id, name, permissions FROM roles")).fetchall()
        for row in rows:
            wanted = grants.get((row.name or "").strip().casefold())
            if not wanted:
                continue
            try:
                permissions = json.loads(row.permissions or "[]")
            except (TypeError, ValueError):
                permissions = []
            updated = list(permissions)
            for code in sorted(wanted):
                if code not in updated:
                    updated.append(code)
            if updated != permissions:
                connection.execute(
                    text("UPDATE roles SET permissions = :permissions WHERE id = :id"),
                    {"permissions": json.dumps(updated), "id": row.id},
                )


def _create_app_usage_tables() -> None:
    """Create login/app-usage tracking tables on existing installs."""
    statements = [
        """
        CREATE TABLE IF NOT EXISTS user_login_events (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            platform VARCHAR(16) NOT NULL DEFAULT 'web',
            user_agent VARCHAR(500),
            ip_address VARCHAR(64),
            created_at DATETIME NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_user_login_events_user_id ON user_login_events (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_user_login_events_created_at ON user_login_events (created_at)",
        """
        CREATE TABLE IF NOT EXISTS user_daily_activities (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            activity_date DATE NOT NULL,
            platform VARCHAR(16) NOT NULL DEFAULT 'web',
            first_seen_at DATETIME,
            last_seen_at DATETIME,
            login_count INTEGER DEFAULT 0,
            CONSTRAINT uq_user_daily_activity UNIQUE (user_id, activity_date, platform),
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_user_daily_activities_user_id ON user_daily_activities (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_user_daily_activities_activity_date ON user_daily_activities (activity_date)",
        "CREATE INDEX IF NOT EXISTS ix_user_daily_activities_last_seen_at ON user_daily_activities (last_seen_at)",
    ]
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def _create_email_report_tables() -> None:
    """Create scheduled email report table on existing installs."""
    statement = """
        CREATE TABLE IF NOT EXISTS email_report_schedules (
            id INTEGER PRIMARY KEY,
            name VARCHAR(180) NOT NULL,
            report_key VARCHAR(80) NOT NULL,
            format VARCHAR(10) NOT NULL DEFAULT 'xlsx',
            date_range VARCHAR(30) NOT NULL DEFAULT 'previous_day',
            recipients TEXT NOT NULL,
            filters JSON,
            frequency VARCHAR(20) NOT NULL DEFAULT 'daily',
            run_time VARCHAR(5) NOT NULL DEFAULT '08:00',
            weekday INTEGER,
            day_of_month INTEGER,
            enabled BOOLEAN DEFAULT 1 NOT NULL,
            last_run_at DATETIME,
            last_status VARCHAR(20),
            last_error TEXT,
            created_by INTEGER,
            created_at DATETIME,
            updated_at DATETIME,
            FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE SET NULL
        )
    """
    with engine.begin() as connection:
        connection.execute(text(statement))


def _normalize_leave_policy_defaults() -> None:
    """Keep leave defaults aligned with current policy on every startup.

    - LOP has no fixed annual cap (legacy installs had max_days_per_year=30).
    - Current-year global quotas exist for CL 12, EL 18, RH 2 and LOP 0.
    """
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE leave_types SET max_days_per_year = 0 WHERE code = 'LOP'"
        ))
        connection.execute(text(
            "UPDATE leave_quotas SET days = 0 WHERE leave_type_id IN "
            "(SELECT id FROM leave_types WHERE code = 'LOP')"
        ))
        year = date.today().year
        for code, quota in (("CL", 12), ("EL", 18), ("RH", 2), ("LOP", 0)):
            row = connection.execute(
                text("SELECT id FROM leave_types WHERE code = :code AND is_active = 1"),
                {"code": code},
            ).first()
            if not row:
                continue
            connection.execute(text(
                "INSERT INTO leave_quotas (scope, scope_value, leave_type_id, year, days, updated_at) "
                "VALUES ('global', 'ALL', :leave_type_id, :year, :days, datetime('now')) "
                "ON CONFLICT(scope, scope_value, leave_type_id, year) DO NOTHING"
            ), {"leave_type_id": row.id, "year": year, "days": quota})


def _normalize_shift_group_designations() -> None:
    """Keep designation mappings readable even on databases created by old code."""
    with engine.begin() as connection:
        rows = connection.execute(
            text("SELECT id, designation_ids FROM shift_groups")
        ).fetchall()
        for row in rows:
            try:
                raw = json.loads(row.designation_ids) if row.designation_ids else []
            except (TypeError, ValueError):
                raw = []
            if not isinstance(raw, list):
                raw = []
            cleaned = []
            for value in raw:
                try:
                    cleaned.append(int(value))
                except (TypeError, ValueError):
                    continue
            cleaned = list(dict.fromkeys(cleaned))
            encoded = json.dumps(cleaned)
            if (row.designation_ids or "[]") != encoded:
                connection.execute(
                    text("UPDATE shift_groups SET designation_ids = :value WHERE id = :id"),
                    {"value": encoded, "id": row.id},
                )


def _create_circular_tables() -> None:
    """Create the HR notice board and its read receipts on existing installs."""
    statements = [
        """
        CREATE TABLE IF NOT EXISTS circular_notices (
            id INTEGER PRIMARY KEY,
            title VARCHAR(200) NOT NULL,
            audience VARCHAR(20) NOT NULL DEFAULT 'all',
            employee_id INTEGER,
            original_filename VARCHAR(255) NOT NULL,
            stored_filename VARCHAR(255) NOT NULL UNIQUE,
            content_type VARCHAR(100),
            size_bytes INTEGER DEFAULT 0,
            issued_date DATE,
            is_active BOOLEAN NOT NULL DEFAULT 1,
            uploaded_by INTEGER,
            created_at DATETIME,
            FOREIGN KEY(employee_id) REFERENCES employees(id) ON DELETE CASCADE,
            FOREIGN KEY(uploaded_by) REFERENCES users(id) ON DELETE SET NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_circular_notices_audience ON circular_notices (audience)",
        "CREATE INDEX IF NOT EXISTS ix_circular_notices_employee_id ON circular_notices (employee_id)",
        """
        CREATE TABLE IF NOT EXISTS circular_views (
            id INTEGER PRIMARY KEY,
            circular_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            employee_id INTEGER,
            viewed_at DATETIME,
            CONSTRAINT uq_circular_view_user UNIQUE (circular_id, user_id),
            FOREIGN KEY(circular_id) REFERENCES circular_notices(id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_circular_views_circular_id ON circular_views (circular_id)",
    ]
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def _grant_circular_permissions() -> None:
    """Give HR/admin the notice-board permission on existing installs."""
    grants = {"admin": {"circular.manage"}, "hr manager": {"circular.manage"}}
    with engine.begin() as connection:
        rows = connection.execute(text("SELECT id, name, permissions FROM roles")).fetchall()
        for row in rows:
            wanted = grants.get((row.name or "").strip().casefold())
            if not wanted:
                continue
            try:
                permissions = json.loads(row.permissions or "[]")
            except (TypeError, ValueError):
                permissions = []
            updated = list(permissions)
            for code in sorted(wanted):
                if code not in updated:
                    updated.append(code)
            if updated != permissions:
                connection.execute(
                    text("UPDATE roles SET permissions = :permissions WHERE id = :id"),
                    {"permissions": json.dumps(updated), "id": row.id},
                )


def _grant_module_permissions() -> None:
    """Grant letter and appraisal permissions to existing role records."""
    grants = {
        "admin": {
            "letter.view", "letter.manage", "letter.approve",
            "appraisal.self", "appraisal.manage", "appraisal.final",
        },
        "hr manager": {
            "letter.view", "letter.manage", "letter.approve",
            "appraisal.self", "appraisal.manage", "appraisal.final",
        },
        "manager": {"appraisal.self", "appraisal.manage"},
        "employee": {"appraisal.self"},
    }
    with engine.begin() as connection:
        rows = connection.execute(text("SELECT id, name, permissions FROM roles")).fetchall()
        for row in rows:
            wanted = grants.get((row.name or "").strip().casefold())
            if not wanted:
                continue
            try:
                permissions = json.loads(row.permissions or "[]")
            except (TypeError, ValueError):
                permissions = []
            updated = list(permissions)
            for code in sorted(wanted):
                if code not in updated:
                    updated.append(code)
            if updated != permissions:
                connection.execute(
                    text("UPDATE roles SET permissions = :permissions WHERE id = :id"),
                    {"permissions": json.dumps(updated), "id": row.id},
                )


DEFAULT_APPOINTMENT_TEMPLATE = """
<p><strong>{{company_name}}</strong><br/>{{company_address}}</p>
<p>Ref: {{letter_number}}<br/>Date: {{issue_date}}</p>
<p>Dear {{employee_name}},</p>
<p>We are pleased to appoint you as <strong>{{designation}}</strong> in our
{{department}} department at {{location}}, with effect from {{joining_date}}.</p>
<p>Your annual cost to company will be {{ctc}}. You will be on probation for
{{probation_months}} months, confirmed on {{confirmation_date}}, subject to
satisfactory performance and verification of your documents.</p>
<p>Please acknowledge acceptance by signing a copy of this letter.</p>
<p>Sincerely,<br/>{{signatory_name}}<br/>{{signatory_designation}}<br/>{{company_name}}</p>
"""

DEFAULT_OFFER_TEMPLATE = """
<p><strong>{{company_name}}</strong><br/>{{company_address}}</p>
<p>Ref: {{letter_number}}<br/>Date: {{issue_date}}</p>
<p>Dear {{candidate_name}},</p>
<p>We are pleased to offer you the position of <strong>{{designation}}</strong>
in our {{department}} department at {{location}}. Your proposed joining date is
{{joining_date}} and the annual cost to company will be {{ctc}}.</p>
<p>This offer is valid until {{offer_valid_until}} and is subject to background
verification and submission of the required documents.</p>
<p>Sincerely,<br/>{{signatory_name}}<br/>{{signatory_designation}}<br/>{{company_name}}</p>
"""


def _seed_letter_templates() -> None:
    """Install starter letter templates once; HR/admin can edit them later."""
    with engine.begin() as connection:
        # Fill only missing letterhead values; never overwrite HR's edits.
        from app.config import settings as app_settings

        for key, value in (
            ("company_name", app_settings.ORGANIZATION_NAME),
            ("company_address", ""),
            ("signatory_name", ""),
            ("signatory_designation", "HR Manager"),
        ):
            existing = connection.execute(text(
                "SELECT value FROM app_settings WHERE key = :key"
            ), {"key": key}).fetchone()
            if existing is None:
                connection.execute(text(
                    "INSERT INTO app_settings (key, value, updated_at) "
                    "VALUES (:key, :value, CURRENT_TIMESTAMP)"
                ), {"key": key, "value": value})
            elif (
                key == "company_name"
                and str(existing[0] or "").strip().casefold() in ("", "hrms")
            ):
                connection.execute(text(
                    "UPDATE app_settings SET value = :value, updated_at = CURRENT_TIMESTAMP "
                    "WHERE key = :key"
                ), {"key": key, "value": value})

        marker = connection.execute(text(
            "SELECT value FROM app_settings WHERE key = 'letter_templates_seeded_v1'"
        )).fetchone()
        if marker:
            return
        for name, letter_type, body in (
            ("Standard appointment letter", "appointment", DEFAULT_APPOINTMENT_TEMPLATE),
            ("Standard offer letter", "offer", DEFAULT_OFFER_TEMPLATE),
        ):
            connection.execute(text(
                "INSERT INTO letter_templates (name, letter_type, body, version, is_active, created_at, updated_at) "
                "VALUES (:name, :letter_type, :body, 1, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ), {"name": name, "letter_type": letter_type, "body": body.strip()})
        connection.execute(text(
            "INSERT INTO app_settings (key, value, updated_at) VALUES ('letter_templates_seeded_v1', '1', CURRENT_TIMESTAMP)"
        ))


def _backfill_letter_documents() -> None:
    """Expose letters generated before document linking under Documents."""
    from app.models import EmployeeDocument, Letter
    from app.services.employee_documents import attach_letter_pdf

    db = SessionLocal()
    try:
        linked = {
            row[0]
            for row in db.query(EmployeeDocument.letter_id)
            .filter(EmployeeDocument.letter_id.isnot(None))
            .all()
        }
        letters = (
            db.query(Letter)
            .filter(Letter.employee_id.isnot(None), Letter.pdf_filename.isnot(None))
            .all()
        )
        for letter in letters:
            if letter.id in linked:
                continue
            try:
                attach_letter_pdf(db, letter)
            except Exception:
                db.rollback()
    finally:
        db.close()


def _sync_rbac_role_rules(target_engine=None) -> None:
    """Align built-in roles with the central RBAC rules and drop unknown codes."""
    from app.permissions import ALL_CODES
    from app.rbac import ROLE_DESCRIPTIONS, ROLE_RULES

    target = target_engine or engine
    valid = set(ALL_CODES)
    rules = {name.strip().casefold(): list(codes) for name, codes in ROLE_RULES.items()}
    with target.begin() as connection:
        rows = connection.execute(text("SELECT id, name, permissions FROM roles")).fetchall()
        existing = {(row.name or "").strip().casefold() for row in rows}
        for name, codes in ROLE_RULES.items():
            if name.strip().casefold() in existing:
                continue
            connection.execute(
                text(
                    "INSERT INTO roles (name, description, permissions, is_system, created_at) "
                    "VALUES (:name, :description, :permissions, 1, datetime('now'))"
                ),
                {
                    "name": name,
                    "description": ROLE_DESCRIPTIONS.get(name, ""),
                    "permissions": json.dumps(list(codes)),
                },
            )
        rows = connection.execute(text("SELECT id, name, permissions FROM roles")).fetchall()
        for row in rows:
            key = (row.name or "").strip().casefold()
            try:
                current = json.loads(row.permissions or "[]")
            except (TypeError, ValueError):
                current = []
            updated = list(dict.fromkeys(rules.get(key, current)))
            updated = [code for code in updated if code in valid]
            if updated != current:
                connection.execute(
                    text("UPDATE roles SET permissions = :permissions WHERE id = :id"),
                    {"permissions": json.dumps(updated), "id": row.id},
                )


def run_migrations() -> None:
    """Add new columns to an existing database without recreating tables."""
    inspector = inspect(engine)
    added_profile_column = False
    added_staff_category = False

    for table, columns in _COLUMN_MIGRATIONS.items():
        existing = {column["name"] for column in inspector.get_columns(table)}
        for name, definition in columns.items():
            if name in existing:
                continue
            with engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
            existing.add(name)
            if table == "users" and name == "profile_completed":
                added_profile_column = True
            if table == "employees" and name == "staff_category":
                added_staff_category = True

    if added_profile_column:
        # Accounts that existed before onboarding was introduced are already
        # considered complete.  Newly created employee-linked accounts start at 0.
        with engine.begin() as connection:
            connection.execute(text(
                "UPDATE users SET profile_completed = 1 "
                "WHERE profile_completed IS NULL OR profile_completed = 0"
            ))
    elif "profile_completed" in _COLUMN_MIGRATIONS["users"]:
        with engine.begin() as connection:
            connection.execute(text(
                "UPDATE users SET profile_completed = 1 WHERE profile_completed IS NULL"
            ))

    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE employees SET employment_type = 'Permanent' "
            "WHERE employment_type IS NULL OR trim(employment_type) = ''"
        ))
        connection.execute(text(
            "UPDATE employees SET staff_category = 'Employee' "
            "WHERE staff_category IS NULL OR trim(staff_category) = ''"
        ))
        if added_staff_category:
            connection.execute(text(
                "UPDATE employees SET staff_category = 'Consultant' WHERE "
                "designation_id IN (SELECT id FROM designations WHERE lower(name) LIKE '%consultant%') "
                "OR department_id IN (SELECT id FROM departments WHERE lower(name) LIKE '%consultant%')"
            ))

    _migrate_identity_reservations()
    _grant_document_permissions()
    _create_circular_tables()
    _grant_circular_permissions()
    _grant_module_permissions()
    _seed_letter_templates()
    _backfill_letter_documents()
    _create_leave_tables()
    _seed_leave_defaults()
    _retire_sick_leave()
    _grant_leave_permissions()
    _normalize_leave_policy_defaults()
    _create_app_usage_tables()
    _create_email_report_tables()
    _normalize_shift_group_designations()
    _sync_rbac_role_rules()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
