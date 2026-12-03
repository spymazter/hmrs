"""Appraisal cycle window, workflow and access tests."""

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base
from app.models import Employee, Role, User
from app.permissions import ALL_CODES
from app.routers import appraisals as router
from app.schemas import (
    AppraisalCycleCreate, AppraisalCycleUpdate, AppraisalFinalize,
    AppraisalManagerSubmit, AppraisalSelfSubmit,
)
from app.services import appraisals as service


@pytest.fixture
def db(tmp_path, monkeypatch):
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    monkeypatch.setattr(settings, "PDF_DIR", str(pdf_dir))
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    session = Session()
    try:
        yield session, pdf_dir
    finally:
        session.close()


def _role(db, name, permissions):
    role = Role(name=name, permissions=list(permissions))
    db.add(role)
    db.flush()
    return role


def _user(db, username, role, employee=None):
    user = User(
        username=username, password_hash="x", full_name=username,
        employee_id=employee.id if employee else None,
    )
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def _employee(db, code, uid, first_name, manager=None):
    employee = Employee(
        employee_code=code,
        first_name=first_name,
        last_name="Test",
        device_user_id=uid,
        status="active",
        manager_id=manager.id if manager else None,
    )
    db.add(employee)
    db.flush()
    return employee


def _setup_people(db):
    hr_role = _role(db, "HR Manager", ALL_CODES)
    manager_role = _role(db, "Manager", ["appraisal.self", "appraisal.manage", "self.portal"])
    employee_role = _role(db, "Employee", ["appraisal.self", "self.portal"])

    hr = _user(db, "hr", hr_role)
    manager_employee = _employee(db, "MGR001", "9001", "Manager")
    report = _employee(db, "EMP001", "9002", "Report", manager_employee)
    other = _employee(db, "EMP002", "9003", "Other")

    manager_user = _user(db, "manager", manager_role, manager_employee)
    report_user = _user(db, "report", employee_role, report)
    other_user = _user(db, "other", employee_role, other)
    db.flush()
    return {
        "hr": hr,
        "manager_user": manager_user,
        "report_user": report_user,
        "other_user": other_user,
        "manager_employee": manager_employee,
        "report": report,
        "other": other,
    }


def _cycle(db, people, start=None, end=None, name="Annual appraisal"):
    start = start or (date.today() - timedelta(days=1))
    end = end or (date.today() + timedelta(days=5))
    return router.create_cycle(
        AppraisalCycleCreate(name=name, from_date=start, to_date=end),
        db, people["hr"],
    )


def _appraisal_for(db, people, employee, cycle_id):
    rows = router.list_appraisals(cycle_id, None, db, people["hr"])
    return next(row for row in rows if row["employee_id"] == employee.id)


def test_annual_cycle_window_and_full_workflow(db):
    session, pdf_dir = db
    people = _setup_people(session)

    cycle = _cycle(session, people)
    assert cycle["status"] == "draft"
    assert cycle["year"] == date.today().year

    with pytest.raises(HTTPException) as duplicate:
        _cycle(session, people, name="Second cycle")
    assert duplicate.value.status_code == 400
    assert str(date.today().year) in duplicate.value.detail

    activated = router.activate_cycle(cycle["id"], session, people["hr"])
    assert activated["participants_created"] == 3

    # Employees only see their own appraisal; managers see themselves and reports.
    own = router.list_appraisals(cycle["id"], None, session, people["report_user"])
    assert [row["employee_id"] for row in own] == [people["report"].id]
    team = router.list_appraisals(cycle["id"], None, session, people["manager_user"])
    assert {row["employee_id"] for row in team} == {
        people["manager_employee"].id, people["report"].id,
    }

    report_row = _appraisal_for(session, people, people["report"], cycle["id"])
    submitted = router.submit_self_review(
        report_row["id"],
        AppraisalSelfSubmit(self_rating=4, self_summary="Delivered the roadmap."),
        session, people["report_user"],
    )
    assert submitted["status"] == "pending_manager"

    reviewed = router.submit_manager_review(
        report_row["id"],
        AppraisalManagerSubmit(manager_rating=4.5, manager_summary="Strong year."),
        session, people["manager_user"],
    )
    assert reviewed["status"] == "pending_hr"

    finalized = router.finalize_appraisal(
        report_row["id"],
        AppraisalFinalize(
            hr_rating=4.5,
            hr_summary="Approved.",
            recommended_increment_pct=8,
            revised_designation="Senior Engineer",
            effective_date=date.today() + timedelta(days=30),
        ),
        session, people["hr"],
    )
    assert finalized["status"] == "finalized"
    assert finalized["pdf_filename"]

    pdf_path = pdf_dir / finalized["pdf_filename"]
    assert pdf_path.exists()
    assert pdf_path.read_bytes()[:4] == b"%PDF"

    download = router.download_appraisal_pdf(report_row["id"], session, people["report_user"])
    assert download.status_code == 200

    with pytest.raises(HTTPException) as hidden:
        router.download_appraisal_pdf(report_row["id"], session, people["other_user"])
    assert hidden.value.status_code == 404


def test_self_review_opens_only_inside_hr_window(db):
    session, _ = db
    people = _setup_people(session)

    future_start = date.today() + timedelta(days=10)
    future_end = future_start + timedelta(days=10)
    cycle = _cycle(session, people, start=future_start, end=future_end)
    router.activate_cycle(cycle["id"], session, people["hr"])
    report_row = _appraisal_for(session, people, people["report"], cycle["id"])

    with pytest.raises(HTTPException) as early:
        router.submit_self_review(
            report_row["id"],
            AppraisalSelfSubmit(self_rating=3, self_summary="Early"),
            session, people["report_user"],
        )
    assert early.value.status_code == 400
    assert "opens" in early.value.detail.lower()

    # HR can extend the window while the cycle is active.
    router.update_cycle(
        cycle["id"],
        AppraisalCycleUpdate(
            from_date=date.today() - timedelta(days=1),
            to_date=date.today() + timedelta(days=3),
        ),
        session, people["hr"],
    )
    submitted = router.submit_self_review(
        report_row["id"],
        AppraisalSelfSubmit(self_rating=3, self_summary="On time"),
        session, people["report_user"],
    )
    assert submitted["status"] == "pending_manager"

    # Once HR narrows the window into the past, further actions are blocked.
    router.update_cycle(
        cycle["id"],
        AppraisalCycleUpdate(
            from_date=date.today() - timedelta(days=10),
            to_date=date.today() - timedelta(days=1),
        ),
        session, people["hr"],
    )
    with pytest.raises(HTTPException) as closed:
        router.submit_manager_review(
            report_row["id"],
            AppraisalManagerSubmit(manager_rating=4, manager_summary="Late"),
            session, people["manager_user"],
        )
    assert closed.value.status_code == 400
    assert "closed" in closed.value.detail.lower()


def test_past_window_cannot_be_activated(db):
    session, _ = db
    people = _setup_people(session)
    cycle = _cycle(
        session, people,
        start=date.today() - timedelta(days=20),
        end=date.today() - timedelta(days=10),
    )

    with pytest.raises(HTTPException) as expired:
        router.activate_cycle(cycle["id"], session, people["hr"])
    assert expired.value.status_code == 400
    assert "ended" in expired.value.detail.lower()


def test_manager_can_only_review_direct_reports(db):
    session, _ = db
    people = _setup_people(session)
    cycle = _cycle(session, people)
    router.activate_cycle(cycle["id"], session, people["hr"])

    report_row = _appraisal_for(session, people, people["report"], cycle["id"])
    other_row = _appraisal_for(session, people, people["other"], cycle["id"])
    router.submit_self_review(
        report_row["id"], AppraisalSelfSubmit(self_rating=4, self_summary="Mine"),
        session, people["report_user"],
    )
    router.submit_self_review(
        other_row["id"], AppraisalSelfSubmit(self_rating=4, self_summary="Other"),
        session, people["other_user"],
    )

    with pytest.raises(HTTPException) as denied:
        router.submit_manager_review(
            other_row["id"],
            AppraisalManagerSubmit(manager_rating=3, manager_summary="Not my report"),
            session, people["manager_user"],
        )
    # Unrelated appraisals are hidden entirely from a manager.
    assert denied.value.status_code == 404

    # HR can complete a manager review as a fallback when no manager is set.
    fallback = router.submit_manager_review(
        other_row["id"],
        AppraisalManagerSubmit(manager_rating=3, manager_summary="HR reviewed"),
        session, people["hr"],
    )
    assert fallback["status"] == "pending_hr"

    # Employees cannot perform manager review just because they can self-rate.
    with pytest.raises(HTTPException) as self_denied:
        router.submit_manager_review(
            report_row["id"],
            AppraisalManagerSubmit(manager_rating=5, manager_summary="Self approval"),
            session, people["report_user"],
        )
    assert self_denied.value.status_code == 403


def test_cycle_visibility_and_participant_sync(db):
    session, _ = db
    people = _setup_people(session)
    cycle = _cycle(session, people)

    # Draft cycles are HR/admin-only.
    assert router.list_cycles(session, people["report_user"]) == []
    assert router.list_cycles(session, people["hr"])[0]["id"] == cycle["id"]

    activated = router.activate_cycle(cycle["id"], session, people["hr"])
    assert activated["participants_created"] == 3

    extra = _employee(session, "EMP003", "9004", "Later")
    session.commit()
    synced = router.sync_cycle_participants(cycle["id"], session, people["hr"])
    assert synced["participants_created"] == 1
    rows = router.list_appraisals(cycle["id"], None, session, people["hr"])
    assert extra.id in {row["employee_id"] for row in rows}

    # Window helper reflects the HR dates.
    stored = session.get(service.AppraisalCycle, cycle["id"])
    assert service.window_open(stored, date.today()) is True
    assert service.window_open(stored, date.today() + timedelta(days=30)) is False
