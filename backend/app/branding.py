"""Organisation branding shared by generated documents and API metadata."""

from datetime import datetime

from app.config import settings


def organization_name() -> str:
    return settings.ORGANIZATION_NAME


def copyright_notice(year: int | None = None) -> str:
    return (
        f"© {year or datetime.now().year} {organization_name()}. "
        "All rights reserved."
    )
