"""In-app notifications such as contract renewal reminders."""

from datetime import date, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import can, get_current_user, is_admin, is_hr
from app.config import settings
from app.database import get_db
from app.models import Employee, User

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


def _contract_notifications(db: Session, user: User) -> list[dict]:
    today = date.today()
    window_end = today + timedelta(days=settings.CONTRACT_RENEWAL_NOTICE_DAYS)
    can_view_all = is_admin(user) or is_hr(user) or can(user, "leave.final_approve")
    own_id = user.employee_id
    rows = (
        db.query(Employee)
        .filter(
            Employee.status == "active",
            Employee.employment_type == "Contract",
            Employee.contract_end_date.isnot(None),
            Employee.contract_end_date <= window_end,
        )
        .order_by(Employee.contract_end_date, Employee.employee_code)
        .all()
    )
    items = []
    for employee in rows:
        if not can_view_all and employee.id != own_id:
            continue
        end_date = employee.contract_end_date
        if end_date is None:
            continue
        days_left = (end_date - today).days
        is_self = employee.id == own_id
        date_text = end_date.strftime("%d %b %Y")
        if days_left < 0:
            severity = "danger"
            status = "expired"
            title = "Contract renewal overdue"
            message = (
                f"Your contract expired on {date_text}. Please contact HR for renewal."
                if is_self else
                f"Contract of {employee.full_name} ({employee.employee_code}) expired on {date_text}. Review renewal."
            )
        elif days_left <= 15:
            severity = "danger"
            status = "urgent"
            title = "Contract renewal due soon"
            message = (
                f"Your contract expires in {days_left} day{'s' if days_left != 1 else ''} on {date_text}. Please contact HR."
                if is_self else
                f"Contract of {employee.full_name} ({employee.employee_code}) expires in {days_left} day{'s' if days_left != 1 else ''} on {date_text}."
            )
        else:
            severity = "warning"
            status = "upcoming"
            title = "Contract renewal upcoming"
            message = (
                f"Your contract is due for renewal in {days_left} days on {date_text}. Please contact HR if needed."
                if is_self else
                f"Contract of {employee.full_name} ({employee.employee_code}) is due for renewal in {days_left} days on {date_text}."
            )
        items.append({
            "id": f"contract-{employee.id}-{end_date.isoformat()}",
            "type": "contract_renewal",
            "title": title,
            "message": message,
            "employee_id": employee.id,
            "employee_code": employee.employee_code,
            "employee_name": employee.full_name,
            "contract_end_date": end_date.isoformat(),
            "days_remaining": days_left,
            "status": status,
            "severity": severity,
            "is_self": is_self,
        })
    return items


@router.get("")
def list_notifications(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    items = _contract_notifications(db, user)
    return {"items": items, "count": len(items)}
