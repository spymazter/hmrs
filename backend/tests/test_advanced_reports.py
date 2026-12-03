import json
from datetime import date, datetime, time, timedelta

from conftest import sample_db
from openpyxl import load_workbook
from io import BytesIO

from app.models import Employee, PunchLog
from app.services.advanced_reports import REPORT_MAP, build_report, report_metadata
from app.services.attendance_engine import EngineFilters
from app.services.report_formatters import (
    to_csv_bytes, to_json_bytes, to_pdf_bytes, to_xlsx_bytes,
)

START = date(2026, 10, 5)
END = date(2026, 10, 11)


def _payload(db, report_id):
    return build_report(db, report_id, START, END, EngineFilters())


def test_all_nineteen_reports_are_registered():
    assert len(REPORT_MAP) == 19
    assert len(report_metadata()) == 19
    advanced = [r for r in report_metadata() if r["category"] == "Attendance Advanced reports"]
    assert [r["name"] for r in advanced] == [
        "Late punch", "Late arrivals", "Early departure", "Missed Punches", "Lunch Break",
    ]


def test_every_report_builder_runs_on_sample_data():
    engine, Session = sample_db()
    db = Session()
    try:
        for report_id in REPORT_MAP:
            payload = _payload(db, report_id)
            assert payload["id"] == report_id
            assert isinstance(payload["rows"], list)
            assert payload["columns"]
            assert payload["summary"]["rows"] == len(payload["rows"])
    finally:
        db.close()


def test_monthly_payroll_summary_totals():
    engine, Session = sample_db()
    db = Session()
    try:
        payload = _payload(db, "monthly_payroll_summary")
        ash = next(r for r in payload["rows"] if r["employee_code"] == "SMP001")
        assert ash["present_days"] >= 5
        assert ash["holiday_ot_hours"] > 0
        assert ash["final_payable_days"] > 0
    finally:
        db.close()


def test_custom_monthly_summary_uses_vendor_columns_and_pairs():
    _, Session = sample_db()
    db = Session()
    try:
        payload = _payload(db, "custom_monthly_summary")
        assert [column["label"] for column in payload["columns"]] == [
            "Employee Code", "Name", "Department", "LogDate",
            "logTime", "Out Date", "Out Time",
        ]
        assert payload["layout"] == "monthly_punch_summary"

        names = [row["employee_name"] for row in payload["rows"]]
        assert names == sorted(names, key=str.casefold)

        asha = [row for row in payload["rows"] if row["employee_name"] == "Asha Sample"]
        assert asha[0]["employee_code"] == 101
        assert asha[0]["log_date"] == "2026-10-05"
        assert asha[0]["log_time"] == "09:00 AM"
        assert asha[0]["out_date"] == "2026-10-05"
        assert asha[0]["out_time"] == "06:00 PM"

        oct_six = [row for row in asha if row["log_date"] == "2026-10-06"]
        assert [(row["log_time"], row["out_time"]) for row in oct_six] == [
            ("09:00 AM", "01:00 PM"), ("02:00 PM", "06:00 PM"),
        ]

        missing = [row for row in payload["rows"] if row["out_date"] == "-"]
        assert missing
        assert all(row["out_time"] == "-" for row in missing)
        assert payload["summary"]["missing_out"] == len(missing)
        assert payload["summary"]["employees"] >= 6
    finally:
        db.close()


def test_custom_monthly_summary_xlsx_matches_reference_layout():
    _, Session = sample_db()
    db = Session()
    try:
        payload = _payload(db, "custom_monthly_summary")
        workbook = load_workbook(BytesIO(to_xlsx_bytes(payload)))
        assert workbook.sheetnames == ["Monthly Summary"]

        sheet = workbook["Monthly Summary"]
        assert [cell.value for cell in sheet[1]] == [
            "Employee Code", "Name", "Department", "LogDate",
            "logTime", "Out Date", "Out Time",
        ]
        assert sheet["D3"].value.date() == date(2026, 10, 5)
        assert sheet["D3"].number_format == "d-mmm-yy"
        assert sheet["E3"].value == time(9, 0)
        assert sheet["E3"].number_format == "h:mm:ss AM/PM"
        assert sheet["A4"].value in (None, "")
        assert sheet["A1"].font.name == "Tahoma"
        assert sheet["A1"].font.bold is True

        employees = {row["employee_code"] for row in payload["rows"]}
        assert sheet.max_row == len(payload["rows"]) + 1 + len(employees)
    finally:
        db.close()


def test_custom_monthly_summary_excludes_demo_emp_accounts():
    _, Session = sample_db()
    db = Session()
    try:
        demo = Employee(
            employee_code="EMP999", first_name="Demo", last_name="User",
            device_user_id="9999", status="active",
            date_of_joining=date(2026, 1, 1),
        )
        db.add(demo)
        db.flush()
        db.add(PunchLog(
            employee_id=demo.id, device_user_id="9999",
            punch_time=datetime(2026, 10, 5, 9, 0), punch_type="in",
            source="device", raw_code=0,
        ))
        db.add(PunchLog(
            employee_id=demo.id, device_user_id="9999",
            punch_time=datetime(2026, 10, 5, 18, 0), punch_type="out",
            source="device", raw_code=1,
        ))
        db.commit()

        payload = _payload(db, "custom_monthly_summary")
        codes = {row["employee_code"] for row in payload["rows"]}
        names = {row["employee_name"] for row in payload["rows"]}
        assert 9999 not in codes
        assert "EMP999" not in codes
        assert "Demo User" not in names
    finally:
        db.close()


def test_muster_roll_has_day_columns_and_codes():
    engine, Session = sample_db()
    db = Session()
    try:
        payload = _payload(db, "muster_roll")
        keys = [column["key"] for column in payload["columns"]]
        assert "day_05" in keys and "day_11" in keys
        ash = next(r for r in payload["rows"] if r["employee_code"] == "SMP001")
        assert ash["day_05"] == "P"
        legend = payload["legend"]
        assert legend["P"] == "Present - full day"
        assert "Half day" in legend["HD"]
        assert "Missed punch" in legend["MIS"]
        assert legend["A"] == "Absent"
        assert legend["WO"] == "Weekly off"
    finally:
        db.close()


def test_muster_roll_lists_employees_who_joined_after_period():
    _, Session = sample_db()
    db = Session()
    try:
        db.add(Employee(
            employee_code="SMP100", first_name="Later", last_name="Joiner",
            status="active", date_of_joining=END + timedelta(days=1),
        ))
        db.commit()

        payload = build_report(db, "muster_roll", START, END, EngineFilters())
        codes = [r["employee_code"] for r in payload["rows"]]
        assert "SMP100" in codes
        assert len(codes) == 10

        joiner = next(r for r in payload["rows"] if r["employee_code"] == "SMP100")
        keys = [column["key"] for column in payload["columns"]]
        assert "joined_on" in keys
        assert joiner["joined_on"] == (END + timedelta(days=1)).isoformat()
        assert all(joiner[f"day_{day.day:02d}"] == "—" for day in (START, END))
        assert joiner["present"] == joiner["absent"] == 0

        # Existing employees keep their calculated statuses.
        ash = next(r for r in payload["rows"] if r["employee_code"] == "SMP001")
        assert ash["day_05"] == "P"
    finally:
        db.close()


def test_exception_reports_detect_cases():
    engine, Session = sample_db()
    db = Session()
    try:
        late = _payload(db, "late_early")
        assert any(r["employee_code"] == "SMP005" for r in late["rows"])

        continuous = _payload(db, "continuous_absence")
        assert any(r["employee_code"] == "SMP006" and r["consecutive_days"] >= 3 for r in continuous["rows"])

        deviations = _payload(db, "shift_deviation")
        assert any(r["employee_code"] == "SMP005" for r in deviations["rows"])
    finally:
        db.close()


def test_attendance_advanced_reports():
    _, Session = sample_db()
    db = Session()
    try:
        late_punch = _payload(db, "att_late_punch")
        assert all(r["delay_minutes"] > 0 for r in late_punch["rows"])
        assert "over_grace" in late_punch["summary"]

        late = _payload(db, "att_late_arrivals")
        assert all(r["late_minutes"] > 0 for r in late["rows"])
        assert any(r["employee_code"] == "SMP005" for r in late["rows"])

        early = _payload(db, "att_early_departure")
        assert all(r["early_minutes"] > 0 for r in early["rows"])

        missed = _payload(db, "att_missed_punches")
        assert all(r["punch_count"] > 0 and r["pair_count"] == 0 for r in missed["rows"])

        lunch = _payload(db, "att_lunch_break")
        assert any(r["employee_code"] == "SMP001" for r in lunch["rows"])
        asha = next(r for r in lunch["rows"] if r["employee_code"] == "SMP001")
        assert asha["lunch_out"] == "13:00"
        assert asha["lunch_in"] == "14:00"
        assert asha["actual_minutes"] == 60
        assert asha["flag"] == "As configured"
    finally:
        db.close()


def test_raw_log_and_audit_reports():
    engine, Session = sample_db()
    db = Session()
    try:
        raw = _payload(db, "raw_punch_log")
        assert raw["rows"]
        assert raw["rows"][0]["punch_direction"] in ("IN", "OUT")
        assert "verification_mode" in raw["columns"][0] or any(
            c["key"] == "verification_mode" for c in raw["columns"]
        )

        audit = _payload(db, "regularization_audit")
        assert any(r["employee_code"] == "SMP003" for r in audit["rows"])
    finally:
        db.close()


def test_all_export_formats():
    engine, Session = sample_db()
    db = Session()
    try:
        payload = _payload(db, "daily_detailed")

        csv_bytes = to_csv_bytes(payload)
        assert csv_bytes.decode("utf-8-sig").startswith("Date,Emp code")

        json_bytes = to_json_bytes(payload)
        parsed = json.loads(json_bytes)
        assert parsed["id"] == "daily_detailed"

        xlsx_bytes = to_xlsx_bytes(payload)
        workbook = load_workbook(BytesIO(xlsx_bytes))
        assert "Report" in workbook.sheetnames
        assert "Summary" in workbook.sheetnames
        assert "Parameters" in workbook.sheetnames
        assert workbook["Report"].freeze_panes == "B2"

        pdf_bytes = to_pdf_bytes(payload)
        assert pdf_bytes.startswith(b"%PDF")
    finally:
        db.close()


def test_muster_roll_legend_appears_in_exports():
    _, Session = sample_db()
    db = Session()
    try:
        payload = _payload(db, "muster_roll")

        csv_text = to_csv_bytes(payload).decode("utf-8-sig")
        assert "LEGEND" in csv_text
        assert "Missed punch" in csv_text

        workbook = load_workbook(BytesIO(to_xlsx_bytes(payload)))
        values = [cell.value for row in workbook["Report"].iter_rows() for cell in row]
        assert "LEGEND" in values
        assert "Weekly off" in values

        assert to_json_bytes(payload).find(b'"legend"') >= 0
        assert to_pdf_bytes(payload).startswith(b"%PDF")
    finally:
        db.close()


def test_filters_apply_to_report():
    engine, Session = sample_db()
    db = Session()
    try:
        payload = build_report(
            db, "daily_basic", START, END,
            EngineFilters(employee_code="SMP001"),
        )
        assert payload["rows"]
        assert {row["employee_code"] for row in payload["rows"]} == {"SMP001"}
        assert payload["params"]
    finally:
        db.close()


def test_filters_apply_to_report_by_employee_name():
    _, Session = sample_db()
    db = Session()
    try:
        payload = build_report(
            db, "daily_basic", START, END,
            EngineFilters(employee_name="asha"),
        )
        assert payload["rows"]
        assert {row["employee_name"] for row in payload["rows"]} == {"Asha Sample"}
        assert "Employee name: asha" in payload["params"]

        # Name matching is case-insensitive and combines with employee code.
        combined = build_report(
            db, "daily_basic", START, END,
            EngineFilters(employee_code="SMP001", employee_name="ravi"),
        )
        assert combined["rows"] == []
    finally:
        db.close()
