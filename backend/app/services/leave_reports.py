"""HR Ready Reckoner leave summary and Excel export."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.models import Employee, LeaveRequest, LeaveType, User
from app.services.leave_workflow import date_span, effective_quota_for

SUMMARY_CODES = ("CL", "EL", "RH")
STATUS_LABELS = {
    "pending": "Pending",
    "manager_approved": "Manager approved",
    "verified": "Verified",
    "approved": "Approved",
    "rejected": "Rejected",
}
EMPLOYMENT_STATUS_LABELS = {
    "active": "Active",
    "inactive": "Inactive",
    "left": "Left",
}


def _employee_status(employee: Employee) -> str:
    return EMPLOYMENT_STATUS_LABELS.get(str(employee.status or "").lower(), str(employee.status or ""))


def _employee_category(employee: Employee) -> str:
    return employee.staff_category or "Employee"


def _approver_name(request: LeaveRequest, user_names: dict[int, str]) -> str:
    for user_id in (
        request.final_approved_by,
        request.approved_by,
        request.rejected_by,
        request.manager_approved_by,
        request.hr_verified_by,
    ):
        if user_id and user_id in user_names:
            return user_names[user_id]
    return ""


def build_ready_reckoner(db, year: int) -> dict:
    today = date.today()
    if year < 2000 or year > 2100:
        raise ValueError("Invalid year")
    reference = date(year, 12, 31) if year < today.year else today if year == today.year else date(year, 1, 1)
    employees = db.query(Employee).order_by(Employee.employee_code).all()
    leave_types = {
        (item.code or "").strip().upper(): item
        for item in db.query(LeaveType).all()
        if (item.code or "").strip()
    }
    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)

    requests = (
        db.query(LeaveRequest)
        .filter(LeaveRequest.from_date <= year_end, LeaveRequest.to_date >= year_start)
        .order_by(LeaveRequest.from_date, LeaveRequest.id)
        .all()
    )
    approved_dates: dict[tuple[int, int], set[date]] = defaultdict(set)
    for request in requests:
        if request.status != "approved":
            continue
        for day in date_span(request):
            if day.year == year:
                approved_dates[(request.employee_id, request.leave_type_id)].add(day)

    employees_by_id = {employee.id: employee for employee in employees}
    types_by_id = {item.id: item for item in leave_types.values()}
    user_names = {
        user.id: (user.full_name or user.username or "")
        for user in db.query(User).all()
    }

    summary_rows = []
    master_rows = []
    for employee in employees:
        entitlements: dict[str, float] = {}
        taken: dict[str, float] = {}
        for code in SUMMARY_CODES:
            leave_type = leave_types.get(code)
            if leave_type is None:
                entitlements[code] = 0.0
                taken[code] = 0.0
                continue
            quota, _source = effective_quota_for(db, employee, leave_type, year, reference)
            entitlements[code] = float(quota or 0)
            taken[code] = float(len(approved_dates.get((employee.id, leave_type.id), set())))

        summary_rows.append({
            "staff_id": employee.employee_code,
            "full_name": employee.full_name,
            "category": _employee_category(employee),
            "department": employee.department_name or "",
            "cl_entitled": entitlements["CL"],
            "cl_taken": taken["CL"],
            "cl_balance": entitlements["CL"] - taken["CL"],
            "el_entitled": entitlements["EL"],
            "el_taken": taken["EL"],
            "el_balance": entitlements["EL"] - taken["EL"],
            "rh_entitled": entitlements["RH"],
            "rh_taken": taken["RH"],
            "rh_balance": entitlements["RH"] - taken["RH"],
            "overall_status": _employee_status(employee),
        })
        master_rows.append({
            "staff_id": employee.employee_code,
            "full_name": employee.full_name,
            "category": _employee_category(employee),
            "department": employee.department_name or "",
            "designation": employee.designation_name or "",
            "date_of_joining": employee.date_of_joining,
            "mobile": employee.phone or "",
            "email": employee.email or "",
            "reporting_to": employee.manager.full_name if employee.manager else "",
            "cl_entitlement": entitlements["CL"],
            "el_entitlement": entitlements["EL"],
            "rh_entitlement": entitlements["RH"],
            "employment_status": _employee_status(employee),
            "remarks": "",
        })

    register_rows = []
    for index, request in enumerate(requests, start=1):
        employee = employees_by_id.get(request.employee_id)
        leave_type = types_by_id.get(request.leave_type_id)
        code = (leave_type.code or leave_type.name) if leave_type else ""
        register_rows.append({
            "entry_no": index,
            "staff_id": employee.employee_code if employee else "",
            "name": employee.full_name if employee else "",
            "category": _employee_category(employee) if employee else "",
            "department": employee.department_name if employee and employee.department else "",
            "leave_type": code,
            "from_date": request.from_date,
            "to_date": request.to_date,
            "days": request.days,
            "reason": request.reason or "",
            "applied_on": request.created_at,
            "approval_status": STATUS_LABELS.get(request.status, request.status),
            "approved_by": _approver_name(request, user_names),
            "reference": request.reject_reason or request.verification_notes or "",
        })

    return {
        "year": year,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "summary": summary_rows,
        "employees": master_rows,
        "register": register_rows,
    }


HEADER_FILL = PatternFill("solid", fgColor="0F766E")
HEADER_FONT = Font(bold=True, color="FFFFFF", size=10)
THIN = Side(style="thin", color="D9E6E8")
CELL_BORDER = Border(bottom=THIN, left=THIN, right=THIN, top=THIN)


def _add_table(ws, headers: list[str], rows: list[list], widths: list[int], date_cols=(), datetime_cols=()):
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = CELL_BORDER
    for row in rows:
        ws.append(row)
    for row_idx in range(2, ws.max_row + 1):
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.border = CELL_BORDER
            if col_idx in date_cols:
                cell.number_format = "yyyy-mm-dd"
            elif col_idx in datetime_cols:
                cell.number_format = "yyyy-mm-dd hh:mm"
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    ws.row_dimensions[1].height = 24


def build_ready_reckoner_xlsx(data: dict) -> bytes:
    book = Workbook()
    readme = book.active
    readme.title = "HR Ready Reckoner"
    readme["A1"] = "HR DEPARTMENT | EMPLOYEE & CONSULTANT READY RECKONER"
    readme["A1"].font = Font(bold=True, size=14, color="0F766E")
    readme["A2"] = f"Year {data['year']} | Generated {data['generated_at'].replace('T', ' ')}"
    readme["A2"].font = Font(size=10, color="475569")
    notes = [
        ("Purpose", "Maintain one consolidated record for all employees and consultants."),
        ("Employee Master", "Employee and consultant details with CL, EL and RH entitlements for the selected year."),
        ("Leave Register", "All leave applications recorded in HRMS for the selected year, including approval status."),
        ("Leave Summary", "Entitlements and approved leave taken are totalled automatically; balance = entitled - taken."),
        ("Leave types", "CL = Casual Leave | EL = Earned Leave | RH = Restricted Holiday."),
        ("Leave rules", "Completed 1 year: CL 12, EL 18, RH 2. New employees: CL 1 day per completed month (max 3 continuous days), EL after 1 year, RH after 6 months. LOP is unlimited after paid leave balances are exhausted."),
        ("Important", "Values reflect the HRMS leave records and configured quotas at the time of export."),
    ]
    row = 4
    for label, text in notes:
        readme.cell(row=row, column=1, value=label).font = Font(bold=True, color="083344")
        readme.cell(row=row, column=2, value=text)
        row += 1
    readme.column_dimensions["A"].width = 24
    readme.column_dimensions["B"].width = 95

    master = book.create_sheet("Employee Master")
    _add_table(
        master,
        [
            "Staff ID", "Full Name", "Category", "Department", "Designation / Role",
            "Date of Joining", "Mobile No.", "Email ID", "Reporting To",
            "CL Entitlement", "EL Entitlement", "RH Entitlement", "Employment Status", "Remarks",
        ],
        [
            [
                row["staff_id"], row["full_name"], row["category"], row["department"], row["designation"],
                row["date_of_joining"], row["mobile"], row["email"], row["reporting_to"],
                row["cl_entitlement"], row["el_entitlement"], row["rh_entitlement"],
                row["employment_status"], row["remarks"],
            ]
            for row in data["employees"]
        ],
        [15, 28, 12, 20, 30, 14, 15, 26, 24, 13, 13, 13, 18, 18],
        date_cols=(6,),
    )

    register = book.create_sheet("Leave Register")
    _add_table(
        register,
        [
            "Entry No.", "Staff ID", "Name", "Category", "Department", "Leave Type",
            "From Date", "To Date", "No. of Days", "Reason / Notes", "Applied On",
            "Approval Status", "Approved By", "Reference / Remarks",
        ],
        [
            [
                row["entry_no"], row["staff_id"], row["name"], row["category"], row["department"],
                row["leave_type"], row["from_date"], row["to_date"], row["days"], row["reason"],
                row["applied_on"], row["approval_status"], row["approved_by"], row["reference"],
            ]
            for row in data["register"]
        ],
        [9, 15, 26, 12, 20, 12, 13, 13, 11, 32, 18, 17, 22, 30],
        date_cols=(7, 8),
        datetime_cols=(11,),
    )

    summary = book.create_sheet("Leave Summary")
    _add_table(
        summary,
        [
            "Staff ID", "Full Name", "Category", "Department",
            "CL Entitled", "CL Taken", "CL Balance",
            "EL Entitled", "EL Taken", "EL Balance",
            "RH Entitled", "RH Taken", "RH Balance", "Overall Status",
        ],
        [
            [
                row["staff_id"], row["full_name"], row["category"], row["department"],
                row["cl_entitled"], row["cl_taken"], row["cl_balance"],
                row["el_entitled"], row["el_taken"], row["el_balance"],
                row["rh_entitled"], row["rh_taken"], row["rh_balance"], row["overall_status"],
            ]
            for row in data["summary"]
        ],
        [15, 28, 12, 20, 12, 11, 11, 12, 11, 11, 12, 11, 11, 16],
    )

    output = BytesIO()
    book.save(output)
    return output.getvalue()
