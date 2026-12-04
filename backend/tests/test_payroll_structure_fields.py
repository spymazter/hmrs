"""Salary structure component names, import aliases and payslip totals."""

from datetime import date

import pytest

from app.config import settings
from app.models import AttendanceRecord, Employee, PayrollPeriod, Payslip, SalaryStructure
from app.routers import payroll as payroll_router
from app.services.payroll import process_payroll
from conftest import sample_db


def test_salary_structure_import_aliases_match_headers():
    row = payroll_router._normalize_row({
        "Basic": 30000,
        "DA": 3000,
        "HRA": 12000,
        "Conveyance": 1600,
        "Medical Allowance": 1250,
        "Special Allowance": 5000,
        "PF No.": "PF-001",
        "ESI No.": "ESI-001",
        "UAN": "100000000001",
    })
    assert row == {
        "basic": 30000,
        "da": 3000,
        "hra": 12000,
        "conveyance": 1600,
        "medical_allowance": 1250,
        "special_allowance": 5000,
        "pf_number": "PF-001",
        "esi_number": "ESI-001",
        "uan": "100000000001",
    }
    for header in (
        "Basic", "DA", "HRA", "Conveyance", "Medical Allowance",
        "Special Allowance", "PF No.", "ESI No.", "UAN",
    ):
        assert header in payroll_router.SALARY_HEADERS


def test_structure_export_includes_employee_statutory_numbers():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        employee.pf_number = "PF-001"
        employee.esi_number = "ESI-001"
        employee.uan = "100000000001"
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1), basic=1000,
        ))
        db.commit()

        rows = payroll_router._structure_rows(db, include_demo=True)
        row = next(r for r in rows if r["Employee Code"] == employee.employee_code)
        assert row["PF No."] == "PF-001"
        assert row["ESI No."] == "ESI-001"
        assert row["UAN"] == "100000000001"
    finally:
        db.close()


def test_import_updates_statutory_numbers_without_clearing_blanks():
    employee = Employee(
        employee_code="STAT-1", first_name="Statutory",
        pf_number="OLD-PF", esi_number="OLD-ESI", uan="OLD-UAN",
    )

    payroll_router._apply_statutory_fields(employee, {
        "pf_number": " NEW-PF ",
        "esi_number": "",
        "uan": None,
    })

    assert employee.pf_number == "NEW-PF"
    assert employee.esi_number == "OLD-ESI"
    assert employee.uan == "OLD-UAN"


def test_new_earnings_flow_into_payslip_totals(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PDF_DIR", str(tmp_path))
    _, Session = sample_db()
    db = Session()
    try:
        period = PayrollPeriod(
            name="October 2026", month=10, year=2026,
            start_date=date(2026, 10, 1), end_date=date(2026, 10, 31),
        )
        db.add(period)
        db.flush()
        for employee in db.query(Employee).all():
            db.add(SalaryStructure(
                employee_id=employee.id, effective_from=date(2026, 1, 1),
                basic=30000, da=3000, hra=12000, conveyance=1600,
                medical_allowance=1250, special_allowance=5000,
                provident_fund=3600, professional_tax=200,
            ))
        db.commit()

        process_payroll(db, period, scope="all", replace_existing=True)
        slip = db.query(Payslip).filter(Payslip.period_id == period.id).first()
        factor = slip.paid_days / slip.working_days

        assert slip.da == pytest.approx(3000 * factor, abs=0.01)
        assert slip.medical_allowance == pytest.approx(1250 * factor, abs=0.01)
        assert slip.conveyance == pytest.approx(1600 * factor, abs=0.01)
        assert slip.special_allowance == pytest.approx(5000 * factor, abs=0.01)
        assert slip.gross_salary == pytest.approx(
            slip.basic + slip.da + slip.hra + slip.conveyance
            + slip.medical_allowance + slip.special_allowance + slip.allowances,
            abs=0.01,
        )
        assert slip.pdf_filename
        assert (tmp_path / slip.pdf_filename).exists()
    finally:
        db.close()


def test_payroll_can_process_only_employees_with_structures(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PDF_DIR", str(tmp_path))
    _, Session = sample_db()
    db = Session()
    try:
        period = PayrollPeriod(
            name="October 2026", month=10, year=2026,
            start_date=date(2026, 10, 1), end_date=date(2026, 10, 31),
        )
        db.add(period)
        db.flush()
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            basic=30000, da=3000, hra=12000, conveyance=1600,
            medical_allowance=1250, special_allowance=5000,
            provident_fund=3600, professional_tax=200,
        ))
        db.add(AttendanceRecord(
            employee_id=employee.id, record_date=date(2026, 10, 5), status="present",
        ))
        db.commit()

        with pytest.raises(ValueError, match="Salary structures are missing"):
            process_payroll(db, period, scope="all", replace_existing=True)

        active = db.query(Employee).filter(Employee.status == "active").count()
        result = process_payroll(
            db, period, scope="all", replace_existing=True, skip_missing=True,
        )

        assert result["processed"] == 1
        assert result["skipped_missing"] == active - 1
        slips = db.query(Payslip).filter(Payslip.period_id == period.id).all()
        assert [slip.employee_id for slip in slips] == [employee.id]
        assert slips[0].gross_salary > 0
    finally:
        db.close()


def test_amount_in_words_uses_indian_numbering():
    from app.services.pdf import _amount_in_words

    assert _amount_in_words(77236) == (
        "Rupees Seventy Seven Thousand Two Hundred Thirty Six Only"
    )
    assert _amount_in_words(15287.20) == (
        "Rupees Fifteen Thousand Two Hundred Eighty Seven and Twenty Paise Only"
    )


def test_conv_header_maps_to_conveyance():
    row = payroll_router._normalize_row({"Employee Code": "DEV-1", "CONV": 1600})
    assert row == {"employee_code": "DEV-1", "conveyance": 1600}


def test_structure_export_uses_latest_structure_per_employee():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2025, 1, 1),
            basic=1000, conveyance=100,
        ))
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            basic=2000, conveyance=200,
        ))
        db.commit()

        rows = payroll_router._structure_rows(db, include_demo=True)
        mine = [r for r in rows if r["Employee Code"] == employee.employee_code]
        assert len(mine) == 1
        assert mine[0]["Conveyance"] == 200

        all_rows = payroll_router._structure_rows(
            db, include_demo=True, latest_only=False,
        )
        assert len([r for r in all_rows if r["Employee Code"] == employee.employee_code]) == 2
    finally:
        db.close()
