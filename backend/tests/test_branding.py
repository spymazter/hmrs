from app.branding import copyright_notice, organization_name
from app.config import settings


def test_vittala_branding_constants():
    assert settings.APP_NAME == "Vittala HRMS"
    assert settings.ORGANIZATION_NAME == "Vittala International Institute of Ophthalmology"
    assert organization_name() == "Vittala International Institute of Ophthalmology"
    assert copyright_notice(2026) == (
        "© 2026 Vittala International Institute of Ophthalmology. All rights reserved."
    )
