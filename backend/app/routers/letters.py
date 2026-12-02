"""Letter templates, approvals and generated PDF snapshots."""

import os
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth import can, require
from app.config import settings
from app.database import get_db
from app.models import Employee, Letter, LetterTemplate
from app.schemas import (
    LetterCreate, LetterOut, LetterSettings, LetterTemplateCreate,
    LetterTemplateOut, LetterTemplateUpdate,
)
from app.services.letters import (
    LetterError, generate_pdf, get_settings, render_letter_body, set_settings,
)

router = APIRouter(prefix="/api/letters", tags=["Letters"])


def _fail(error: LetterError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=str(error))


def _serialize(db: Session, letter: Letter) -> dict:
    data = LetterOut.model_validate(letter).model_dump()
    employee = db.get(Employee, letter.employee_id) if letter.employee_id else None
    data["employee_code"] = employee.employee_code if employee else None
    data["employee_name"] = employee.full_name if employee else letter.candidate_name
    return data


@router.get("/meta")
def meta(db: Session = Depends(get_db), _=Depends(require("letter.view", "letter.manage"))):
    templates = db.query(LetterTemplate).order_by(LetterTemplate.letter_type, LetterTemplate.name).all()
    employees = db.query(Employee).order_by(Employee.employee_code).all()
    return {
        "templates": [LetterTemplateOut.model_validate(item).model_dump() for item in templates],
        "settings": get_settings(db),
        "employees": [
            {
                "id": item.id,
                "employee_code": item.employee_code,
                "name": item.full_name,
                "designation": item.designation_name,
                "department": item.department_name,
                "location": item.location_name,
                "ctc": item.ctc,
                "date_of_joining": item.date_of_joining.isoformat() if item.date_of_joining else None,
            }
            for item in employees
        ],
    }


@router.get("/settings")
def read_settings(db: Session = Depends(get_db), _=Depends(require("letter.manage"))):
    return get_settings(db)


@router.put("/settings")
def update_settings(payload: LetterSettings, db: Session = Depends(get_db),
                    _=Depends(require("letter.manage"))):
    return set_settings(db, payload.model_dump())


@router.get("/templates")
def list_templates(db: Session = Depends(get_db), _=Depends(require("letter.view", "letter.manage"))):
    rows = db.query(LetterTemplate).order_by(LetterTemplate.letter_type, LetterTemplate.name).all()
    return [LetterTemplateOut.model_validate(row).model_dump() for row in rows]


@router.post("/templates", status_code=201)
def create_template(payload: LetterTemplateCreate, db: Session = Depends(get_db),
                    user=Depends(require("letter.manage"))):
    template = LetterTemplate(**payload.model_dump())
    db.add(template)
    db.commit()
    db.refresh(template)
    return LetterTemplateOut.model_validate(template).model_dump()


@router.put("/templates/{template_id}")
def update_template(template_id: int, payload: LetterTemplateUpdate,
                    db: Session = Depends(get_db), _=Depends(require("letter.manage"))):
    template = db.get(LetterTemplate, template_id)
    if template is None:
        raise HTTPException(404, "Letter template not found")
    changes = payload.model_dump(exclude_unset=True)
    if "body" in changes and changes["body"] != template.body:
        template.version += 1
    for key, value in changes.items():
        setattr(template, key, value)
    db.commit()
    db.refresh(template)
    return LetterTemplateOut.model_validate(template).model_dump()


@router.delete("/templates/{template_id}", status_code=204)
def delete_template(template_id: int, db: Session = Depends(get_db),
                    _=Depends(require("letter.manage"))):
    template = db.get(LetterTemplate, template_id)
    if template is None:
        raise HTTPException(404, "Letter template not found")
    db.delete(template)
    db.commit()
    return Response(status_code=204)


@router.get("/mine")
def my_letters(db: Session = Depends(get_db), user=Depends(require("self.portal"))):
    if not user.employee_id:
        return []
    rows = db.query(Letter).filter(
        Letter.employee_id == user.employee_id,
        Letter.status.in_(["generated", "sent"]),
    ).order_by(Letter.generated_at.desc()).all()
    return [_serialize(db, row) for row in rows]


@router.get("")
def list_letters(letter_type: str | None = None, db: Session = Depends(get_db),
                 _=Depends(require("letter.view", "letter.manage"))):
    query = db.query(Letter)
    if letter_type:
        query = query.filter(Letter.letter_type == letter_type)
    rows = query.order_by(Letter.created_at.desc()).all()
    return [_serialize(db, row) for row in rows]


@router.post("", status_code=201)
def create_letter(payload: LetterCreate, db: Session = Depends(get_db),
                  user=Depends(require("letter.manage"))):
    template = db.get(LetterTemplate, payload.template_id)
    if template is None or not template.is_active:
        raise HTTPException(400, "Select an active letter template")
    if template.letter_type != payload.letter_type:
        raise HTTPException(400, "Template type does not match the letter type")
    data = payload.model_dump()
    if data.get("employee_id"):
        employee = db.get(Employee, data["employee_id"])
        if employee is None:
            raise HTTPException(404, "Employee not found")
        # model_dump() keeps absent fields as None, so fill blanks explicitly.
        defaults = {
            "candidate_name": employee.full_name,
            "designation": employee.designation_name,
            "department": employee.department_name,
            "location": employee.location_name,
            "ctc": employee.ctc,
            "probation_months": employee.probation_months,
            "joining_date": employee.date_of_joining,
        }
        for key, value in defaults.items():
            if data.get(key) in (None, ""):
                data[key] = value
    elif not data.get("candidate_name"):
        raise HTTPException(400, "Select an employee or enter a new joinee's name")
    if not data.get("issue_date"):
        data["issue_date"] = date.today()

    # Freeze the approved wording now. Later template edits cannot silently
    # change a letter that is already waiting for generation.
    data["template_version"] = template.version
    data["body_snapshot"] = template.body

    letter = Letter(status="pending_approval", created_by=user.id, **data)
    db.add(letter)
    db.flush()
    if not letter.letter_number:
        prefix = "APP" if letter.letter_type == "appointment" else "OFF"
        letter.letter_number = f"{prefix}-{date.today().year}-{letter.id:04d}"
    db.commit()
    db.refresh(letter)
    return _serialize(db, letter)


@router.get("/{letter_id}")
def get_letter(letter_id: int, db: Session = Depends(get_db),
               _=Depends(require("letter.view", "letter.manage"))):
    letter = db.get(Letter, letter_id)
    if letter is None:
        raise HTTPException(404, "Letter not found")
    data = _serialize(db, letter)
    template = db.get(LetterTemplate, letter.template_id) if letter.template_id else None
    try:
        data["preview"] = render_letter_body(letter, db, template) if template else ""
    except LetterError as error:
        raise _fail(error)
    return data


@router.post("/{letter_id}/approve")
def approve_letter(letter_id: int, db: Session = Depends(get_db),
                   user=Depends(require("letter.approve"))):
    letter = db.get(Letter, letter_id)
    if letter is None:
        raise HTTPException(404, "Letter not found")
    if letter.status != "pending_approval":
        raise HTTPException(400, "Only letters awaiting approval can be approved")
    letter.status = "approved"
    letter.approved_by = user.id
    letter.approved_at = datetime.now()
    db.commit()
    db.refresh(letter)
    return _serialize(db, letter)


@router.post("/{letter_id}/generate")
def generate_letter(letter_id: int, db: Session = Depends(get_db),
                    _=Depends(require("letter.manage"))):
    letter = db.get(Letter, letter_id)
    if letter is None:
        raise HTTPException(404, "Letter not found")
    if letter.status != "approved":
        raise HTTPException(400, "HR/admin approval is required before generation")
    try:
        generate_pdf(letter, db)
    except LetterError as error:
        raise _fail(error)
    return _serialize(db, letter)


@router.post("/{letter_id}/send")
def send_letter(letter_id: int, db: Session = Depends(get_db),
                _=Depends(require("letter.manage"))):
    letter = db.get(Letter, letter_id)
    if letter is None:
        raise HTTPException(404, "Letter not found")
    if letter.status not in ("generated", "sent"):
        raise HTTPException(400, "Generate the letter before marking it sent")
    letter.status = "sent"
    letter.sent_at = datetime.now()
    db.commit()
    db.refresh(letter)
    return _serialize(db, letter)


@router.get("/{letter_id}/pdf")
def download_letter(letter_id: int, db: Session = Depends(get_db),
                    user=Depends(require("letter.view", "letter.manage", "self.portal"))):
    letter = db.get(Letter, letter_id)
    if letter is None or not letter.pdf_filename:
        raise HTTPException(404, "Generated PDF not found")
    can_view_all = can(user, "letter.view") or can(user, "letter.manage")
    if not can_view_all and (letter.employee_id != user.employee_id
                             or letter.status not in ("generated", "sent")):
        raise HTTPException(403, "You can only download your own generated letters")
    path = os.path.join(settings.PDF_DIR, letter.pdf_filename)
    return FileResponse(path, media_type="application/pdf", filename=letter.pdf_filename)


@router.delete("/{letter_id}", status_code=204)
def delete_letter(letter_id: int, db: Session = Depends(get_db),
                  _=Depends(require("letter.manage"))):
    letter = db.get(Letter, letter_id)
    if letter is None:
        raise HTTPException(404, "Letter not found")
    if letter.status in ("generated", "sent"):
        raise HTTPException(400, "Generated letters are kept for history")
    db.delete(letter)
    db.commit()
    return Response(status_code=204)
