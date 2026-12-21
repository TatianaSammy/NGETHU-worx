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

ROSTER_EXPORT_HEADERS = (
    "Week beginning–ending",
    "Time in hours",
    "Public holiday",
    "Weekdays (working days)",
    "Saturday and Sunday (weekend)",
    "Supervisor for the week",
    "Staff availability",
)


def export_shift_assignments(
    weeks,
    month_label,
    file_format,
    *,
    scope_description="",
    total_assignments=0,
    table_row_count=0,
    empty_message="",
):
    blocks = _ui_roster_export_blocks(weeks) if table_row_count else []
    safe_period = re.sub(r"[^A-Za-z0-9]+", "_", month_label).strip("_").lower()
    filename = f"duty_roster_{safe_period or 'schedule'}"
    if file_format == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow((f"Duty roster for {month_label}",))
        writer.writerow((_ui_scope_line(scope_description, total_assignments),))
        writer.writerow(())
        writer.writerow(ROSTER_EXPORT_HEADERS)
        writer.writerows(_ui_roster_csv_rows(blocks, empty_message))
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
        return response
    if file_format == "xlsx":
        return _export_ui_roster_xlsx(blocks, filename, month_label, scope_description, total_assignments, empty_message)
    if file_format == "pdf":
        return _export_ui_roster_pdf(blocks, filename, month_label, scope_description, total_assignments, empty_message)
    if file_format == "docx":
        return _export_ui_roster_docx(blocks, filename, month_label, scope_description, total_assignments, empty_message)
    return HttpResponse("Unsupported export format.", status=400)


def _ui_roster_export_blocks(weeks):
    blocks = []
    for week in weeks:
        shift_rows = []
        label = _ui_week_label(week["start"], week["end"])
        availability_names = [
            _ui_person_name(leave.staff)
            for leave in week.get("leave", ())
            if getattr(leave, "staff", None)
        ]
        availability = ", ".join(availability_names)

        for index, row in enumerate(week.get("rows", ())):
            categories = {slot["value"]: slot for slot in row.get("category_slots", ())}
            category_values = []
            for category in ("holiday", "weekday", "weekend"):
                slot = categories.get(category, {})
                assigned = [
                    _ui_person_name(assignment.staff)
                    for assignment in slot.get("assignments", ())
                    if getattr(assignment, "staff", None)
                ]
                if assigned:
                    category_values.append(", ".join(assigned))
                elif category == "weekday" and not slot.get("date_values"):
                    category_values.append("No other weekdays this week")
                else:
                    category_values.append("—")

            supervisor = row.get("supervisor")
            if supervisor:
                supervisor_text = _ui_person_name(supervisor)
            else:
                supervisor_text = ", ".join(row.get("supervisor_names", ()))

            shift_rows.append({
                "values": (
                    label if index == 0 else "",
                    _ui_shift_label(row["shift"]),
                    category_values[0],
                    category_values[1],
                    category_values[2],
                    supervisor_text,
                    availability if index == 0 else "",
                ),
            })

        off_shift = {}
        for slot in week.get("off_shift_slots", ()):
            names = [
                _ui_person_name(entry.person)
                for entry in slot.get("staff", ())
                if getattr(entry, "person", None)
            ]
            if names:
                detail = ", ".join(names)
            elif slot.get("has_staff_scope"):
                detail = "Everyone is rostered or on annual leave."
            else:
                detail = "No staff configured."
            off_shift[slot["category"]] = f"{slot['label']}\n{detail}"

        blocks.append({
            "rows": shift_rows,
            "off_shift": off_shift if week.get("off_shift_has_dates") else {},
        })
    return blocks


def _ui_person_name(person):
    if isinstance(person, str):
        return person
    return person.get_full_name() or person.get_username()


def _ui_week_label(start, end):
    return (
        f"{_ordinal_day(start.day)}–{_ordinal_day(end.day)} {end:%b, %Y}\n"
        f"{start:%a, %d %b} to {end:%a, %d %b}"
    )


def _ordinal_day(day):
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def _ui_shift_label(shift):
    start = shift.start_time.strftime("%H:%M") if shift.start_time else ""
    end = shift.end_time.strftime("%H:%M") if shift.end_time else ""
    parts = [f"{start}–{end}", f"{shift.name}{' · overnight' if shift.is_overnight else ''}"]
    if shift.handover_time:
        handover = f"Handover {shift.handover_time:%H:%M}"
        if shift.takeover_time:
            handover += f" · Takeover {shift.takeover_time:%H:%M}"
        parts.append(handover)
    return "\n".join(parts)


def _ui_roster_csv_rows(blocks, empty_message=""):
    if not blocks and empty_message:
        yield (empty_message, "", "", "", "", "", "")
    for block in blocks:
        for row in block["rows"]:
            yield row["values"]
        if block["off_shift"]:
            yield (
                "",
                block["off_shift"].get("holiday", ""),
                "",
                "",
                block["off_shift"].get("weekend", ""),
                "",
                "",
            )


def _ui_scope_line(scope_description, total_assignments):
    details = [value for value in (scope_description, f"{total_assignments} assignments") if value]
    return " · ".join(details)


def _ui_company_brand():
    from CompanyInfo.models import CompanyInfo

    company_name = "NCWSCwaterLAB"
    logo_bytes = None
    try:
        company = CompanyInfo.get_solo()
        if company:
            company_name = company.name or company_name
            if company.logo:
                with company.logo.open("rb") as logo_file:
                    logo_bytes = logo_file.read()
    except Exception:
        pass
    return company_name, logo_bytes


def _export_ui_roster_xlsx(blocks, filename, month_label, scope_description, total_assignments, empty_message=""):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Duty roster"
    sheet.sheet_view.showGridLines = False
    sheet.merge_cells("A1:G1")
    sheet["A1"] = f"Duty roster for {month_label}"
    sheet["A1"].font = Font(name="Aptos Display", size=16, bold=True, color="173B4B")
    sheet["A1"].alignment = Alignment(horizontal="left", vertical="center")
    sheet.row_dimensions[1].height = 28
    sheet.merge_cells("A2:G2")
    sheet["A2"] = _ui_scope_line(scope_description, total_assignments)
    sheet["A2"].font = Font(name="Aptos", size=9, color="536B78")
    sheet["A2"].alignment = Alignment(vertical="center")

    sheet["A3"] = "Week beginning–ending"
    sheet["B3"] = "Time in hours"
    sheet["C3"] = "On duty"
    sheet["F3"] = "Supervisor for the week"
    sheet["G3"] = "Staff availability"
    sheet["C4"] = "Public holiday"
    sheet["D4"] = "Weekdays\n(working days)"
    sheet["E4"] = "Saturday and Sunday\n(weekend)"
    for address in ("A3:A4", "B3:B4", "F3:F4", "G3:G4", "C3:E3"):
        sheet.merge_cells(address)

    header_fill = PatternFill("solid", fgColor="173F52")
    subheader_fill = PatternFill("solid", fgColor="285D72")
    header_border = Border(bottom=Side(style="medium", color="E8B971"))
    for row_number, fill in ((3, header_fill), (4, subheader_fill)):
        for cell in sheet[row_number]:
            cell.fill = fill
            cell.font = Font(name="Aptos", size=9, bold=True, color="FFFFFF")
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = header_border
    sheet.row_dimensions[3].height = 25
    sheet.row_dimensions[4].height = 33

    body_start = 5
    row_number = body_start
    thin = Side(style="thin", color="9AAEB6")
    body_border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for week_index, block in enumerate(blocks):
        first_shift_row = row_number
        for shift_index, shift_row in enumerate(block["rows"]):
            sheet.append(shift_row["values"])
            for cell in sheet[row_number]:
                cell.font = Font(name="Aptos", size=9, color="1D2939")
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                cell.border = body_border
                if week_index % 2:
                    cell.fill = PatternFill("solid", fgColor="F0F5F7")
            sheet.cell(row_number, 1).alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)
            sheet.cell(row_number, 2).font = Font(name="Aptos", size=9, bold=True, color="173B4B")
            if shift_index == 0:
                sheet.cell(row_number, 7).font = Font(name="Aptos", size=9, color="1D2939")
            row_number += 1
        last_shift_row = row_number - 1
        if last_shift_row > first_shift_row:
            sheet.merge_cells(start_row=first_shift_row, start_column=1, end_row=last_shift_row, end_column=1)
            sheet.merge_cells(start_row=first_shift_row, start_column=7, end_row=last_shift_row, end_column=7)
        if block["off_shift"]:
            sheet.append([
                "",
                block["off_shift"].get("holiday", ""),
                "",
                "",
                block["off_shift"].get("weekend", ""),
                "",
                "",
            ])
            for cell in sheet[row_number]:
                cell.fill = PatternFill("solid", fgColor="DDEFF2")
                cell.font = Font(name="Aptos", size=9, bold=True, color="173B4B")
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.border = body_border
            sheet.merge_cells(start_row=row_number, start_column=2, end_row=row_number, end_column=3)
            sheet.merge_cells(start_row=row_number, start_column=5, end_row=row_number, end_column=6)
            sheet.cell(row_number, 2).fill = PatternFill("solid", fgColor="BDE8ED")
            sheet.cell(row_number, 5).fill = PatternFill("solid", fgColor="D9E7F8")
            row_number += 1

    if not blocks and empty_message:
        sheet.append([empty_message, "", "", "", "", "", ""])
        sheet.merge_cells(start_row=row_number, start_column=1, end_row=row_number, end_column=7)
        sheet.cell(row_number, 1).font = Font(name="Aptos", size=9, color="526777")
        sheet.cell(row_number, 1).alignment = Alignment(vertical="center", wrap_text=True)

    for column, width in zip("ABCDEFG", (27, 31, 28, 31, 32, 25, 30)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "C5"
    sheet.print_title_rows = "1:4"
    sheet.print_area = f"A1:G{max(sheet.max_row, 4)}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_margins.left = 0.25
    sheet.page_margins.right = 0.25
    sheet.page_margins.top = 0.4
    sheet.page_margins.bottom = 0.4

    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


def _export_ui_roster_pdf(blocks, filename, month_label, scope_description, total_assignments, empty_message=""):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Table, TableStyle

    company_name, logo_bytes = _ui_company_brand()
    output = BytesIO()
    page_size = landscape(A4)
    available_width = page_size[0] - 18 * mm
    document = SimpleDocTemplate(
        output,
        pagesize=page_size,
        leftMargin=9 * mm,
        rightMargin=9 * mm,
        topMargin=8 * mm,
        bottomMargin=13 * mm,
        title=f"{company_name} - Duty roster - {month_label}",
        author=company_name,
    )
    styles = getSampleStyleSheet()
    company_style = ParagraphStyle("UIRosterCompany", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=11, leading=13, textColor=colors.HexColor("#173b4b"))
    title_style = ParagraphStyle("UIRosterTitle", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=11, leading=13, textColor=colors.HexColor("#182230"), spaceBefore=3, spaceAfter=2)
    scope_style = ParagraphStyle("UIRosterScope", parent=styles["Normal"], fontSize=7.5, leading=9, textColor=colors.HexColor("#526777"), spaceAfter=5)
    cell_style = ParagraphStyle("UIRosterCell", parent=styles["BodyText"], fontSize=6.4, leading=7.5, spaceAfter=0)
    header_style = ParagraphStyle("UIRosterHeader", parent=cell_style, alignment=TA_CENTER, fontName="Helvetica-Bold", fontSize=6.2, leading=7, textColor=colors.white)
    body_widths = [32, 35, 42, 47, 47, 36, 40]
    width_weight = sum(body_widths)
    widths = [available_width * value / width_weight for value in body_widths]
    story = []

    logo = ""
    if logo_bytes:
        try:
            logo = Image(BytesIO(logo_bytes), width=15 * mm, height=15 * mm, kind="proportional")
        except Exception:
            logo = ""
    brand = Table([[logo, Paragraph(escape(company_name), company_style)]], colWidths=[19 * mm, available_width - 19 * mm])
    brand.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story.extend((brand, Paragraph(f"Duty roster for {escape(month_label)}", title_style)))
    scope_line = _ui_scope_line(scope_description, total_assignments)
    if scope_line:
        story.append(Paragraph(escape(scope_line), scope_style))

    def paragraph(value, style=cell_style):
        return Paragraph(escape(str(value or "")).replace("\n", "<br/>"), style)

    data = [
        [paragraph("WEEK BEGINNING–ENDING", header_style), paragraph("TIME IN HOURS", header_style), paragraph("ON DUTY", header_style), "", "", paragraph("SUPERVISOR FOR THE WEEK", header_style), paragraph("STAFF AVAILABILITY", header_style)],
        ["", "", paragraph("PUBLIC HOLIDAY", header_style), paragraph("WEEKDAYS\n(working days)", header_style), paragraph("SATURDAY AND SUNDAY\n(weekend)", header_style), "", ""],
    ]
    spans = [(0, 0, 0, 1), (1, 0, 1, 1), (2, 0, 4, 0), (5, 0, 5, 1), (6, 0, 6, 1)]
    off_shift_rows = []
    for block in blocks:
        shift_start = len(data)
        for shift_row in block["rows"]:
            data.append([paragraph(value) for value in shift_row["values"]])
        shift_end = len(data) - 1
        if shift_end > shift_start:
            spans.extend(((0, shift_start, 0, shift_end), (6, shift_start, 6, shift_end)))
        if block["off_shift"]:
            off_shift_rows.append(len(data))
            data.append([
                "",
                paragraph(block["off_shift"].get("holiday", "")),
                "",
                "",
                paragraph(block["off_shift"].get("weekend", "")),
                "",
                "",
            ])
            spans.extend(((1, len(data) - 1, 2, len(data) - 1), (4, len(data) - 1, 5, len(data) - 1)))

    if len(data) == 2:
        spans.append((0, 2, 6, 2))
        data.append([paragraph(empty_message or "No roster rows are available for this scope.")] + [""] * 6)

    table = Table(data, repeatRows=2, colWidths=widths, hAlign="LEFT")
    table_styles = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#173F52")),
        ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#285D72")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#9AAEB6")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]
    for span in spans:
        table_styles.append(("SPAN", (span[0], span[1]), (span[2], span[3])))
    for row_index in range(2, len(data)):
        if row_index not in off_shift_rows and row_index % 2 == 1:
            table_styles.append(("BACKGROUND", (0, row_index), (-1, row_index), colors.HexColor("#F0F5F7")))
    for row_index in off_shift_rows:
        table_styles.extend([
            ("BACKGROUND", (0, row_index), (-1, row_index), colors.HexColor("#DDEFF2")),
            ("BACKGROUND", (1, row_index), (2, row_index), colors.HexColor("#BDE8ED")),
            ("BACKGROUND", (4, row_index), (5, row_index), colors.HexColor("#D9E7F8")),
        ])
    table.setStyle(TableStyle(table_styles))
    story.append(table)
    document.build(story, onFirstPage=_pdf_footer, onLaterPages=_pdf_footer)
    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    return response


def _export_ui_roster_docx(blocks, filename, month_label, scope_description, total_assignments, empty_message=""):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
    from docx.shared import Inches, Pt, RGBColor
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    company_name, logo_bytes = _ui_company_brand()
    document = Document()
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.left_margin = Inches(.35)
    section.right_margin = Inches(.35)
    section.top_margin = Inches(.5)
    section.bottom_margin = Inches(.45)
    brand = section.header.paragraphs[0]
    brand.alignment = 1
    if logo_bytes:
        try:
            brand.add_run().add_picture(BytesIO(logo_bytes), width=Inches(.38))
            brand.add_run("  ")
        except Exception:
            pass
    brand_run = brand.add_run(company_name)
    brand_run.bold = True
    brand_run.font.size = Pt(10)
    brand_run.font.color.rgb = RGBColor(23, 59, 75)
    title = document.add_heading(f"Duty roster for {month_label}", level=1)
    title.alignment = 0
    for run in title.runs:
        run.font.size = Pt(15)
        run.font.color.rgb = RGBColor(24, 34, 48)
    scope_line = _ui_scope_line(scope_description, total_assignments)
    if scope_line:
        scope_paragraph = document.add_paragraph(scope_line)
        for run in scope_paragraph.runs:
            run.font.size = Pt(8)
            run.font.color.rgb = RGBColor(82, 103, 119)

    table = document.add_table(rows=2, cols=7)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    table.cell(0, 0).merge(table.cell(1, 0))
    table.cell(0, 1).merge(table.cell(1, 1))
    table.cell(0, 2).merge(table.cell(0, 4))
    table.cell(0, 5).merge(table.cell(1, 5))
    table.cell(0, 6).merge(table.cell(1, 6))
    table.cell(0, 0).text = "Week beginning–ending"
    table.cell(0, 1).text = "Time in hours"
    table.cell(0, 2).text = "On duty"
    table.cell(0, 5).text = "Supervisor for the week"
    table.cell(0, 6).text = "Staff availability"
    table.cell(1, 2).text = "Public holiday"
    table.cell(1, 3).text = "Weekdays (working days)"
    table.cell(1, 4).text = "Saturday and Sunday (weekend)"
    widths = (1.3, 1.45, 1.3, 1.5, 1.6, 1.3, 1.55)

    def shade_cell(cell, fill):
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), fill)
        cell._tc.get_or_add_tcPr().append(shading)

    for row_index, row in enumerate(table.rows):
        for column_index, cell in enumerate(row.cells):
            cell.width = Inches(widths[column_index])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        header_properties = row._tr.get_or_add_trPr()
        repeat_header = OxmlElement("w:tblHeader")
        repeat_header.set(qn("w:val"), "true")
        header_properties.append(repeat_header)
    for cell in table.rows[0].cells:
        shade_cell(cell, "173F52")
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)
                run.font.size = Pt(6.5)
    for cell in table.rows[1].cells[2:5]:
        shade_cell(cell, "285D72")
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)
                run.font.size = Pt(6.5)

    row_fill_index = 0
    for block in blocks:
        shift_start = len(table.rows)
        for shift_row in block["rows"]:
            cells = table.add_row().cells
            for index, value in enumerate(shift_row["values"]):
                cells[index].text = value
                cells[index].width = Inches(widths[index])
                cells[index].vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                if row_fill_index % 2:
                    shade_cell(cells[index], "F0F5F7")
                for paragraph in cells[index].paragraphs:
                    for run in paragraph.runs:
                        run.font.size = Pt(7)
                        if index == 1:
                            run.bold = True
                            run.font.color.rgb = RGBColor(23, 59, 75)
            row_fill_index += 1
        shift_end = len(table.rows) - 1
        if shift_end > shift_start:
            table.cell(shift_start, 0).merge(table.cell(shift_end, 0))
            table.cell(shift_start, 6).merge(table.cell(shift_end, 6))
        if block["off_shift"]:
            cells = table.add_row().cells
            for cell in cells:
                shade_cell(cell, "DDEFF2")
            cells[1].text = block["off_shift"].get("holiday", "")
            cells[4].text = block["off_shift"].get("weekend", "")
            cells[1].merge(cells[2])
            cells[4].merge(cells[5])
            shade_cell(cells[1], "BDE8ED")
            shade_cell(cells[4], "D9E7F8")
            for cell in (cells[1], cells[4]):
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        run.bold = True
                        run.font.size = Pt(7)
                        run.font.color.rgb = RGBColor(23, 59, 75)
    if len(table.rows) == 2:
        cells = table.add_row().cells
        merged = cells[0].merge(cells[-1])
        merged.text = empty_message or "No roster rows are available for this scope."
        for run in merged.paragraphs[0].runs:
            run.font.size = Pt(8)
    output = BytesIO()
    document.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response["Content-Disposition"] = f'attachment; filename="{filename}.docx"'
    return response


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
