from datetime import date, datetime, time
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# Auth ----------------------------------------------------------------------
class LoginRequest(BaseModel):
    username: str
    password: str
    remember: bool = False


class RefreshRequest(BaseModel):
    remember: bool = False


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict[str, Any]


# Access control ------------------------------------------------------------
class RoleBase(BaseModel):
    name: str
    description: Optional[str] = None
    permissions: list[str] = []


class RoleCreate(RoleBase):
    pass


class RoleUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    permissions: Optional[list[str]] = None


class RoleOut(ORMBase, RoleBase):
    id: int
    is_system: bool = False


class GroupBase(BaseModel):
    name: str
    description: Optional[str] = None
    role_ids: list[int] = []


class GroupCreate(GroupBase):
    pass


class GroupUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    role_ids: Optional[list[int]] = None


class GroupOut(ORMBase):
    id: int
    name: str
    description: Optional[str] = None
    role_ids: list[int] = []
    roles: list[RoleOut] = []


class UserBase(BaseModel):
    username: str
    email: Optional[str] = None
    full_name: Optional[str] = None
    is_active: bool = True
    employee_id: Optional[int] = None


class UserCreate(UserBase):
    password: str
    role_ids: list[int] = []
    group_ids: list[int] = []


class UserUpdate(BaseModel):
    email: Optional[str] = None
    full_name: Optional[str] = None
    is_active: Optional[bool] = None
    employee_id: Optional[int] = None
    password: Optional[str] = None


class UserAssign(BaseModel):
    role_ids: list[int] = []
    group_ids: list[int] = []


class UserOut(ORMBase):
    id: int
    username: str
    email: Optional[str] = None
    full_name: Optional[str] = None
    is_active: bool
    employee_id: Optional[int] = None
    last_login: Optional[datetime] = None
    roles: list[RoleOut] = []
    groups: list[GroupOut] = []
    effective_roles: list[RoleOut] = []
    permissions: list[str] = []
    is_admin: bool = False
    is_hr: bool = False


# Organisation --------------------------------------------------------------
class DepartmentBase(BaseModel):
    name: str
    code: Optional[str] = None
    head: Optional[str] = None


class DepartmentCreate(DepartmentBase):
    pass


class DepartmentOut(ORMBase, DepartmentBase):
    id: int


class LocationBase(BaseModel):
    name: str
    code: Optional[str] = None
    city: Optional[str] = None


class LocationCreate(LocationBase):
    pass


class LocationOut(ORMBase, LocationBase):
    id: int
    label: Optional[str] = None


class DesignationBase(BaseModel):
    name: str
    department_id: Optional[int] = None


class DesignationCreate(DesignationBase):
    pass


class DesignationOut(ORMBase, DesignationBase):
    id: int
    department_name: Optional[str] = None


class ShiftGroupBase(BaseModel):
    name: str
    code: Optional[str] = None
    description: Optional[str] = None
    is_active: bool = True


class ShiftGroupMemberOut(ORMBase):
    id: int
    employee_code: str
    full_name: str
    shift_name: Optional[str] = None


class ShiftGroupShiftOut(ORMBase):
    id: int
    name: str


class ShiftGroupCreate(ShiftGroupBase):
    shift_ids: list[int] = []
    employee_ids: list[int] = []
    designation_ids: list[int] = []


class ShiftGroupUpdate(BaseModel):
    name: Optional[str] = None
    code: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None
    shift_ids: Optional[list[int]] = None
    employee_ids: Optional[list[int]] = None
    designation_ids: Optional[list[int]] = None


class ShiftGroupOut(ORMBase, ShiftGroupBase):
    id: int
    shift_ids: list[int] = []
    employee_ids: list[int] = []
    designation_ids: list[int] = []
    shifts: list[ShiftGroupShiftOut] = []
    employees: list[ShiftGroupMemberOut] = []


class ShiftGroupEmployeeMapping(BaseModel):
    employee_ids: Optional[list[int]] = None
    designation_ids: Optional[list[int]] = None


class ShiftBase(BaseModel):
    name: str
    start_time: time = time(9, 0)
    end_time: time = time(18, 0)
    grace_minutes: int = 15
    early_out_grace_minutes: int = 0
    min_hours_for_full_day: float = 8.0
    half_day_hours: float = 4.0
    week_off_days: list[int] = [5]
    is_active: bool = True
    color: str = "#4f46e5"
    shift_type: str = "fixed"
    target_hours: Optional[float] = None
    break_minutes: int = 0
    rotation_group: Optional[str] = None
    shift_group_id: Optional[int] = None


class ShiftCreate(ShiftBase):
    pass


class ShiftUpdate(BaseModel):
    name: Optional[str] = None
    start_time: Optional[time] = None
    end_time: Optional[time] = None
    grace_minutes: Optional[int] = None
    early_out_grace_minutes: Optional[int] = None
    min_hours_for_full_day: Optional[float] = None
    half_day_hours: Optional[float] = None
    week_off_days: Optional[list[int]] = None
    is_active: Optional[bool] = None
    color: Optional[str] = None
    shift_type: Optional[str] = None
    target_hours: Optional[float] = None
    break_minutes: Optional[int] = None
    rotation_group: Optional[str] = None
    shift_group_id: Optional[int] = None


class ShiftOut(ORMBase, ShiftBase):
    id: int
    shift_group_name: Optional[str] = None


class LunchBreakConfigIn(BaseModel):
    enabled: Optional[bool] = None
    duration_minutes: Optional[int] = None
    sequence: Optional[list[str]] = None


class LunchBreakConfigOut(BaseModel):
    enabled: bool
    duration_minutes: int
    sequence: list[str]
    shifts: list[dict[str, Any]] = []


class EmployeeBase(BaseModel):
    employee_code: str
    first_name: str
    last_name: str = ""
    email: Optional[str] = None
    phone: Optional[str] = None
    alternate_phone: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    address: Optional[str] = None
    nominee_name: Optional[str] = None
    nominee_relationship: Optional[str] = None
    ctc: Optional[float] = None
    probation_months: Optional[int] = None
    confirmation_date: Optional[date] = None
    father_or_spouse_name: Optional[str] = None
    pan_number: Optional[str] = None
    aadhaar_number: Optional[str] = None
    pf_number: Optional[str] = None
    esi_number: Optional[str] = None
    uan: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account: Optional[str] = None
    bank_ifsc: Optional[str] = None
    date_of_joining: Optional[date] = None
    employment_type: str = "Permanent"
    contract_end_date: Optional[date] = None
    contract_leave_days: Optional[int] = None
    biometric_exempt: bool = False
    biometric_exempt_note: Optional[str] = None
    staff_category: str = "Employee"
    status: str = "active"
    device_user_id: Optional[str] = None
    department_id: Optional[int] = None
    designation_id: Optional[int] = None
    shift_id: Optional[int] = None
    shift_group_id: Optional[int] = None
    location_id: Optional[int] = None
    manager_id: Optional[int] = None


class EmployeeCreate(EmployeeBase):
    create_login: bool = False
    login_password: Optional[str] = None


class EmployeeUpdate(BaseModel):
    employee_code: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    alternate_phone: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    address: Optional[str] = None
    nominee_name: Optional[str] = None
    nominee_relationship: Optional[str] = None
    ctc: Optional[float] = None
    probation_months: Optional[int] = None
    confirmation_date: Optional[date] = None
    father_or_spouse_name: Optional[str] = None
    pan_number: Optional[str] = None
    aadhaar_number: Optional[str] = None
    pf_number: Optional[str] = None
    esi_number: Optional[str] = None
    uan: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account: Optional[str] = None
    bank_ifsc: Optional[str] = None
    date_of_joining: Optional[date] = None
    employment_type: Optional[str] = None
    contract_end_date: Optional[date] = None
    contract_leave_days: Optional[int] = None
    biometric_exempt: Optional[bool] = None
    biometric_exempt_note: Optional[str] = None
    staff_category: Optional[str] = None
    status: Optional[str] = None
    device_user_id: Optional[str] = None
    department_id: Optional[int] = None
    designation_id: Optional[int] = None
    shift_id: Optional[int] = None
    shift_group_id: Optional[int] = None
    location_id: Optional[int] = None
    manager_id: Optional[int] = None


class EmployeeDocumentOut(BaseModel):
    id: int
    employee_id: int
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    category: str
    category_label: Optional[str] = None
    original_filename: str
    content_type: Optional[str] = None
    size_bytes: int = 0
    uploaded_by: Optional[int] = None
    uploaded_by_name: Optional[str] = None
    uploaded_at: Optional[datetime] = None


class CircularNoticeOut(BaseModel):
    id: int
    title: str
    audience: str
    audience_label: Optional[str] = None
    employee_id: Optional[int] = None
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    original_filename: str
    content_type: Optional[str] = None
    size_bytes: int = 0
    issued_date: Optional[date] = None
    is_active: bool = True
    uploaded_by: Optional[int] = None
    uploaded_by_name: Optional[str] = None
    created_at: Optional[datetime] = None
    viewed_count: int = 0
    target_count: int = 0
    viewed_by_me: bool = False
    viewed_at: Optional[datetime] = None
    download_url: Optional[str] = None


class EmployeeSelfUpdate(BaseModel):
    """Fields an employee is allowed to change from the self-service portal.

    Deliberately excludes employee_code, username, status, device UID,
    department, designation, shift and manager.
    """
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    alternate_phone: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    address: Optional[str] = None
    nominee_name: Optional[str] = None
    nominee_relationship: Optional[str] = None


class OnboardingRequest(ChangePasswordRequest):
    first_name: str
    last_name: str = ""
    email: Optional[str] = None
    phone: Optional[str] = None
    alternate_phone: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    address: Optional[str] = None

    @field_validator("date_of_birth", mode="before")
    @classmethod
    def blank_date_is_missing(cls, value):
        return None if value == "" else value


class EmployeeOut(ORMBase, EmployeeBase):
    id: int
    full_name: str
    department_name: Optional[str] = None
    designation_name: Optional[str] = None
    shift_name: Optional[str] = None
    shift_group_name: Optional[str] = None
    created_at: Optional[datetime] = None


class EmployeeListOut(BaseModel):
    items: list[EmployeeOut]
    total: int


# Devices / punches ---------------------------------------------------------
class DeviceOut(ORMBase):
    id: int
    name: str
    ip_address: str
    port: int
    is_active: bool
    mode: str
    last_sync_at: Optional[datetime] = None
    last_error: Optional[str] = None


class DeviceUpdate(BaseModel):
    name: Optional[str] = None
    ip_address: Optional[str] = None
    port: Optional[int] = None
    is_active: Optional[bool] = None
    mode: Optional[str] = None


class SyncJobOut(ORMBase):
    id: int
    device_id: int
    status: str
    phase: str
    total: int = 0
    processed: int = 0
    new_punches: int = 0
    new_employees: int = 0
    full_history: bool = False
    message: Optional[str] = None
    logs: list[dict] = []
    started_at: datetime
    finished_at: Optional[datetime] = None


class PunchOut(ORMBase):
    id: int
    employee_id: Optional[int] = None
    employee_name: Optional[str] = None
    device_user_id: Optional[str] = None
    punch_time: datetime
    punch_type: str
    raw_code: Optional[int] = None
    source: str


class PunchCreate(BaseModel):
    employee_id: int
    punch_time: datetime
    punch_type: str = "in"
    source: str = "manual"


class PunchListOut(BaseModel):
    items: list[PunchOut]
    total: int


class AttendanceOut(ORMBase):
    id: int
    employee_id: int
    employee_name: Optional[str] = None
    employee_code: Optional[str] = None
    designation_name: Optional[str] = None
    record_date: date
    shift_name: Optional[str] = None
    check_in: Optional[datetime] = None
    check_out: Optional[datetime] = None
    lunch_in: Optional[datetime] = None
    lunch_out: Optional[datetime] = None
    total_hours: float
    overtime_hours: float
    late_minutes: int
    early_departure_minutes: int
    status: str
    remarks: Optional[str] = None
    source: str


class AttendanceListOut(BaseModel):
    items: list[AttendanceOut]
    total: int


# Leaves --------------------------------------------------------------------
class LeaveTypeBase(BaseModel):
    name: str
    code: Optional[str] = None
    is_active: bool = True
    is_paid: bool = True
    max_days_per_year: int = 12
    color: str = "#0ea5e9"


class LeaveTypeCreate(LeaveTypeBase):
    pass


class LeaveTypeOut(ORMBase, LeaveTypeBase):
    id: int


class LeaveRequestBase(BaseModel):
    employee_id: int
    leave_type_id: int
    from_date: date
    to_date: date
    reason: Optional[str] = None
    is_full_day: bool = True
    restricted_holiday_id: Optional[int] = None


class LeaveRequestCreate(LeaveRequestBase):
    pass


class LeaveRequestOut(ORMBase, LeaveRequestBase):
    id: int
    status: str
    created_at: Optional[datetime] = None
    employee_name: Optional[str] = None
    employee_code: Optional[str] = None
    leave_type_name: Optional[str] = None
    leave_type_code: Optional[str] = None
    days: Optional[int] = None
    manager_approved_by: Optional[int] = None
    manager_approved_at: Optional[datetime] = None
    hr_verified_by: Optional[int] = None
    hr_verified_at: Optional[datetime] = None
    verification_notes: Optional[str] = None
    final_approved_by: Optional[int] = None
    final_approved_at: Optional[datetime] = None
    final_decided_by: Optional[int] = None
    final_decided_at: Optional[datetime] = None
    rejected_by: Optional[int] = None
    reject_reason: Optional[str] = None
    decided_at: Optional[datetime] = None


class LeaveAction(BaseModel):
    status: str  # approved / rejected (legacy compatibility)


class LeaveRejectIn(BaseModel):
    reason: str


class LeaveVerifyIn(BaseModel):
    notes: Optional[str] = None


class LeaveQuotaIn(BaseModel):
    employee_id: Optional[int] = None
    leave_type_id: int
    year: int
    days: float


class LeaveQuotaOut(ORMBase):
    id: int
    scope: str
    scope_value: str
    employee_id: Optional[int] = None
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    leave_type_id: int
    leave_type_name: Optional[str] = None
    leave_type_code: Optional[str] = None
    year: int
    days: float
    updated_at: Optional[datetime] = None


class LeaveBalanceOut(BaseModel):
    employee_id: int
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    year: int
    leave_type_id: int
    leave_type_name: Optional[str] = None
    leave_type_code: Optional[str] = None
    is_paid: bool = True
    quota: float
    used: float
    pending: float
    remaining: float
    source: str = "default"
    unlimited: bool = False


class ContractPolicyUpdate(BaseModel):
    employment_type: Optional[str] = None
    contract_end_date: Optional[date] = None
    contract_leave_days: Optional[int] = Field(default=None, ge=0, le=365)
    biometric_exempt: Optional[bool] = None
    biometric_exempt_note: Optional[str] = None


class RestrictedHolidayIn(BaseModel):
    year: int
    holiday_date: date
    name: str
    reason: Optional[str] = None
    is_active: bool = True


class RestrictedHolidayOut(ORMBase):
    id: int
    year: int
    holiday_date: date
    name: str
    reason: Optional[str] = None
    is_active: bool = True


class HolidayCreate(BaseModel):
    holiday_date: date
    name: str


class HolidayOut(ORMBase):
    id: int
    holiday_date: date
    name: str


class HolidayListItem(BaseModel):
    """One row of the combined RH / regular holiday list."""
    id: str
    holiday_date: date
    name: str
    type: str
    year: Optional[int] = None
    reason: Optional[str] = None


# Payroll -------------------------------------------------------------------
class PayrollPeriodBase(BaseModel):
    name: str
    month: int
    year: int
    start_date: date
    end_date: date


class PayrollPeriodCreate(PayrollPeriodBase):
    pass


class PayrollPeriodUpdate(BaseModel):
    status: str


class PayrollPeriodOut(ORMBase, PayrollPeriodBase):
    id: int
    status: str


class SalaryStructureBase(BaseModel):
    employee_id: int
    effective_from: Optional[date] = None
    basic: float = 0
    da: float = 0
    hra: float = 0
    conveyance: float = 0
    medical_allowance: float = 0
    special_allowance: float = 0
    other_earnings: list[dict] = []
    provident_fund: float = 0
    esi: float = 0
    professional_tax: float = 0
    income_tax: float = 0
    tds_percentage: float = 0
    is_professional_fee: bool = False
    professional_charges: float = 0
    other_deductions: list[dict] = []


class SalaryStructureCreate(SalaryStructureBase):
    pass


class SalaryStructureUpdate(BaseModel):
    effective_from: Optional[date] = None
    basic: Optional[float] = None
    da: Optional[float] = None
    hra: Optional[float] = None
    conveyance: Optional[float] = None
    medical_allowance: Optional[float] = None
    special_allowance: Optional[float] = None
    other_earnings: Optional[list[dict]] = None
    provident_fund: Optional[float] = None
    esi: Optional[float] = None
    professional_tax: Optional[float] = None
    income_tax: Optional[float] = None
    tds_percentage: Optional[float] = None
    is_professional_fee: Optional[bool] = None
    professional_charges: Optional[float] = None
    other_deductions: Optional[list[dict]] = None


class SalaryStructureOut(ORMBase, SalaryStructureBase):
    id: int
    employee_name: Optional[str] = None
    employee_code: Optional[str] = None


class ProcessPayrollRequest(BaseModel):
    period_id: int
    include_unapproved_leave: bool = False
    # device = live employees imported from the biometric device (DEV-*)
    # all    = every active employee (including seeded demo records)
    scope: str = "device"
    replace_existing: bool = True
    # When true, process only employees that have a salary structure and report skipped ones.
    skip_missing: bool = False


class RecomputePayrollRequest(BaseModel):
    period_id: int


class SalaryAdvanceCreate(BaseModel):
    employee_id: int
    title: str = "Salary Advance"
    principal_amount: float = 0
    monthly_installment: Optional[float] = None
    opening_recovered: float = 0
    start_date: Optional[date] = None
    notes: Optional[str] = None


class SalaryAdvanceUpdate(BaseModel):
    title: Optional[str] = None
    principal_amount: Optional[float] = None
    monthly_installment: Optional[float] = None
    opening_recovered: Optional[float] = None
    start_date: Optional[date] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None


class SalaryAdvanceOut(ORMBase):
    id: int
    employee_id: int
    employee_name: Optional[str] = None
    employee_code: Optional[str] = None
    title: str
    principal_amount: float
    monthly_installment: float
    opening_recovered: float = 0
    payroll_recovered: float = 0
    start_date: Optional[date] = None
    notes: Optional[str] = None
    is_active: bool
    repaid_amount: float = 0
    outstanding_amount: float = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SoftwareUpdateApplyRequest(BaseModel):
    version: str


class TlsCertificateRequest(BaseModel):
    domain: str
    email: str
    staging: bool = False
    challenge: str = "http"


class PayslipDownloadRequest(BaseModel):
    # Empty means "all periods available to this user".
    period_ids: list[int] = []
    include_demo: bool = False


class PayslipOut(ORMBase):
    id: int
    employee_id: int
    employee_name: Optional[str] = None
    employee_code: Optional[str] = None
    period_id: int
    period_name: Optional[str] = None
    period_month: Optional[int] = None
    period_year: Optional[int] = None
    total_days: int
    working_days: int
    days_present: float
    paid_days: float
    net_days_paid: float = 0
    lop_days: float = 0
    lop_amount: float = 0
    basic: float
    da: float
    hra: float
    conveyance: float
    medical_allowance: float
    special_allowance: float
    allowances: float
    professional_charges: float = 0
    gross_salary: float
    provident_fund: float
    esi: float
    professional_tax: float
    income_tax: float
    other_deductions: float
    advance_deduction: float = 0
    total_deductions: float
    net_salary: float
    status: str
    generated_at: Optional[datetime] = None


# Letters --------------------------------------------------------------------
class LetterTemplateBase(BaseModel):
    name: str
    letter_type: str
    body: str
    is_active: bool = True


class LetterTemplateCreate(LetterTemplateBase):
    pass


class LetterTemplateUpdate(BaseModel):
    name: Optional[str] = None
    body: Optional[str] = None
    is_active: Optional[bool] = None


class LetterTemplateOut(ORMBase, LetterTemplateBase):
    id: int
    version: int
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class LetterCreate(BaseModel):
    letter_type: str
    template_id: int
    employee_id: Optional[int] = None
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    candidate_phone: Optional[str] = None
    candidate_address: Optional[str] = None
    designation: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    ctc: Optional[float] = None
    probation_months: Optional[int] = None
    joining_date: Optional[date] = None
    offer_valid_until: Optional[date] = None
    letter_number: Optional[str] = None
    issue_date: Optional[date] = None

    @field_validator("joining_date", "offer_valid_until", "issue_date", mode="before")
    @classmethod
    def blank_date_is_missing(cls, value):
        return None if value == "" else value


class LetterOut(ORMBase):
    id: int
    letter_type: str
    template_id: Optional[int] = None
    template_version: Optional[int] = None
    employee_id: Optional[int] = None
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    designation: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    ctc: Optional[float] = None
    probation_months: Optional[int] = None
    joining_date: Optional[date] = None
    letter_number: Optional[str] = None
    issue_date: Optional[date] = None
    status: str
    pdf_filename: Optional[str] = None
    created_at: Optional[datetime] = None
    approved_at: Optional[datetime] = None
    generated_at: Optional[datetime] = None


class LetterSettings(BaseModel):
    company_name: str = ""
    company_address: str = ""
    signatory_name: str = ""
    signatory_designation: str = ""


# Appraisals -----------------------------------------------------------------
class AppraisalCycleCreate(BaseModel):
    name: str = ""
    from_date: date
    to_date: date


class AppraisalCycleUpdate(BaseModel):
    name: Optional[str] = None
    from_date: Optional[date] = None
    to_date: Optional[date] = None


class AppraisalCycleOut(ORMBase):
    id: int
    name: str
    from_date: date
    to_date: date
    status: str
    year: Optional[int] = None
    total: int = 0
    pending_self: int = 0
    pending_manager: int = 0
    pending_hr: int = 0
    finalized: int = 0
    window_open: bool = False
    created_at: Optional[datetime] = None


class AppraisalSelfSubmit(BaseModel):
    self_rating: float = Field(ge=1, le=5)
    self_summary: str = ""


class AppraisalManagerSubmit(BaseModel):
    manager_rating: float = Field(ge=1, le=5)
    manager_summary: str = ""


class AppraisalFinalize(BaseModel):
    hr_rating: float = Field(ge=1, le=5)
    hr_summary: str = ""
    recommended_increment_pct: Optional[float] = Field(default=None, ge=0, le=100)
    revised_designation: Optional[str] = None
    effective_date: Optional[date] = None


class AppraisalOut(ORMBase):
    id: int
    employee_id: int
    cycle_id: int
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    designation: Optional[str] = None
    department: Optional[str] = None
    manager_id: Optional[int] = None
    manager_name: Optional[str] = None
    cycle_name: Optional[str] = None
    cycle_from_date: Optional[date] = None
    cycle_to_date: Optional[date] = None
    cycle_status: Optional[str] = None
    self_rating: Optional[float] = None
    self_summary: Optional[str] = None
    manager_rating: Optional[float] = None
    manager_summary: Optional[str] = None
    hr_rating: Optional[float] = None
    hr_summary: Optional[str] = None
    status: str
    recommended_increment_pct: Optional[float] = None
    revised_designation: Optional[str] = None
    effective_date: Optional[date] = None
    pdf_filename: Optional[str] = None
    submitted_at: Optional[datetime] = None
    manager_submitted_at: Optional[datetime] = None
    finalized_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


# Audit ----------------------------------------------------------------------
class AuditLogOut(BaseModel):
    id: int
    user_id: Optional[int] = None
    username: Optional[str] = None
    full_name: Optional[str] = None
    action: str
    entity: Optional[str] = None
    entity_id: Optional[int] = None
    details: Optional[dict[str, Any]] = None
    created_at: Optional[datetime] = None
