"""Storage and visibility rules for employee documents and self-service KYC uploads."""

import os
import re
import shutil
from datetime import datetime
from uuid import uuid4

from sqlalchemy.orm import Session

from app.auth import is_hr
from app.config import settings
from app.models import Employee, EmployeeDocument, Letter, User

HR_CATEGORIES = {
    "appointment_order": "Appointment letter",
    "offer_letter": "Offer letter",
    "medical_fitness": "Medical fitness certificate",
    "antecedent_verification": "Antecedent verification form",
}
EMPLOYEE_UPLOAD_CATEGORIES = {
    "cv": "CV / Resume",
    "qualification_10_12": "Qualification (10th to 12th)",
    "previous_salary_slip": "Previous organisation salary slip",
    "previous_experience_letter": "Previous organisation experience letter",
    "employee_pan": "Employee PAN card",
    "employee_aadhaar": "Employee Aadhaar card",
    "nominee_pan": "Nominee PAN card",
    "nominee_aadhaar": "Nominee Aadhaar card",
}
CATEGORIES = {**HR_CATEGORIES, **EMPLOYEE_UPLOAD_CATEGORIES}
CONFIDENTIAL = {"antecedent_verification"}
ALLOWED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".jpg", ".jpeg", ".png",
}
MAX_BYTES = 1024 * 1024  # 1 MB; oversized images are compressed in the browser


class DocumentError(ValueError):
    """Raised for invalid uploads or unauthorised document access."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _direct_permissions(user: User) -> set[str]:
    codes: set[str] = set()
    for role in user.roles or []:
        codes.update(role.permissions or [])
    return codes


def can_self_upload(user: User) -> bool:
    """A user with a linked employee profile may manage their own KYC files."""
    return bool(user.employee_id) and bool(
        _direct_permissions(user) & {"self.portal", "document.view"}
    )


def visible_document(document: EmployeeDocument, user: User) -> bool:
    if document.category in CONFIDENTIAL:
        return is_hr(user)
    if is_hr(user):
        return True
    return user.employee_id == document.employee_id


def query_visible(db: Session, user: User, employee_id: int | None = None,
                  category: str | None = None):
    query = db.query(EmployeeDocument)
    if category:
        query = query.filter(EmployeeDocument.category == category)
    if is_hr(user):
        if employee_id:
            query = query.filter(EmployeeDocument.employee_id == employee_id)
    else:
        own_id = user.employee_id or -1
        query = query.filter(
            EmployeeDocument.employee_id == own_id,
            ~EmployeeDocument.category.in_(CONFIDENTIAL),
        )
        if employee_id and employee_id != user.employee_id:
            raise DocumentError("You can only view your own documents", 403)
    return query.order_by(EmployeeDocument.uploaded_at.desc())


def serialize(db: Session, document: EmployeeDocument) -> dict:
    employee = db.get(Employee, document.employee_id)
    uploader = db.get(User, document.uploaded_by) if document.uploaded_by else None
    return {
        "id": document.id,
        "employee_id": document.employee_id,
        "employee_code": employee.employee_code if employee else None,
        "employee_name": employee.full_name if employee else None,
        "category": document.category,
        "category_label": CATEGORIES.get(document.category, document.category),
        "original_filename": document.original_filename,
        "content_type": document.content_type,
        "size_bytes": document.size_bytes or 0,
        "uploaded_by": document.uploaded_by,
        "uploaded_by_name": uploader.full_name if uploader else None,
        "uploaded_at": document.uploaded_at,
    }


def save_document(db: Session, user: User, employee_id: int, category: str,
                  filename: str, content_type: str | None, content: bytes) -> EmployeeDocument:
    hr_user = is_hr(user)
    if not hr_user:
        if not can_self_upload(user):
            raise DocumentError("Only HR can upload employee documents", 403)
        if employee_id != user.employee_id:
            raise DocumentError("You can only upload your own documents", 403)
        if category not in EMPLOYEE_UPLOAD_CATEGORIES:
            raise DocumentError("Only HR can upload this document type", 403)
    if category not in CATEGORIES:
        raise DocumentError("Unknown document type")
    if not filename or not content:
        raise DocumentError("An empty file cannot be uploaded")
    extension = os.path.splitext(filename)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise DocumentError("Only PDF, Word and image files are allowed")
    if len(content) > MAX_BYTES:
        raise DocumentError("File is larger than the 1 MB limit")
    if db.get(Employee, employee_id) is None:
        raise DocumentError("Employee not found", 404)

    directory = settings.DOCUMENT_DIR
    os.makedirs(directory, exist_ok=True)
    stored = f"{employee_id}_{category}_{uuid4().hex}{extension}"
    with open(os.path.join(directory, stored), "wb") as handle:
        handle.write(content)

    document = EmployeeDocument(
        employee_id=employee_id,
        category=category,
        original_filename=os.path.basename(filename),
        stored_filename=stored,
        content_type=content_type or "application/octet-stream",
        size_bytes=len(content),
        uploaded_by=user.id,
        uploaded_at=datetime.now(),
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    return document


def document_path(document: EmployeeDocument) -> str:
    return os.path.join(settings.DOCUMENT_DIR, document.stored_filename)


LETTER_CATEGORIES = {
    "appointment": "appointment_order",
    "offer": "offer_letter",
}


def attach_letter_pdf(db: Session, letter: Letter, force: bool = False) -> EmployeeDocument | None:
    """Publish a generated letter PDF in the employee's Documents list.

    The letter keeps its own frozen PDF snapshot; this creates a document row
    pointing at a copy so employees can download letters from Documents.
    """
    category = LETTER_CATEGORIES.get(letter.letter_type)
    if not letter.employee_id or not letter.pdf_filename or not category:
        return None
    source = os.path.join(settings.PDF_DIR, letter.pdf_filename)
    if not os.path.exists(source):
        return None

    document = (
        db.query(EmployeeDocument)
        .filter(EmployeeDocument.letter_id == letter.id)
        .order_by(EmployeeDocument.id)
        .first()
    )
    if document is not None and not force:
        return document

    directory = settings.DOCUMENT_DIR
    os.makedirs(directory, exist_ok=True)
    stored = f"{letter.employee_id}_{category}_{uuid4().hex}.pdf"
    target = os.path.join(directory, stored)
    shutil.copyfile(source, target)
    old_path = None
    if document is not None and document.stored_filename:
        old_path = os.path.join(directory, document.stored_filename)

    if document is None:
        document = EmployeeDocument(employee_id=letter.employee_id, letter_id=letter.id)
        db.add(document)
    label = "Appointment" if letter.letter_type == "appointment" else "Offer"
    number = re.sub(r"[^A-Za-z0-9_-]+", "-", letter.letter_number or f"letter-{letter.id}")
    document.employee_id = letter.employee_id
    document.category = category
    document.original_filename = f"{label}_Letter_{number}.pdf"
    document.stored_filename = stored
    document.content_type = "application/pdf"
    document.size_bytes = os.path.getsize(target)
    document.uploaded_by = letter.approved_by or letter.created_by
    document.uploaded_at = letter.generated_at or datetime.now()
    try:
        db.commit()
    except Exception:
        db.rollback()
        if os.path.exists(target):
            os.remove(target)
        raise
    db.refresh(document)
    if old_path and old_path != target and os.path.exists(old_path):
        os.remove(old_path)
    return document


def remove_document(db: Session, user: User, document_id: int) -> None:
    document = db.get(EmployeeDocument, document_id)
    if document is None:
        raise DocumentError("Document not found", 404)
    if not is_hr(user):
        own_kyc_upload = (
            can_self_upload(user)
            and document.category in EMPLOYEE_UPLOAD_CATEGORIES
            and document.employee_id == user.employee_id
            and document.uploaded_by == user.id
        )
        if not own_kyc_upload:
            raise DocumentError("You can only remove your own uploaded documents", 403)
    path = document_path(document)
    if os.path.exists(path):
        os.remove(path)
    db.delete(document)
    db.commit()
