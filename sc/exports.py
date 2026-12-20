import csv
import re
from html import escape
from io import BytesIO

from django.http import HttpResponse


HEADERS = (
    "Treatment plant",
    "Week beginning",
    "Week ending",
    "Shift",
    "Time in hours",
    "Public holiday",
    "Week days",
    "Saturday and Sunday",
    "Supervisor",
    "Annual leave / off duty",
)


def export_duty_roster(documents, month_label, file_format):
    rows = list(_table_rows(documents))
    safe_period = re.sub(r"[^A-Za-z0-9]+", "_", month_label).strip("_").lower()
    filename = f"duty_roster_{safe_period or 'schedule'}"
    if file_format == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(HEADERS)
        writer.writerows(rows)
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
        return response
    if file_format == "xlsx":
        return _export_xlsx(rows, filename)
    if file_format == "pdf":
        return _export_pdf(rows, filename, month_label)
    if file_format == "docx":
        return _export_docx(rows, filename, month_label)
    return HttpResponse("Unsupported export format.", status=400)


ASSIGNMENT_HEADERS = (
    "Assignment ID",
    "Duty date",
    "Staff member",
    "Section",
    "Treatment plant",
    "Shift",
    "Shift hours",
    "Day type",
    "Attendance status",
    "Supervisor",
    "Temporary supervisor",
    "Temporary supervision period",
    "Handover to",
    "Reassigned from",
    "Reassigned at",
    "Duty roster",
    "Remarks",
)


def export_shift_assignments(
    assignments,
    month_label,
    file_format,
    *,
    requirements=(),
    roster_assignments=None,
    holiday_dates=(),
    year=None,
    month=None,
):
    assignments = list(assignments)
    rows = [_assignment_export_row(item) for item in assignments]
    safe_period = re.sub(r"[^A-Za-z0-9]+", "_", month_label).strip("_").lower()
    export_kind = "duty_roster" if file_format in {"pdf", "docx"} else "shift_assignments"
    filename = f"{export_kind}_{safe_period or 'schedule'}"
    if file_format == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(ASSIGNMENT_HEADERS)
        writer.writerows(rows)
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
        return response
    if file_format == "xlsx":
        return _export_assignments_xlsx(rows, filename)
    if file_format == "pdf":
        return _export_assignments_pdf(
            assignments,
            filename,
            month_label,
            requirements=requirements,
            roster_assignments=roster_assignments,
            holiday_dates=holiday_dates,
            year=year,
            month=month,
        )
    if file_format == "docx":
        return _export_assignments_docx(
            assignments,
            filename,
            month_label,
            requirements=requirements,
            roster_assignments=roster_assignments,
            holiday_dates=holiday_dates,
            year=year,
            month=month,
        )
    return HttpResponse("Unsupported export format.", status=400)


def _assignment_export_row(item):
    person = lambda user: (user.get_full_name() or user.get_username()) if user else "—"
    start = item.shift.start_time.strftime("%H:%M") if item.shift.start_time else "—"
    end = item.shift.end_time.strftime("%H:%M") if item.shift.end_time else "—"
    temporary_period = "—"
    if item.temp_supervisor_start or item.temp_supervisor_end:
        temporary_period = " – ".join(
            value.strftime("%Y-%m-%d %H:%M") if value else "—"
            for value in (item.temp_supervisor_start, item.temp_supervisor_end)
        )
    reassigned_from = "—"
    if item.reassigned_from_id:
        source = item.reassigned_from
        reassigned_from = f"#{source.pk} · {person(source.staff)} · {source.date:%Y-%m-%d}"
    return (
        item.pk,
        item.date.isoformat() if item.date else "—",
        person(item.staff),
        item.staff.section.name if item.staff.section_id else "—",
        item.shift.treatment_plant.name,
        item.shift.name,
        f"{start}–{end}",
        item.get_day_type_display(),
        item.get_attendance_status_display(),
        person(item.supervisor),
        person(item.temp_supervisor),
        temporary_period,
        person(item.handover_to),
        reassigned_from,
        item.reassigned_at.strftime("%Y-%m-%d %H:%M") if item.reassigned_at else "—",
        f"{item.duty_roster.month}/{item.duty_roster.year}",
        item.remarks or "—",
    )


def _build_roster_report(
    assignments,
    *,
    requirements=(),
    roster_assignments=None,
    holiday_dates=(),
    year=None,
    month=None,
):
    from collections import defaultdict
    from calendar import monthrange
    from datetime import date, timedelta

    from django.contrib.auth import get_user_model
    from django.db.models import F

    from CompanyInfo.models import CompanyInfo
    from sc.models import (
        AnnualLeave,
        MonthlyDutyRoster,
        PublicHoliday,
        is_user_incharge,
    )

    assignments = list(assignments)
    roster_assignments = list(roster_assignments if roster_assignments is not None else assignments)
    requirements = list(requirements)
    year = year or next((item.date.year for item in assignments if item.date), date.today().year)
    month = month or next((item.date.month for item in assignments if item.date), date.today().month)
    month_start = date(year, month, 1)
    month_end = date(year, month, monthrange(year, month)[1])
    weeks = MonthlyDutyRoster.get_weeks_in_month(year, month)
    week_for_date = {
        day: (week_start, week_end)
        for week_start, week_end in weeks
        for day in (week_start + timedelta(days=offset) for offset in range((week_end - week_start).days + 1))
    }

    scopes = {}

    def include_scope(plant, section, shift=None):
        if not plant or not section:
            return
        key = (plant.pk, section.pk)
        scope = scopes.setdefault(key, {"plant": plant, "section": section, "shifts": {}})
        if shift:
            scope["shifts"][shift.pk] = shift

    for requirement in requirements:
        include_scope(requirement.shift.treatment_plant, requirement.section, requirement.shift)
    for assignment in [*assignments, *roster_assignments]:
        include_scope(assignment.shift.treatment_plant, assignment.staff.section, assignment.shift)

    company_name = "NCWSCwaterLAB"
    logo_bytes = None
    try:
        company = CompanyInfo.get_solo()
        if company:
            company_name = company.name or company_name
            if company.logo:
                try:
                    with company.logo.open("rb") as logo_file:
                        logo_bytes = logo_file.read()
                except (OSError, ValueError):
                    logo_bytes = None
    except Exception:
        pass

    holiday_dates = set(holiday_dates or ())
    holiday_names = {}
    for holiday in PublicHoliday.objects.filter(date__range=(month_start, month_end)):
        holiday_dates.add(holiday.date)
        holiday_names[holiday.date] = holiday.name

    assignment_groups = defaultdict(lambda: defaultdict(set))
    supervisor_names = defaultdict(set)
    rostered_by_scope_date = defaultdict(set)
    for assignment in roster_assignments:
        if not assignment.date or not assignment.staff_id or not assignment.staff.section_id:
            continue
        scope_key = (assignment.shift.treatment_plant_id, assignment.staff.section_id)
        rostered_by_scope_date[(*scope_key, assignment.date)].add(assignment.staff_id)

    for assignment in assignments:
        if not assignment.date or not assignment.staff.section_id:
            continue
        scope_key = (assignment.shift.treatment_plant_id, assignment.staff.section_id)
        week = week_for_date.get(assignment.date)
        if not week:
            continue
        week_start = week[0]
        group_key = (*scope_key, assignment.shift_id, week_start)
        if assignment.date in holiday_dates or assignment.day_type == "holiday":
            category = "holiday"
        elif assignment.date.weekday() >= 5:
            category = "weekend"
        else:
            category = "weekday"
        assignment_groups[group_key][category].add(_report_person_name(assignment.staff))
        if assignment.supervisor_id:
            supervisor_names[group_key].add(_report_person_name(assignment.supervisor))

    plant_ids = {plant_id for plant_id, _section_id in scopes}
    section_ids = {section_id for _plant_id, section_id in scopes}
    weekly_supervisors = {}
    leave_by_scope_week = defaultdict(set)
    scope_users = defaultdict(list)
    if plant_ids and section_ids:
        User = get_user_model()
        for user in User.objects.filter(
            is_active=True,
            assigned_treatment_plant_id__in=plant_ids,
            section_id__in=section_ids,
        ).prefetch_related("groups").order_by("last_name", "first_name", "username"):
            scope_key = (user.assigned_treatment_plant_id, user.section_id)
            if scope_key in scopes and not is_user_incharge(user, section_id=user.section_id):
                scope_users[scope_key].append(user)

        for leave in AnnualLeave.objects.filter(
            treatment_plant_id__in=plant_ids,
            staff__section_id__in=section_ids,
            status__in=AnnualLeave.EXEMPT_FROM_ROUTINE_STATUSES,
            start_date__lte=month_end,
            end_date__gte=month_start,
            staff__assigned_treatment_plant_id=F("treatment_plant_id"),
        ).select_related("staff", "treatment_plant").order_by("staff__last_name", "staff__first_name", "start_date"):
            scope_key = (leave.treatment_plant_id, leave.staff.section_id)
            if scope_key not in scopes:
                continue
            for week_start, week_end in weeks:
                if leave.start_date <= week_end and leave.end_date >= week_start:
                    leave_by_scope_week[(*scope_key, week_start)].add(
                        f"{_report_person_name(leave.staff)} ({leave.get_status_display()}, "
                        f"{leave.start_date:%d %b}-{leave.end_date:%d %b})"
                    )

    plants_by_id = {}
    for (plant_id, section_id), scope in sorted(
        scopes.items(),
        key=lambda pair: (pair[1]["plant"].name.casefold(), pair[1]["section"].name.casefold()),
    ):
        scope_key = (plant_id, section_id)
        plant = plants_by_id.setdefault(plant_id, {"name": scope["plant"].name, "sections": []})
        section_report = {"name": scope["section"].name, "weeks": []}
        for week_start, week_end in weeks:
            week_report = {
                "label": _report_date_range(week_start, week_end),
                "rows": [],
                "off_shift": [],
            }
            for shift in sorted(
                scope["shifts"].values(),
                key=lambda item: (item.start_time.isoformat() if item.start_time else "", item.name.casefold()),
            ):
                key = (plant_id, section_id, shift.pk, week_start)
                categorized = assignment_groups[key]
                supervisor = weekly_supervisors.get(key)
                if not supervisor:
                    supervisor = ", ".join(sorted(supervisor_names[key], key=str.casefold)) or "-"
                week_report["rows"].append({
                    "hours": _report_shift_hours(shift),
                    "holiday": ", ".join(sorted(categorized["holiday"], key=str.casefold)) or "-",
                    "weekday": ", ".join(sorted(categorized["weekday"], key=str.casefold)) or "-",
                    "weekend": ", ".join(sorted(categorized["weekend"], key=str.casefold)) or "-",
                    "supervisor": supervisor,
                    "leave": ", ".join(sorted(leave_by_scope_week[(*scope_key, week_start)], key=str.casefold)) or "-",
                })

            current_day = week_start
            while current_day <= week_end:
                if current_day.weekday() >= 5 or current_day in holiday_dates:
                    rostered_ids = rostered_by_scope_date[(*scope_key, current_day)]
                    off_names = [
                        _report_person_name(user)
                        for user in scope_users[scope_key]
                        if user.pk not in rostered_ids
                    ]
                    holiday_name = holiday_names.get(current_day)
                    day_label = current_day.strftime("%a, %d %b")
                    if current_day in holiday_dates:
                        day_label += f" - {holiday_name or 'Public holiday'}"
                    week_report["off_shift"].append({
                        "date": day_label,
                        "names": ", ".join(off_names) if off_names else "No off-shift staff recorded",
                    })
                current_day += timedelta(days=1)
            section_report["weeks"].append(week_report)
        plant["sections"].append(section_report)

    return {
        "company_name": company_name,
        "logo_bytes": logo_bytes,
        "plants": list(plants_by_id.values()),
    }


def _report_person_name(user):
    return user.get_full_name() or user.get_username()


def _report_date_range(start, end):
    if start.month == end.month:
        return f"{start.day:02d}-{end.day:02d} {end:%b %Y}"
    return f"{start:%d %b}-{end:%d %b %Y}"


def _report_shift_hours(shift):
    start = shift.start_time.strftime("%H%M") if shift.start_time else "--"
    end = shift.end_time.strftime("%H%M") if shift.end_time else "--"
    return f"{start} Hrs - {end} Hrs"


def _section_heading(name):
    value = (name or "").strip()
    return value if value.casefold().endswith("section") else f"{value} Section" if value else "Roster Section"


def _pdf_footer(canvas, document):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm

    canvas.saveState()
    page_width, _page_height = landscape(A4)
    canvas.setStrokeColor(colors.HexColor("#cbd5da"))
    canvas.setLineWidth(0.5)
    canvas.line(9 * mm, 10 * mm, page_width - 9 * mm, 10 * mm)
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.HexColor("#586a73"))
    canvas.drawString(9 * mm, 6 * mm, "Shift Work Management - Duty roster")
    canvas.drawRightString(page_width - 9 * mm, 6 * mm, f"Page {document.page}")
    canvas.restoreState()


def _export_assignments_xlsx(rows, filename):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Shift assignments"
    sheet.append(ASSIGNMENT_HEADERS)
    for row in rows:
        sheet.append(row)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="15536A")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    widths = (14, 15, 24, 20, 30, 20, 18, 15, 17, 24, 24, 30, 24, 40, 20, 16, 48)
    for column_index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column_index)].width = width
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


def _export_assignments_pdf(
    assignments,
    filename,
    month_label,
    *,
    requirements=(),
    roster_assignments=None,
    holiday_dates=(),
    year=None,
    month=None,
):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

    report = _build_roster_report(
        assignments,
        requirements=requirements,
        roster_assignments=roster_assignments,
        holiday_dates=holiday_dates,
        year=year,
        month=month,
    )
    output = BytesIO()
    page_size = landscape(A4)
    document = SimpleDocTemplate(
        output,
        pagesize=page_size,
        leftMargin=9 * mm,
        rightMargin=9 * mm,
        topMargin=9 * mm,
        bottomMargin=13 * mm,
        title=f"{report['company_name']} - Duty roster - {month_label}",
        author=report["company_name"],
    )
    styles = getSampleStyleSheet()
    company_style = ParagraphStyle("RosterCompany", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=12, leading=14, textColor=colors.HexColor("#173b4b"))
    plant_style = ParagraphStyle("RosterPlant", parent=styles["Heading2"], alignment=TA_CENTER, fontName="Helvetica-Bold", fontSize=12, leading=14, textColor=colors.HexColor("#173b4b"), spaceBefore=3, spaceAfter=2)
    section_style = ParagraphStyle("RosterSection", parent=styles["Heading3"], alignment=TA_CENTER, fontName="Helvetica-Bold", fontSize=10, leading=12, textColor=colors.HexColor("#31586a"), spaceAfter=2)
    title_style = ParagraphStyle("RosterTitle", parent=styles["Normal"], alignment=TA_CENTER, fontName="Helvetica-Bold", fontSize=10, leading=12, textColor=colors.HexColor("#173b4b"), spaceAfter=5)
    cell_style = ParagraphStyle("RosterCell", parent=styles["BodyText"], fontSize=6.5, leading=8, spaceAfter=0)
    header_style = ParagraphStyle("RosterHeader", parent=cell_style, textColor=colors.white, alignment=TA_CENTER, fontName="Helvetica-Bold", fontSize=6.2, leading=7.2)
    off_shift_style = ParagraphStyle("RosterOffShift", parent=cell_style, fontName="Helvetica-Bold", textColor=colors.HexColor("#493c2d"), fontSize=6.5, leading=8)
    story = []
    available_width = page_size[0] - 18 * mm
    widths = [25 * mm, 24 * mm, 43 * mm, 48 * mm, 45 * mm, 35 * mm, 41 * mm]
    width_scale = available_width / sum(widths)
    widths = [width * width_scale for width in widths]
    headers = (
        "WEEK BEGINNING - ENDING",
        "TIME IN HOURS",
        "ON DUTY PUBLIC HOLIDAY",
        "ON DUTY WORKING DAY (WEEKDAYS)",
        "ON DUTY SATURDAY AND SUNDAY",
        "SUPERVISOR",
        "ANNUAL LEAVE",
    )
    for plant_index, plant in enumerate(report["plants"]):
        if plant_index:
            story.append(PageBreak())
        logo = ""
        if report["logo_bytes"]:
            try:
                logo = Image(BytesIO(report["logo_bytes"]), width=17 * mm, height=17 * mm, kind="proportional")
            except Exception:
                logo = ""
        brand = Paragraph(escape(report["company_name"]), company_style)
        brand_row = Table([[logo, brand]], colWidths=[21 * mm, available_width - 21 * mm], rowHeights=[19 * mm])
        brand_row.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        story.append(brand_row)
        story.append(Paragraph(escape(plant["name"]).upper(), plant_style))
        for section in plant["sections"]:
            if len(plant["sections"]) > 1:
                story.append(Paragraph(escape(_section_heading(section["name"])).upper(), section_style))
            else:
                story.append(Paragraph(escape(_section_heading(section["name"])).upper(), section_style))
            story.append(Paragraph(f"DUTY ROSTER FOR {escape(month_label).upper()}", title_style))
            data = [[Paragraph(escape(value), header_style) for value in headers]]
            off_shift_rows = []
            for week in section["weeks"]:
                for shift_row in week["rows"]:
                    data.append([
                        Paragraph(escape(week["label"]), cell_style),
                        Paragraph(escape(shift_row["hours"]), cell_style),
                        Paragraph(escape(shift_row["holiday"]), cell_style),
                        Paragraph(escape(shift_row["weekday"]), cell_style),
                        Paragraph(escape(shift_row["weekend"]), cell_style),
                        Paragraph(escape(shift_row["supervisor"]), cell_style),
                        Paragraph(escape(shift_row["leave"]), cell_style),
                    ])
                if week["off_shift"]:
                    details = "  |  ".join(
                        f"{escape(item['date'])}: {escape(item['names'])}"
                        for item in week["off_shift"]
                    )
                    off_shift_rows.append(len(data))
                    off_text = f"OFF SHIFT - WEEKENDS AND PUBLIC HOLIDAYS: {details}"
                    data.append([Paragraph(off_text, off_shift_style)] + [""] * (len(headers) - 1))
            if len(data) == 1:
                data.append([Paragraph("No shift requirements or assignments are available for this scope.", cell_style)] + [""] * (len(headers) - 1))
            table = Table(data, repeatRows=1, colWidths=widths, hAlign="LEFT")
            table_styles = [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#31586a")),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#8999a1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
            for index in range(1, len(data)):
                if index not in off_shift_rows and index % 2 == 0:
                    table_styles.append(("BACKGROUND", (0, index), (-1, index), colors.HexColor("#f1f6f8")))
            for index in off_shift_rows:
                table_styles.extend([
                    ("SPAN", (0, index), (-1, index)),
                    ("BACKGROUND", (0, index), (-1, index), colors.HexColor("#e9edf0")),
                ])
            table.setStyle(TableStyle(table_styles))
            story.append(table)
    if not report["plants"]:
        story.append(Paragraph(escape(report["company_name"]), company_style))
        story.append(Paragraph(f"DUTY ROSTER FOR {escape(month_label).upper()}", title_style))
        story.append(Paragraph("No roster data is available for this scope.", cell_style))
    document.build(story, onFirstPage=_pdf_footer, onLaterPages=_pdf_footer)
    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    return response


def _export_assignments_docx(
    assignments,
    filename,
    month_label,
    *,
    requirements=(),
    roster_assignments=None,
    holiday_dates=(),
    year=None,
    month=None,
):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
    from docx.shared import Inches, Pt, RGBColor
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    report = _build_roster_report(
        assignments,
        requirements=requirements,
        roster_assignments=roster_assignments,
        holiday_dates=holiday_dates,
        year=year,
        month=month,
    )
    document = Document()
    page_section = document.sections[0]
    page_section.orientation = WD_ORIENT.LANDSCAPE
    page_section.page_width, page_section.page_height = page_section.page_height, page_section.page_width
    page_section.left_margin = Inches(.35)
    page_section.right_margin = Inches(.35)
    page_section.top_margin = Inches(.55)
    page_section.bottom_margin = Inches(.45)
    header = page_section.header.paragraphs[0]
    header.alignment = 1
    if report["logo_bytes"]:
        try:
            header.add_run().add_picture(BytesIO(report["logo_bytes"]), width=Inches(.42))
            header.add_run("  ")
        except Exception:
            pass
    run = header.add_run(report["company_name"])
    run.bold = True
    run.font.size = Pt(11)
    run.font.color.rgb = RGBColor(23, 59, 75)
    column_headers = (
        "WEEK BEGINNING - ENDING",
        "TIME IN HOURS",
        "ON DUTY PUBLIC HOLIDAY",
        "ON DUTY WORKING DAY (WEEKDAYS)",
        "ON DUTY SATURDAY AND SUNDAY",
        "SUPERVISOR",
        "ANNUAL LEAVE",
    )
    column_widths = (1.2, 1.1, 1.7, 1.8, 1.8, 1.2, 1.8)

    def shade_cell(cell, fill):
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), fill)
        cell._tc.get_or_add_tcPr().append(shading)

    def style_table(table):
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False
        for index, width in enumerate(column_widths):
            for cell in table.columns[index].cells:
                cell.width = Inches(width)
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
        for cell in table.rows[0].cells:
            shade_cell(cell, "31586A")
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.bold = True
                    run.font.color.rgb = RGBColor(255, 255, 255)
                    run.font.size = Pt(6.5)
        header_properties = table.rows[0]._tr.get_or_add_trPr()
        repeat_header = OxmlElement("w:tblHeader")
        repeat_header.set(qn("w:val"), "true")
        header_properties.append(repeat_header)

    for plant_index, plant in enumerate(report["plants"]):
        if plant_index:
            document.add_page_break()
        plant_title = document.add_heading(plant["name"].upper(), level=1)
        plant_title.alignment = 1
        for run in plant_title.runs:
            run.font.color.rgb = RGBColor(23, 59, 75)
            run.font.size = Pt(12)
        for subsection in plant["sections"]:
            section_title = document.add_heading(_section_heading(subsection["name"]).upper(), level=2)
            section_title.alignment = 1
            for run in section_title.runs:
                run.font.color.rgb = RGBColor(49, 88, 106)
                run.font.size = Pt(10)
            title = document.add_paragraph(f"DUTY ROSTER FOR {month_label.upper()}")
            title.alignment = 1
            for run in title.runs:
                run.bold = True
                run.font.size = Pt(9)
                run.font.color.rgb = RGBColor(23, 59, 75)
            table = document.add_table(rows=1, cols=len(column_headers))
            for cell, heading in zip(table.rows[0].cells, column_headers):
                cell.text = heading
            style_table(table)
            off_shift_rows = []
            for week in subsection["weeks"]:
                for shift_row in week["rows"]:
                    values = (
                        week["label"],
                        shift_row["hours"],
                        shift_row["holiday"],
                        shift_row["weekday"],
                        shift_row["weekend"],
                        shift_row["supervisor"],
                        shift_row["leave"],
                    )
                    cells = table.add_row().cells
                    for index, (cell, value) in enumerate(zip(cells, values)):
                        cell.text = value or "-"
                        cell.width = Inches(column_widths[index])
                        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                        for paragraph in cell.paragraphs:
                            for run in paragraph.runs:
                                run.font.size = Pt(7)
                if week["off_shift"]:
                    detail = "  |  ".join(f"{item['date']}: {item['names']}" for item in week["off_shift"])
                    off_row = table.add_row()
                    merged = off_row.cells[0].merge(off_row.cells[-1])
                    merged.text = f"OFF SHIFT - WEEKENDS AND PUBLIC HOLIDAYS: {detail}"
                    shade_cell(merged, "E9EDF0")
                    off_shift_rows.append(merged)
                    for paragraph in merged.paragraphs:
                        for run in paragraph.runs:
                            run.bold = True
                            run.font.size = Pt(7)
                            run.font.color.rgb = RGBColor(73, 60, 45)
            if len(table.rows) == 1:
                cells = table.add_row().cells
                merged = cells[0].merge(cells[-1])
                merged.text = "No shift requirements or assignments are available for this scope."
                for run in merged.paragraphs[0].runs:
                    run.font.size = Pt(7)
    output = BytesIO()
    document.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response["Content-Disposition"] = f'attachment; filename="{filename}.docx"'
    return response


def _table_rows(documents):
    for document in documents:
        plant_name = document["plant"].name
        for row in document["rows"]:
            yield (
                plant_name,
                row["week_start"].strftime("%d %b %Y"),
                row["week_end"].strftime("%d %b %Y"),
                row["shift_name"],
                _time_range(row),
                _join(row.get("holiday")),
                _join(row.get("weekday")),
                _join(row.get("weekend")),
                _join(row.get("supervisors")),
                _join(row.get("annual_leave")),
            )


def _join(values):
    return " / ".join(values) if values else "—"


def _time_range(row):
    start = row.get("start_time")
    end = row.get("end_time")
    if not start or not end:
        return "—"
    return f"{start:%H:%M}-{end:%H:%M}"


def _export_xlsx(rows, filename):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Duty roster"
    sheet.append(HEADERS)
    for row in rows:
        sheet.append(row)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="15536A")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    for column_index, width in enumerate((30, 17, 17, 20, 22, 30, 38, 38, 28, 34), start=1):
        sheet.column_dimensions[get_column_letter(column_index)].width = width
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


def _export_pdf(rows, filename, month_label):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    output = BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=10 * mm,
        title=f"Duty roster · {month_label}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("RosterTitle", parent=styles["Title"], alignment=TA_CENTER, textColor=colors.HexColor("#173b4b"), fontSize=15, leading=18, spaceAfter=4)
    cell_style = ParagraphStyle("RosterCell", parent=styles["BodyText"], fontSize=6.5, leading=8)
    header_style = ParagraphStyle("RosterHeader", parent=cell_style, textColor=colors.white, alignment=TA_CENTER, fontName="Helvetica-Bold")
    data = [[Paragraph(escape(value), header_style) for value in HEADERS]]
    data.extend([[Paragraph(escape(str(value)), cell_style) for value in row] for row in rows])
    table = Table(data, repeatRows=1, colWidths=[31 * mm, 18 * mm, 18 * mm, 22 * mm, 22 * mm, 30 * mm, 36 * mm, 34 * mm, 26 * mm, 30 * mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#15536a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#9aa9b1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), (colors.white, colors.HexColor("#f1f6f8"))),
    ]))
    document.build([Paragraph(f"Duty roster - {month_label}", title_style), table])
    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    return response


def _export_docx(rows, filename, month_label):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Inches, Pt, RGBColor

    document = Document()
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.left_margin = Inches(0.35)
    section.right_margin = Inches(0.35)
    section.top_margin = Inches(0.4)
    section.bottom_margin = Inches(0.4)
    title = document.add_heading(f"Duty roster - {month_label}", level=1)
    title.alignment = 1
    for run in title.runs:
        run.font.color.rgb = RGBColor(21, 83, 106)
        run.font.size = Pt(15)
    table = document.add_table(rows=1, cols=len(HEADERS))
    table.style = "Light Shading Accent 1"
    for cell, header in zip(table.rows[0].cells, HEADERS):
        cell.text = header
    for row in rows:
        cells = table.add_row().cells
        for cell, value in zip(cells, row):
            cell.text = str(value)
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.font.size = Pt(7)
    output = BytesIO()
    document.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}.docx"'
    return response
