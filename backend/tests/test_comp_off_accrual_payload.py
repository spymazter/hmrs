from app.routers.advanced_reports import CompOffAccrueIn


def test_comp_off_accrual_accepts_canonical_dates():
    payload = CompOffAccrueIn(start_date="2026-11-01", end_date="2026-11-30")
    assert (payload.start_date, payload.end_date) == ("2026-11-01", "2026-11-30")


def test_comp_off_accrual_accepts_legacy_date_names():
    payload = CompOffAccrueIn(from_date="2026-11-01", to_date="2026-11-30")
    assert (payload.start_date, payload.end_date) == ("2026-11-01", "2026-11-30")
