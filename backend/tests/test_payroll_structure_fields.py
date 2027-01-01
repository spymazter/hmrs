"""Salary structure component names, import aliases and payslip totals."""

import asyncio
import io
from datetime import date, timedelta

import pytest
from fastapi import HTTPException, UploadFile

from app.config import settings
from app.models import AttendanceRecord, Employee, PayrollPeriod, Payslip, SalaryStructure
from app.routers import payroll as payroll_router
from app.services.payroll import process_payroll, working_days_in_period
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
        "Special Allowance", "PF No.", "ESI No.", "UAN", "TDS",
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


def test_tds_header_exports_and_imports_income_tax():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            income_tax=1250,
        ))
        db.commit()

        row = next(
            r for r in payroll_router._structure_rows(db, include_demo=True)
            if r["Employee Code"] == employee.employee_code
        )
        assert row["TDS"] == 1250
        assert "Income Tax" not in row

        normalized = payroll_router._normalize_row({"TDS": 2500})
        assert normalized == {"income_tax": 2500}
        assert payroll_router._normalize_row({"Income Tax": 750}) == {"income_tax": 750}
    finally:
        db.close()


def test_professional_fee_exports_net_salary_and_tds():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            is_professional_fee=True, professional_charges=100000,
            tds_percentage=10,
        ))
        db.commit()

        row = next(
            r for r in payroll_router._structure_rows(db, include_demo=True)
            if r["Employee Code"] == employee.employee_code
        )
        assert row["Professional Fees"] == 100000
        assert row["Professional Fees TDS %"] == 10
        assert row["TDS"] == 10000
        assert payroll_router._structure_tds(
            db.query(SalaryStructure).filter_by(employee_id=employee.id).one()
        ) == 10000
    finally:
        db.close()


def test_professional_fee_import_defaults_tds_to_ten_percent():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        content = (
            "Employee Code,Effective From,Professional Fees\n"
            f"{employee.employee_code},2026-09-01,100000\n"
        )
        result = asyncio.run(payroll_router.import_structures(
            _upload_csv(content), False, db, None,
        ))

        assert result["errors"] == []
        structure = db.query(SalaryStructure).filter(
            SalaryStructure.employee_id == employee.id,
            SalaryStructure.effective_from == date(2026, 9, 1),
        ).one()
        assert structure.is_professional_fee is True
        assert structure.professional_charges == 100000
        assert structure.tds_percentage == 10
    finally:
        db.close()


def test_professional_fee_payroll_uses_net_plus_tds(monkeypatch, tmp_path):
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
        employee = db.query(Employee).filter(Employee.status == "active").first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            is_professional_fee=True, professional_charges=100000,
            tds_percentage=10,
        ))
        working = working_days_in_period(db, period)
        current = period.start_date
        while current <= period.end_date:
            if current.weekday() < 5:
                db.add(AttendanceRecord(
                    employee_id=employee.id, record_date=current, status="present",
                ))
            current += timedelta(days=1)
        db.commit()

        process_payroll(
            db, period, scope="all", replace_existing=True, skip_missing=True,
        )
        slip = db.query(Payslip).filter(
            Payslip.period_id == period.id,
            Payslip.employee_id == employee.id,
        ).one()

        assert slip.paid_days == working
        assert slip.professional_charges == 100000
        assert slip.basic == 0
        assert slip.provident_fund == 0
        assert slip.income_tax == 10000
        assert slip.gross_salary == 110000
        assert slip.total_deductions == 10000
        assert slip.net_salary == 100000
        assert slip.pdf_filename
        assert (tmp_path / slip.pdf_filename).exists()
    finally:
        db.close()


def test_professional_fee_supports_professional_tax_and_zero_tds(monkeypatch, tmp_path):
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
        employee = db.query(Employee).filter(Employee.status == "active").first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            is_professional_fee=True, professional_charges=59800,
            tds_percentage=0, income_tax=0, professional_tax=200,
        ))
        current = period.start_date
        while current <= period.end_date:
            if current.weekday() < 5:
                db.add(AttendanceRecord(
                    employee_id=employee.id, record_date=current, status="present",
                ))
            current += timedelta(days=1)
        db.commit()

        process_payroll(
            db, period, scope="all", replace_existing=True, skip_missing=True,
        )
        slip = db.query(Payslip).filter(
            Payslip.period_id == period.id,
            Payslip.employee_id == employee.id,
        ).one()
        assert slip.professional_charges == 59800
        assert slip.professional_tax == 200
        assert slip.income_tax == 0
        assert slip.gross_salary == 60000
        assert slip.total_deductions == 200
        assert slip.net_salary == 59800
    finally:
        db.close()


def test_professional_fee_manual_tds_overrides_percentage(monkeypatch, tmp_path):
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
        employee = db.query(Employee).filter(Employee.status == "active").first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            is_professional_fee=True, professional_charges=100000,
            tds_percentage=10, income_tax=5000,
        ))
        current = period.start_date
        while current <= period.end_date:
            if current.weekday() < 5:
                db.add(AttendanceRecord(
                    employee_id=employee.id, record_date=current, status="present",
                ))
            current += timedelta(days=1)
        db.commit()

        process_payroll(
            db, period, scope="all", replace_existing=True, skip_missing=True,
        )
        slip = db.query(Payslip).filter(
            Payslip.period_id == period.id,
            Payslip.employee_id == employee.id,
        ).one()

        assert slip.income_tax == 5000
        assert slip.gross_salary == 105000
        assert slip.total_deductions == 5000
        assert slip.net_salary == 100000
    finally:
        db.close()


def test_recompute_adds_newly_added_employee_and_keeps_existing_slips(monkeypatch, tmp_path):
    from app.schemas import ProcessPayrollRequest, RecomputePayrollRequest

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
        first, second = db.query(Employee).order_by(Employee.id).limit(2).all()
        first.employee_code = "DEV-001"
        second.employee_code = "DEV-002"
        db.add(SalaryStructure(
            employee_id=first.id, effective_from=date(2026, 1, 1),
            basic=30000, professional_tax=200,
        ))
        db.commit()

        initial = payroll_router.process(
            ProcessPayrollRequest(
                period_id=period.id, scope="device",
                replace_existing=True, skip_missing=True,
            ),
            db, None,
        )
        assert initial["processed"] == 1
        assert initial["created"] == 1

        first_slip = db.query(Payslip).filter_by(period_id=period.id, employee_id=first.id).one()
        first_slip.status = "paid"
        db.add(SalaryStructure(
            employee_id=second.id, effective_from=date(2026, 1, 1),
            basic=20000, professional_tax=200,
        ))
        db.add(AttendanceRecord(
            employee_id=second.id, record_date=date(2026, 10, 5), status="present",
        ))
        db.commit()

        result = payroll_router.recompute(
            RecomputePayrollRequest(period_id=period.id), db, None,
        )
        assert result["processed"] == 2
        assert result["created"] == 1
        assert result["removed_existing"] == 0

        db.refresh(first_slip)
        assert first_slip.status == "paid"
        added = db.query(Payslip).filter_by(period_id=period.id, employee_id=second.id).one()
        assert added.gross_salary > 0
        assert added.pdf_filename
        assert (tmp_path / added.pdf_filename).exists()
    finally:
        db.close()


def test_recompute_rejects_paid_period():
    from app.schemas import RecomputePayrollRequest

    _, Session = sample_db()
    db = Session()
    try:
        period = PayrollPeriod(
            name="October 2026", month=10, year=2026,
            start_date=date(2026, 10, 1), end_date=date(2026, 10, 31),
            status="paid",
        )
        db.add(period)
        db.commit()
        with pytest.raises(HTTPException) as exc:
            payroll_router.recompute(
                RecomputePayrollRequest(period_id=period.id), db, None,
            )
        assert exc.value.status_code == 400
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
    assert _amount_in_words(-0.01) == "Minus Rupees Zero and One Paise Only"


def test_tds_amount_in_percentage_column_is_treated_as_amount():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        structure = SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            is_professional_fee=True, professional_charges=290000,
            tds_percentage=29000,
        )
        db.add(structure)
        db.commit()

        assert payroll_router._structure_tds(structure) == 29000
        row = next(
            r for r in payroll_router._structure_rows(db, include_demo=True)
            if r["Employee Code"] == employee.employee_code
        )
        assert row["TDS"] == 29000
        assert row["Professional Fees TDS %"] == 10
    finally:
        db.close()


def test_net_days_paid_matches_calendar_month_for_full_attendance():
    full = Payslip(total_days=30, working_days=20, paid_days=20)
    assert full.net_days_paid == 30

    partial = Payslip(total_days=31, working_days=20, paid_days=4)
    assert partial.net_days_paid == 6.2

    blank = Payslip(total_days=0, working_days=0, paid_days=0)
    assert blank.net_days_paid == 0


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


def _upload_csv(content: str) -> UploadFile:
    return UploadFile(filename="structures.csv", file=io.BytesIO(content.encode()))


def test_import_collapses_duplicate_employee_and_effective_date_rows():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        content = (
            "Employee Code,Effective From,Basic,Conveyance\n"
            f"{employee.employee_code},2026-09-01,1000,100\n"
            f"{employee.employee_code},2026-09-01,2000,200\n"
        )
        result = asyncio.run(payroll_router.import_structures(
            _upload_csv(content), False, db, None,
        ))

        assert result["created"] == 1
        assert result["updated"] == 1
        assert result["errors"] == []
        rows = db.query(SalaryStructure).filter(
            SalaryStructure.employee_id == employee.id,
            SalaryStructure.effective_from == date(2026, 9, 1),
        ).all()
        assert len(rows) == 1
        assert rows[0].basic == 2000
        assert rows[0].conveyance == 200
    finally:
        db.close()


def test_import_collapses_multiple_blank_effective_dates():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        content = (
            "Employee Code,Effective From,Basic\n"
            f"{employee.employee_code},,1000\n"
            f"{employee.employee_code},,1500\n"
            f"{employee.employee_code},,2500\n"
        )
        result = asyncio.run(payroll_router.import_structures(
            _upload_csv(content), False, db, None,
        ))

        assert result["created"] == 1
        assert result["updated"] == 2
        assert result["errors"] == []
        rows = db.query(SalaryStructure).filter(
            SalaryStructure.employee_id == employee.id,
            SalaryStructure.effective_from.is_(None),
        ).all()
        assert len(rows) == 1
        assert rows[0].basic == 2500
    finally:
        db.close()


def test_import_cleans_up_existing_duplicate_blank_structures():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(employee_id=employee.id, effective_from=None, basic=1000))
        db.add(SalaryStructure(employee_id=employee.id, effective_from=None, basic=2000))
        db.commit()

        content = (
            "Employee Code,Effective From,Basic\n"
            f"{employee.employee_code},,3000\n"
        )
        result = asyncio.run(payroll_router.import_structures(
            _upload_csv(content), False, db, None,
        ))

        assert result["created"] == 0
        assert result["updated"] == 1
        rows = db.query(SalaryStructure).filter(
            SalaryStructure.employee_id == employee.id,
            SalaryStructure.effective_from.is_(None),
        ).all()
        assert len(rows) == 1
        assert rows[0].basic == 3000
    finally:
        db.close()
