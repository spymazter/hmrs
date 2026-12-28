"""Salary advance / loan capture and payroll recovery."""

from datetime import date, timedelta

import pytest
from fastapi import HTTPException

from app.config import settings
from app.models import (
    AdvanceRepayment, AttendanceRecord, Employee, PayrollPeriod, Payslip,
    SalaryAdvance, SalaryStructure,
)
from app.routers import payroll as payroll_router
from app.schemas import SalaryAdvanceCreate, SalaryAdvanceUpdate
from app.services.payroll import process_payroll
from conftest import sample_db


def _full_attendance(db, employee_id, start, end):
    current = start
    while current <= end:
        if current.weekday() < 5:
            db.add(AttendanceRecord(
                employee_id=employee_id, record_date=current, status="present",
            ))
        current += timedelta(days=1)


def _period(db, month, year):
    start = date(year, month, 1)
    following = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    end = following - timedelta(days=1)
    period = PayrollPeriod(
        name=start.strftime("%B %Y"), month=month, year=year,
        start_date=start, end_date=end,
    )
    db.add(period)
    db.flush()
    return period


def test_advance_recovers_across_periods_and_reprocess_is_idempotent(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PDF_DIR", str(tmp_path))
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            basic=30000, da=3000, hra=12000, conveyance=1600,
            medical_allowance=1250, special_allowance=5000,
            provident_fund=3600, professional_tax=200,
        ))
        periods = [
            _period(db, 11, 2026),
            _period(db, 12, 2026),
            _period(db, 1, 2027),
            _period(db, 2, 2027),
        ]
        for period in periods:
            _full_attendance(db, employee.id, period.start_date, period.end_date)
        advance = SalaryAdvance(
            employee_id=employee.id, title="Festival advance",
            principal_amount=10000, monthly_installment=3000,
            start_date=date(2026, 11, 1),
        )
        db.add(advance)
        db.commit()
        advance_id = advance.id

        for period, expected in zip(periods, [3000, 3000, 3000, 1000]):
            process_payroll(
                db, period, scope="all", replace_existing=True, skip_missing=True,
            )
            slip = db.query(Payslip).filter_by(
                period_id=period.id, employee_id=employee.id,
            ).one()
            assert slip.advance_deduction == pytest.approx(expected)
            assert slip.total_deductions == pytest.approx(
                slip.provident_fund + slip.esi + slip.professional_tax
                + slip.income_tax + slip.other_deductions + slip.advance_deduction
            )
            assert slip.net_salary == pytest.approx(
                slip.gross_salary - slip.total_deductions, abs=0.01,
            )

            # Processing the same period again must not recover the installment twice.
            process_payroll(
                db, period, scope="all", replace_existing=True, skip_missing=True,
            )
            slip = db.query(Payslip).filter_by(
                period_id=period.id, employee_id=employee.id,
            ).one()
            assert slip.advance_deduction == pytest.approx(expected)
            assert db.query(AdvanceRepayment).filter_by(
                advance_id=advance_id, period_id=period.id,
            ).count() == 1
            advance = db.get(SalaryAdvance, advance_id)
            db.refresh(advance)
            assert advance.repaid_amount == pytest.approx(sum(
                [3000, 3000, 3000, 1000][:periods.index(period) + 1]
            ))

        advance = db.get(SalaryAdvance, advance_id)
        db.refresh(advance)
        assert advance.outstanding_amount == 0

        later = _period(db, 3, 2027)
        _full_attendance(db, employee.id, later.start_date, later.end_date)
        db.commit()
        process_payroll(db, later, scope="all", replace_existing=True, skip_missing=True)
        slip = db.query(Payslip).filter_by(
            period_id=later.id, employee_id=employee.id,
        ).one()
        assert slip.advance_deduction == 0
    finally:
        db.close()


def test_opening_recovered_reduces_remaining_and_payroll_recovery(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PDF_DIR", str(tmp_path))
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            basic=30000, hra=10000, provident_fund=1800,
        ))
        period = _period(db, 11, 2026)
        _full_attendance(db, employee.id, period.start_date, period.end_date)
        advance = SalaryAdvance(
            employee_id=employee.id, title="Existing loan",
            principal_amount=10000, monthly_installment=5000,
            opening_recovered=4000, start_date=date(2026, 11, 1),
        )
        db.add(advance)
        db.commit()
        advance_id = advance.id

        db.refresh(advance)
        assert advance.opening_recovered == 4000
        assert advance.payroll_recovered == 0
        assert advance.repaid_amount == 4000
        assert advance.outstanding_amount == 6000

        process_payroll(db, period, scope="all", replace_existing=True, skip_missing=True)
        process_payroll(db, period, scope="all", replace_existing=True, skip_missing=True)
        advance = db.get(SalaryAdvance, advance_id)
        db.refresh(advance)
        assert advance.payroll_recovered == 5000
        assert advance.repaid_amount == 9000
        assert advance.outstanding_amount == 1000
        assert db.query(AdvanceRepayment).filter_by(advance_id=advance_id).count() == 1
    finally:
        db.close()


def test_advance_deduction_is_capped_at_available_net_pay_for_professional_fees(
    monkeypatch, tmp_path,
):
    monkeypatch.setattr(settings, "PDF_DIR", str(tmp_path))
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()
        db.add(SalaryStructure(
            employee_id=employee.id, effective_from=date(2026, 1, 1),
            is_professional_fee=True, professional_charges=100000,
            tds_percentage=10,
        ))
        period = _period(db, 11, 2026)
        _full_attendance(db, employee.id, period.start_date, period.end_date)
        advance = SalaryAdvance(
            employee_id=employee.id, title="Loan",
            principal_amount=200000, monthly_installment=150000,
            start_date=date(2026, 11, 1),
        )
        db.add(advance)
        db.commit()
        advance_id = advance.id

        process_payroll(db, period, scope="all", replace_existing=True, skip_missing=True)
        slip = db.query(Payslip).filter_by(
            period_id=period.id, employee_id=employee.id,
        ).one()
        assert slip.professional_charges == pytest.approx(100000)
        assert slip.gross_salary == pytest.approx(110000)
        assert slip.income_tax == pytest.approx(10000)
        assert slip.advance_deduction == pytest.approx(100000)
        assert slip.total_deductions == pytest.approx(110000)
        assert slip.net_salary == 0

        advance = db.get(SalaryAdvance, advance_id)
        db.refresh(advance)
        assert advance.repaid_amount == pytest.approx(100000)
        assert advance.outstanding_amount == pytest.approx(100000)
    finally:
        db.close()


def test_advance_endpoints_create_list_update_and_protect_history():
    _, Session = sample_db()
    db = Session()
    try:
        employee = db.query(Employee).order_by(Employee.id).first()

        with pytest.raises(HTTPException) as exc:
            payroll_router.create_advance(
                SalaryAdvanceCreate(employee_id=999999, principal_amount=5000), db, None,
            )
        assert exc.value.status_code == 404

        with pytest.raises(HTTPException) as exc:
            payroll_router.create_advance(
                SalaryAdvanceCreate(employee_id=employee.id, principal_amount=0), db, None,
            )
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            payroll_router.create_advance(
                SalaryAdvanceCreate(
                    employee_id=employee.id, principal_amount=5000,
                    opening_recovered=6000,
                ),
                db, None,
            )
        assert exc.value.status_code == 400

        opening_only = payroll_router.create_advance(
            SalaryAdvanceCreate(
                employee_id=employee.id, principal_amount=5000,
                opening_recovered=1500,
            ),
            db, None,
        )
        assert opening_only.monthly_installment == 3500
        assert opening_only.repaid_amount == 1500
        assert opening_only.payroll_recovered == 0
        assert opening_only.outstanding_amount == 3500

        created = payroll_router.create_advance(
            SalaryAdvanceCreate(
                employee_id=employee.id, principal_amount=5000,
                start_date=date(2026, 11, 1), notes="  Travel  ",
            ),
            db, None,
        )
        assert created.title == "Salary Advance"
        assert created.monthly_installment == 5000
        assert created.notes == "Travel"
        assert created.outstanding_amount == 5000

        period = _period(db, 11, 2026)
        db.add(AdvanceRepayment(advance_id=created.id, period_id=period.id, amount=2000))
        db.commit()

        with pytest.raises(HTTPException) as exc:
            payroll_router.update_advance(
                created.id, SalaryAdvanceUpdate(principal_amount=1500), db, None,
            )
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            payroll_router.update_advance(
                created.id, SalaryAdvanceUpdate(opening_recovered=3500), db, None,
            )
        assert exc.value.status_code == 400

        updated = payroll_router.update_advance(
            created.id,
            SalaryAdvanceUpdate(
                title="Festival advance", monthly_installment=1000,
                opening_recovered=1000,
            ),
            db, None,
        )
        assert updated.payroll_recovered == 2000
        assert updated.repaid_amount == 3000
        listed = payroll_router.list_advances(employee_id=employee.id, db=db, _=None)
        row = next(item for item in listed if item.id == created.id)
        assert row.repaid_amount == 3000
        assert row.outstanding_amount == 2000
        assert row.title == "Festival advance"

        assert payroll_router.delete_advance(created.id, db, None) is None
        assert db.get(SalaryAdvance, created.id) is None
        assert db.query(AdvanceRepayment).filter_by(advance_id=created.id).count() == 0

        second = payroll_router.create_advance(
            SalaryAdvanceCreate(employee_id=employee.id, principal_amount=1000), db, None,
        )
        assert payroll_router.delete_advance(second.id, db, None) is None
        assert db.get(SalaryAdvance, second.id) is None
    finally:
        db.close()
