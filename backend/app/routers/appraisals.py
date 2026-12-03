"""Annual appraisal cycles, review workflow and final PDF sign-off."""

import os
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth import can, require
from app.config import settings
from app.database import get_db
from app.models import Appraisal, AppraisalCycle, Employee, User
from app.schemas import (
    AppraisalCycleCreate, AppraisalCycleUpdate, AppraisalFinalize,
    AppraisalManagerSubmit, AppraisalSelfSubmit,
)
from app.services.appraisals import (
    AppraisalError, generate_pdf, require_window, serialize, serialize_cycle,
    sync_participants, today, validate_dates,
)

router = APIRouter(prefix="/api/appraisals", tags=["Appraisals"])


def _fail(error: AppraisalError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=str(error))


def _cycle(db: Session, cycle_id: int) -> AppraisalCycle:
    cycle = db.get(AppraisalCycle, cycle_id)
    if cycle is None:
        raise HTTPException(404, "Appraisal cycle not found")
    return cycle


def _visible_cycle(db: Session, user: User, cycle_id: int) -> AppraisalCycle:
    cycle = _cycle(db, cycle_id)
    if cycle.status == "draft" and not can(user, "appraisal.final"):
        raise HTTPException(404, "Appraisal cycle not found")
    return cycle


def _visible_cycles(db: Session, user: User) -> list[AppraisalCycle]:
    query = db.query(AppraisalCycle)
    if not can(user, "appraisal.final"):
        query = query.filter(AppraisalCycle.status != "draft")
    return query.order_by(AppraisalCycle.from_date.desc()).all()


def _default_cycle(db: Session, user: User) -> AppraisalCycle | None:
    cycles = _visible_cycles(db, user)
    active = next((cycle for cycle in cycles if cycle.status == "active"), None)
    return active or (cycles[0] if cycles else None)


def _visible_employee_ids(db: Session, user: User) -> list[int] | None:
    """None means all employees; otherwise the manager/self scope."""
    if can(user, "appraisal.final"):
        return None
    if not user.employee_id:
        return []
    if can(user, "appraisal.manage"):
        report_ids = [
            row[0]
            for row in db.query(Employee.id)
            .filter(Employee.manager_id == user.employee_id)
            .all()
        ]
        return sorted({user.employee_id, *report_ids})
    return [user.employee_id]


def _appraisal(db: Session, user: User, appraisal_id: int) -> Appraisal:
    appraisal = db.get(Appraisal, appraisal_id)
    if appraisal is None:
        raise HTTPException(404, "Appraisal not found")
    visible = _visible_employee_ids(db, user)
    if visible is not None and appraisal.employee_id not in visible:
        raise HTTPException(404, "Appraisal not found")
    return appraisal


def _can_review(appraisal: Appraisal, user: User) -> bool:
    if can(user, "appraisal.final"):
        return True
    if not can(user, "appraisal.manage") or not user.employee_id:
        return False
    employee = appraisal.employee
    return bool(employee and employee.manager_id == user.employee_id)


@router.get("/meta")
def meta(db: Session = Depends(get_db), user=Depends(
    require("appraisal.self", "appraisal.manage", "appraisal.final")
)):
    return {
        "cycles": [serialize_cycle(db, cycle) for cycle in _visible_cycles(db, user)],
        "today": today().isoformat(),
        "employee_id": user.employee_id,
    }


@router.get("/cycles")
def list_cycles(db: Session = Depends(get_db), user=Depends(
    require("appraisal.self", "appraisal.manage", "appraisal.final")
)):
    return [serialize_cycle(db, cycle) for cycle in _visible_cycles(db, user)]


@router.post("/cycles", status_code=201)
def create_cycle(payload: AppraisalCycleCreate, db: Session = Depends(get_db),
                 _=Depends(require("appraisal.final"))):
    try:
        validate_dates(db, payload.from_date, payload.to_date)
    except AppraisalError as error:
        raise _fail(error)
    name = payload.name.strip() or f"Appraisal {payload.from_date.year}"
    cycle = AppraisalCycle(
        name=name, from_date=payload.from_date, to_date=payload.to_date,
        status="draft",
    )
    db.add(cycle)
    db.commit()
    db.refresh(cycle)
    return serialize_cycle(db, cycle)


@router.put("/cycles/{cycle_id}")
def update_cycle(cycle_id: int, payload: AppraisalCycleUpdate,
                 db: Session = Depends(get_db), _=Depends(require("appraisal.final"))):
    cycle = _cycle(db, cycle_id)
    if cycle.status == "closed":
        raise HTTPException(400, "Closed appraisal cycles cannot be edited")
    from_date = payload.from_date or cycle.from_date
    to_date = payload.to_date or cycle.to_date
    try:
        validate_dates(db, from_date, to_date, exclude_id=cycle.id)
    except AppraisalError as error:
        raise _fail(error)
    if payload.name is not None:
        cycle.name = payload.name.strip() or cycle.name
    cycle.from_date = from_date
    cycle.to_date = to_date
    db.commit()
    db.refresh(cycle)
    return serialize_cycle(db, cycle)


@router.delete("/cycles/{cycle_id}", status_code=204)
def delete_cycle(cycle_id: int, db: Session = Depends(get_db),
                 _=Depends(require("appraisal.final"))):
    cycle = _cycle(db, cycle_id)
    if cycle.status != "draft":
        raise HTTPException(400, "Only draft cycles can be deleted")
    if db.query(Appraisal).filter(Appraisal.cycle_id == cycle.id).first():
        raise HTTPException(400, "This cycle already has appraisal records")
    db.delete(cycle)
    db.commit()
    return Response(status_code=204)


@router.post("/cycles/{cycle_id}/activate")
def activate_cycle(cycle_id: int, db: Session = Depends(get_db),
                   _=Depends(require("appraisal.final"))):
    cycle = _cycle(db, cycle_id)
    if cycle.status != "draft":
        raise HTTPException(400, "Only draft cycles can be activated")
    try:
        validate_dates(db, cycle.from_date, cycle.to_date, exclude_id=cycle.id)
    except AppraisalError as error:
        raise _fail(error)
    if today() > cycle.to_date:
        raise HTTPException(400, "The appraisal window has already ended")
    cycle.status = "active"
    db.commit()
    created = sync_participants(db, cycle)
    db.refresh(cycle)
    return {"cycle": serialize_cycle(db, cycle), "participants_created": created}


@router.post("/cycles/{cycle_id}/close")
def close_cycle(cycle_id: int, db: Session = Depends(get_db),
                _=Depends(require("appraisal.final"))):
    cycle = _cycle(db, cycle_id)
    if cycle.status != "active":
        raise HTTPException(400, "Only active cycles can be closed")
    cycle.status = "closed"
    db.commit()
    db.refresh(cycle)
    return serialize_cycle(db, cycle)


@router.post("/cycles/{cycle_id}/sync")
def sync_cycle_participants(cycle_id: int, db: Session = Depends(get_db),
                            _=Depends(require("appraisal.final"))):
    cycle = _cycle(db, cycle_id)
    if cycle.status != "active":
        raise HTTPException(400, "Participants can only be synced for an active cycle")
    created = sync_participants(db, cycle)
    db.refresh(cycle)
    return {"cycle": serialize_cycle(db, cycle), "participants_created": created}


@router.get("")
def list_appraisals(cycle_id: int | None = None, status: str | None = None,
                    db: Session = Depends(get_db), user=Depends(
                        require("appraisal.self", "appraisal.manage", "appraisal.final")
                    )):
    if cycle_id is not None:
        cycle = _visible_cycle(db, user, cycle_id)
    else:
        cycle = _default_cycle(db, user)
    if cycle is None:
        return []

    query = (
        db.query(Appraisal)
        .join(Employee)
        .filter(Appraisal.cycle_id == cycle.id)
    )
    if status:
        query = query.filter(Appraisal.status == status)
    visible = _visible_employee_ids(db, user)
    if visible is not None:
        query = query.filter(Appraisal.employee_id.in_(visible))
    rows = query.order_by(Employee.employee_code).all()
    return [serialize(db, row) for row in rows]


@router.get("/{appraisal_id}")
def get_appraisal(appraisal_id: int, db: Session = Depends(get_db), user=Depends(
    require("appraisal.self", "appraisal.manage", "appraisal.final")
)):
    appraisal = _appraisal(db, user, appraisal_id)
    return serialize(db, appraisal)


@router.post("/{appraisal_id}/self")
def submit_self_review(appraisal_id: int, payload: AppraisalSelfSubmit,
                       db: Session = Depends(get_db),
                       user=Depends(require("appraisal.self"))):
    appraisal = _appraisal(db, user, appraisal_id)
    if appraisal.employee_id != user.employee_id:
        raise HTTPException(403, "You can only submit your own self-review")
    try:
        require_window(appraisal.cycle)
    except AppraisalError as error:
        raise _fail(error)
    if appraisal.status != "pending_self":
        raise HTTPException(400, "This self-review has already been submitted")
    appraisal.self_rating = payload.self_rating
    appraisal.self_summary = payload.self_summary.strip()
    appraisal.submitted_at = datetime.now()
    appraisal.status = "pending_manager"
    db.commit()
    db.refresh(appraisal)
    return serialize(db, appraisal)


@router.post("/{appraisal_id}/manager")
def submit_manager_review(appraisal_id: int, payload: AppraisalManagerSubmit,
                          db: Session = Depends(get_db), user=Depends(
                              require("appraisal.manage", "appraisal.final")
                          )):
    appraisal = _appraisal(db, user, appraisal_id)
    if not _can_review(appraisal, user):
        raise HTTPException(403, "You can only review your own team's appraisals")
    try:
        require_window(appraisal.cycle)
    except AppraisalError as error:
        raise _fail(error)
    if appraisal.status != "pending_manager":
        raise HTTPException(400, "This appraisal is not waiting for a manager review")
    appraisal.manager_rating = payload.manager_rating
    appraisal.manager_summary = payload.manager_summary.strip()
    appraisal.manager_submitted_at = datetime.now()
    appraisal.status = "pending_hr"
    db.commit()
    db.refresh(appraisal)
    return serialize(db, appraisal)


@router.post("/{appraisal_id}/finalize")
def finalize_appraisal(appraisal_id: int, payload: AppraisalFinalize,
                       db: Session = Depends(get_db),
                       user=Depends(require("appraisal.final"))):
    appraisal = _appraisal(db, user, appraisal_id)
    try:
        require_window(appraisal.cycle)
    except AppraisalError as error:
        raise _fail(error)
    if appraisal.status != "pending_hr":
        raise HTTPException(400, "This appraisal is not waiting for HR sign-off")
    appraisal.hr_rating = payload.hr_rating
    appraisal.hr_summary = payload.hr_summary.strip()
    appraisal.recommended_increment_pct = payload.recommended_increment_pct
    appraisal.revised_designation = (payload.revised_designation or "").strip() or None
    appraisal.effective_date = payload.effective_date
    appraisal.status = "finalized"
    appraisal.finalized_at = datetime.now()
    try:
        db.flush()
        generate_pdf(appraisal, db)
    except Exception as error:  # Keep the workflow intact if PDF rendering fails.
        db.rollback()
        raise HTTPException(500, f"Could not generate appraisal PDF: {error}") from error
    db.refresh(appraisal)
    return serialize(db, appraisal)


@router.get("/{appraisal_id}/pdf")
def download_appraisal_pdf(appraisal_id: int, db: Session = Depends(get_db),
                           user=Depends(require(
                               "appraisal.self", "appraisal.manage", "appraisal.final"
                           ))):
    appraisal = _appraisal(db, user, appraisal_id)
    if not appraisal.pdf_filename:
        raise HTTPException(404, "Final appraisal PDF not found")
    if appraisal.status != "finalized":
        raise HTTPException(403, "The appraisal PDF is available after HR sign-off")
    if not can(user, "appraisal.final"):
        employee = appraisal.employee
        manager_ok = (
            can(user, "appraisal.manage")
            and employee is not None
            and employee.manager_id == user.employee_id
        )
        if appraisal.employee_id != user.employee_id and not manager_ok:
            raise HTTPException(403, "You cannot download this appraisal")
    path = os.path.join(settings.PDF_DIR, appraisal.pdf_filename)
    if not os.path.exists(path):
        raise HTTPException(404, "Appraisal PDF file is missing")
    return FileResponse(
        path, media_type="application/pdf",
        filename=f"Appraisal_{appraisal.employee.employee_code if appraisal.employee else appraisal.id}.pdf",
    )
