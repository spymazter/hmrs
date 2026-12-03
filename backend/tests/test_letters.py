"""Letter workflow: templates, master defaults, approval gate, PDF and access."""

from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base
from app.models import (
    Department, Designation, Employee, EmployeeDocument, Letter, LetterTemplate,
    Location, Role, User,
)
from app.permissions import ALL_CODES
from app.routers import employee_documents as documents_router
from app.routers import letters as router
from app.schemas import (
    LetterCreate, LetterSettings, LetterTemplateCreate, LetterTemplateUpdate,
)
from app.services import employee_documents as documents
from app.services.letters import get_settings, set_settings


@pytest.fixture
def db(tmp_path, monkeypatch):
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    document_dir = tmp_path / "documents"
    document_dir.mkdir()
    monkeypatch.setattr(settings, "PDF_DIR", str(pdf_dir))
    monkeypatch.setattr(settings, "DOCUMENT_DIR", str(document_dir))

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
        username=username,
        password_hash="x",
        full_name=username,
        employee_id=employee.id if employee else None,
    )
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def _employee(db, code, uid, first_name, designation=None, department=None, location=None):
    employee = Employee(
        employee_code=code,
        first_name=first_name,
        last_name="Test",
        device_user_id=uid,
        status="active",
        designation=designation,
        department=department,
        location=location,
        ctc=900000,
        probation_months=3,
        confirmation_date=date(2026, 4, 1),
        father_or_spouse_name="Parent Name",
        pan_number="ABCDE1234F",
        aadhaar_number="123456789012",
        date_of_joining=date(2026, 1, 15),
    )
    db.add(employee)
    db.flush()
    return employee


def _setup_people(db):
    hr_role = _role(db, "HR Manager", ALL_CODES)
    employee_role = _role(db, "Employee", ["self.portal"])
    hr = _user(db, "hr", hr_role)

    department = Department(name="Engineering", code="ENG")
    designation = Designation(name="Engineer", department=department)
    location = Location(name="Bengaluru", code="BLR", city="Bengaluru")
    db.add_all([department, designation, location])
    db.flush()

    employee = _employee(db, "EMP100", "100", "Aarav", designation, department, location)
    other = _employee(db, "EMP101", "101", "Neha", designation, department, location)
    employee_user = _user(db, "emp", employee_role, employee)
    other_user = _user(db, "other", employee_role, other)
    db.flush()
    return {
        "hr": hr,
        "employee": employee,
        "employee_user": employee_user,
        "other_user": other_user,
        "designation": designation,
    }


def _template(db, letter_type="appointment", name="Standard", body=None):
    template = LetterTemplate(
        name=name,
        letter_type=letter_type,
        body=body or (
            "<p>{{company_name}}</p>"
            "<p>{{employee_name}} {{candidate_name}} {{designation}} "
            "{{joining_date}} {{ctc}} {{probation_months}} "
            "{{confirmation_date}} {{father_name}}</p>"
        ),
        version=1,
        is_active=True,
    )
    db.add(template)
    db.flush()
    return template


def _company_settings(db):
    set_settings(db, {
        "company_name": "Acme",
        "company_address": "Bengaluru",
        "signatory_name": "HR Head",
        "signatory_designation": "Manager",
    })


def test_create_letter_defaults_from_master_and_freezes_template(db):
    session, _ = db
    people = _setup_people(session)
    template = _template(session)
    _company_settings(session)

    created = router.create_letter(
        LetterCreate(
            letter_type="appointment",
            template_id=template.id,
            employee_id=people["employee"].id,
            issue_date="",
            joining_date="",
        ),
        session,
        people["hr"],
    )

    assert created["status"] == "pending_approval"
    assert created["designation"] == "Engineer"
    assert created["ctc"] == 900000
    assert created["joining_date"] == date(2026, 1, 15)
    assert created["letter_number"].startswith("APP-")

    stored = session.get(Letter, created["id"])
    assert stored.template_version == 1
    assert stored.body_snapshot == template.body


def test_approval_gate_snapshot_and_pdf_generation(db):
    session, pdf_dir = db
    people = _setup_people(session)
    template = _template(session)
    _company_settings(session)

    created = router.create_letter(
        LetterCreate(
            letter_type="appointment",
            template_id=template.id,
            employee_id=people["employee"].id,
        ),
        session,
        people["hr"],
    )

    with pytest.raises(HTTPException) as blocked:
        router.generate_letter(created["id"], session, people["hr"])
    assert blocked.value.status_code == 400
    assert "approval" in blocked.value.detail.lower()

    approved = router.approve_letter(created["id"], session, people["hr"])
    assert approved["status"] == "approved"

    changed = router.update_template(
        template.id,
        LetterTemplateUpdate(body="<p>CHANGED {{employee_name}}</p>"),
        session,
        people["hr"],
    )
    assert changed["version"] == 2

    generated = router.generate_letter(created["id"], session, people["hr"])
    assert generated["status"] == "generated"
    assert generated["template_version"] == 1
    assert generated["pdf_filename"]

    pdf_path = pdf_dir / generated["pdf_filename"]
    assert pdf_path.exists()
    assert pdf_path.read_bytes()[:4] == b"%PDF"

    detail = router.get_letter(created["id"], session, people["hr"])
    assert "CHANGED" not in detail["preview"]
    assert "Acme" in detail["preview"]
    assert "Aarav Test" in detail["preview"]


def test_self_download_is_limited_to_own_generated_letters(db):
    session, _ = db
    people = _setup_people(session)
    template = _template(session)
    _company_settings(session)

    created = router.create_letter(
        LetterCreate(
            letter_type="appointment",
            template_id=template.id,
            employee_id=people["employee"].id,
        ),
        session,
        people["hr"],
    )
    router.approve_letter(created["id"], session, people["hr"])
    router.generate_letter(created["id"], session, people["hr"])

    own = router.download_letter(created["id"], session, people["employee_user"])
    assert own.status_code == 200

    with pytest.raises(HTTPException) as denied:
        router.download_letter(created["id"], session, people["other_user"])
    assert denied.value.status_code == 403

    hr_download = router.download_letter(created["id"], session, people["hr"])
    assert hr_download.status_code == 200


def test_offer_letters_support_new_joinees_and_missing_fields(db):
    session, _ = db
    people = _setup_people(session)
    template = _template(
        session,
        letter_type="offer",
        name="Offer",
        body=(
            "<p>{{company_name}}</p>"
            "<p>Dear {{candidate_name}}, {{designation}} {{joining_date}} "
            "{{ctc}} {{offer_valid_until}}</p>"
        ),
    )
    _company_settings(session)

    offer = router.create_letter(
        LetterCreate(
            letter_type="offer",
            template_id=template.id,
            candidate_name="Jane Doe",
            designation="Engineer",
            joining_date=date(2026, 2, 1),
            offer_valid_until=date(2026, 1, 25),
            ctc=700000,
        ),
        session,
        people["hr"],
    )
    assert offer["letter_number"].startswith("OFF-")
    router.approve_letter(offer["id"], session, people["hr"])
    generated = router.generate_letter(offer["id"], session, people["hr"])
    assert generated["pdf_filename"]

    incomplete = router.create_letter(
        LetterCreate(
            letter_type="offer",
            template_id=template.id,
            candidate_name="No CTC",
            designation="Engineer",
            joining_date=date(2026, 2, 1),
        ),
        session,
        people["hr"],
    )
    router.approve_letter(incomplete["id"], session, people["hr"])
    with pytest.raises(HTTPException) as blocked:
        router.generate_letter(incomplete["id"], session, people["hr"])
    assert blocked.value.status_code == 400
    assert "ctc" in blocked.value.detail.lower()


def test_template_versioning_and_company_settings(db):
    session, _ = db
    people = _setup_people(session)

    created = router.create_template(
        LetterTemplateCreate(
            name="Custom offer",
            letter_type="offer",
            body="<p>Hi {{candidate_name}}</p>",
        ),
        session,
        people["hr"],
    )
    assert created["version"] == 1

    updated = router.update_template(
        created["id"],
        LetterTemplateUpdate(body="<p>Hello {{candidate_name}}</p>"),
        session,
        people["hr"],
    )
    assert updated["version"] == 2

    saved = router.update_settings(
        LetterSettings(
            company_name="New Co",
            company_address="Mumbai",
            signatory_name="Director",
            signatory_designation="HR",
        ),
        session,
        people["hr"],
    )
    assert saved["company_name"] == "New Co"
    assert get_settings(session) == saved


def test_generated_letters_appear_in_employee_documents(db):
    session, _ = db
    people = _setup_people(session)
    appointment_template = _template(session)
    offer_template = _template(session, letter_type="offer", name="Offer")
    _company_settings(session)

    appointment = router.create_letter(
        LetterCreate(
            letter_type="appointment",
            template_id=appointment_template.id,
            employee_id=people["employee"].id,
        ),
        session,
        people["hr"],
    )
    offer = router.create_letter(
        LetterCreate(
            letter_type="offer",
            template_id=offer_template.id,
            employee_id=people["employee"].id,
            offer_valid_until=date(2026, 1, 25),
        ),
        session,
        people["hr"],
    )
    for letter in (appointment, offer):
        router.approve_letter(letter["id"], session, people["hr"])
        router.generate_letter(letter["id"], session, people["hr"])

    rows = (
        session.query(EmployeeDocument)
        .filter(EmployeeDocument.employee_id == people["employee"].id)
        .all()
    )
    assert {row.category for row in rows} == {"appointment_order", "offer_letter"}
    for row in rows:
        assert row.letter_id in {appointment["id"], offer["id"]}
        assert row.original_filename.endswith(".pdf")
        assert row.content_type == "application/pdf"
        assert Path(settings.DOCUMENT_DIR, row.stored_filename).exists()
        response = documents_router.download_document(row.id, session, people["employee_user"])
        assert response.status_code == 200

    assert documents.query_visible(session, people["employee_user"]).all() != []
    assert documents.query_visible(session, people["other_user"]).all() == []

