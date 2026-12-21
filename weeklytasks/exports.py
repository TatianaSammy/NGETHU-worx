import csv
import re
from html import escape
from io import BytesIO

from django.http import HttpResponse


def export_weekly_tasks(
    matrix_rows,
    task_columns,
    month_label,
    file_format,
    *,
    scope_label="",
    total_task_plans=0,
    weekly_assignment_count=0,
    search_query="",
    task_status_filter="all",
    scope_issue=False,
    empty_message="",
):
    matrix_rows = list(matrix_rows)
    task_columns = list(task_columns)
    headers = _visible_headers(task_columns)
    rows = _visible_matrix_rows(matrix_rows, search_query, task_status_filter)
    summary = _summary_line(scope_label, total_task_plans, weekly_assignment_count)
    safe_period = re.sub(r"[^A-Za-z0-9]+", "_", month_label).strip("_").lower()
    filename = f"weekly_tasks_{safe_period or 'schedule'}"

    if file_format == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(("Weekly Tasks · Laboratory Routine Workplan",))
        writer.writerow((f"Task schedule for {month_label}",))
        writer.writerow((summary,))
        writer.writerow(())
        if scope_issue:
            writer.writerow((empty_message,))
        else:
            writer.writerow(headers)
            if not matrix_rows:
                writer.writerow(("No weeks",) + ("",) * (len(headers) - 1))
            else:
                writer.writerows(rows)
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
        return response

    if file_format == "xlsx":
        return _export_xlsx(
            rows, headers, filename, month_label, summary,
            has_weeks=bool(matrix_rows), scope_issue=scope_issue, empty_message=empty_message,
        )

    if file_format == "pdf":
        return _export_pdf(
            rows, headers, filename, month_label, summary,
            has_weeks=bool(matrix_rows), scope_issue=scope_issue, empty_message=empty_message,
        )

    if file_format == "docx":
        return _export_docx(
            rows, headers, filename, month_label, summary,
            has_weeks=bool(matrix_rows), scope_issue=scope_issue, empty_message=empty_message,
        )

    return HttpResponse("Unsupported export format.", status=400)


def _visible_headers(task_columns):
    headers = ["Week window"]
    if not task_columns:
        return headers + ["Task routines"]
    for task in task_columns:
        name = task.name or "Task"
        code = (task.code or "").strip()
        headers.append(f"{name}\n{code}" if code else name)
    return headers


def _visible_matrix_rows(matrix_rows, search_query, task_status_filter):
    query = (search_query or "").strip().casefold()
    status_filter = task_status_filter if task_status_filter in {"all", "staffed", "partial", "open"} else "all"
    rows = []
    for row in matrix_rows:
        cells = row.get("cells", ())
        states = [cell.get("status", "not-planned") for cell in cells]
        planned = [state for state in states if state != "not-planned"]
        staffed = bool(planned) and all(state == "staffed" for state in planned)
        partial = "partial" in states or ("staffed" in states and "unassigned" in states)
        open_tasks = not planned or "unassigned" in states
        status_matches = (
            status_filter == "all"
            or (status_filter == "staffed" and staffed)
            or (status_filter == "partial" and partial)
            or (status_filter == "open" and open_tasks)
        )
        if not status_matches:
            continue

        names = _row_assignment_names(row)
        week_text = _week_label(row["start_date"], row["end_date"], row.get("plant"))
        searchable_text = " ".join((week_text, *names)).casefold()
        if query and query not in searchable_text:
            continue

        values = [week_text]
        if cells:
            values.extend(_cell_assignment_text(cell) for cell in cells)
        else:
            values.append("")
        rows.append(values)
    return rows


def _row_assignment_names(row):
    return [
        assignment.get("name", "")
        for cell in row.get("cells", ())
        for record in cell.get("task_records", ())
        for assignment in record.get("assignments", ())
        if assignment.get("name")
    ]


def _cell_assignment_text(cell):
    names = [
        assignment.get("name", "")
        for record in cell.get("task_records", ())
        for assignment in record.get("assignments", ())
        if assignment.get("name")
    ]
    return ", ".join(names)


def _week_label(start, end, plant):
    plant_name = plant.name if plant else ""
    return f"{_ordinal_day(start.day)}–{_ordinal_day(end.day)} {end:%b, %Y}\n{plant_name}"


def _ordinal_day(day):
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def _summary_line(scope_label, total_task_plans, weekly_assignment_count):
    details = [
        value for value in (
            scope_label,
            f"{total_task_plans} task plans",
            f"{weekly_assignment_count} weekly task owners",
        ) if value
    ]
    return " · ".join(details)


def _export_xlsx(rows, headers, filename, month_label, summary, *, has_weeks, scope_issue, empty_message):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Weekly Tasks"
    sheet.sheet_view.showGridLines = False
    last_column = len(headers)
    last_letter = get_column_letter(last_column)
    sheet.merge_cells(f"A1:{last_letter}1")
    sheet["A1"] = "Weekly Tasks · Laboratory Routine Workplan"
    sheet["A1"].font = Font(name="Aptos Display", size=10, bold=True, color="177393")
    sheet["A1"].alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 20
    sheet.merge_cells(f"A2:{last_letter}2")
    sheet["A2"] = f"Task schedule for {month_label}"
    sheet["A2"].font = Font(name="Aptos Display", size=16, bold=True, color="182230")
    sheet["A2"].alignment = Alignment(vertical="center")
    sheet.row_dimensions[2].height = 27
    sheet.merge_cells(f"A3:{last_letter}3")
    sheet["A3"] = summary
    sheet["A3"].font = Font(name="Aptos", size=9, color="526777")
    sheet["A3"].alignment = Alignment(vertical="center", wrap_text=True)

    header_fill = PatternFill("solid", fgColor="15536A")
    header_border = Border(bottom=Side(style="medium", color="E8B971"))
    body_border = Border(
        left=Side(style="thin", color="CBD5DF"),
        right=Side(style="thin", color="CBD5DF"),
        top=Side(style="thin", color="CBD5DF"),
        bottom=Side(style="thin", color="CBD5DF"),
    )
    body_start = 4
    if scope_issue:
        sheet.merge_cells(start_row=4, start_column=1, end_row=4, end_column=last_column)
        sheet.cell(4, 1, empty_message)
        sheet.cell(4, 1).font = Font(name="Aptos", size=10, bold=True, color="9A3412")
        sheet.cell(4, 1).fill = PatternFill("solid", fgColor="FFF4E5")
        sheet.cell(4, 1).alignment = Alignment(vertical="center", wrap_text=True)
        sheet.row_dimensions[4].height = 36
    else:
        for column, label in enumerate(headers, start=1):
            cell = sheet.cell(4, column, label)
            cell.font = Font(name="Aptos", size=9, bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = header_border
        sheet.row_dimensions[4].height = 36
        row_number = 5
        if not has_weeks:
            sheet.append(["No weeks"] + [""] * (last_column - 1))
            sheet.merge_cells(start_row=row_number, start_column=1, end_row=row_number, end_column=last_column)
            sheet.cell(row_number, 1).font = Font(name="Aptos", size=9, color="526777")
            sheet.cell(row_number, 1).alignment = Alignment(vertical="center")
        else:
            for row_index, values in enumerate(rows):
                sheet.append(values)
                row_number += 1
                for cell in sheet[row_number]:
                    cell.font = Font(name="Aptos", size=9, color="1D2939")
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
                    cell.border = body_border
                    if row_index % 2:
                        cell.fill = PatternFill("solid", fgColor="F0F5F7")
                sheet.cell(row_number, 1).font = Font(name="Aptos", size=9, bold=True, color="173B4B")

    sheet.column_dimensions["A"].width = 28
    for column in range(2, last_column + 1):
        sheet.column_dimensions[get_column_letter(column)].width = 28
    if not scope_issue:
        sheet.freeze_panes = "B5"
        if has_weeks and rows:
            sheet.auto_filter.ref = f"A4:{last_letter}{max(4 + len(rows), 4)}"
        sheet.print_title_rows = "1:4"
    sheet.print_area = f"A1:{last_letter}{max(sheet.max_row, 4)}"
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


def _export_pdf(rows, headers, filename, month_label, summary, *, has_weeks, scope_issue, empty_message):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    output = BytesIO()
    page_size = landscape(A4)
    available_width = page_size[0] - 18 * mm
    document = SimpleDocTemplate(
        output,
        pagesize=page_size,
        leftMargin=9 * mm,
        rightMargin=9 * mm,
        topMargin=9 * mm,
        bottomMargin=10 * mm,
        title=f"Weekly Tasks · {month_label}",
    )
    styles = getSampleStyleSheet()
    eyebrow_style = ParagraphStyle(
        "WeeklyTasksEyebrow", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=7, leading=9, textColor=colors.HexColor("#177393"), spaceAfter=2,
    )
    title_style = ParagraphStyle(
        "WeeklyTasksTitle", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=14, leading=17, textColor=colors.HexColor("#182230"), spaceAfter=3,
    )
    scope_style = ParagraphStyle(
        "WeeklyTasksScope", parent=styles["Normal"], fontSize=7.5, leading=9,
        textColor=colors.HexColor("#526777"), spaceAfter=6,
    )
    cell_style = ParagraphStyle(
        "WeeklyTasksCell", parent=styles["BodyText"], fontSize=6.5, leading=8,
        textColor=colors.HexColor("#182230"), spaceAfter=0,
    )
    header_style = ParagraphStyle(
        "WeeklyTasksHeader", parent=cell_style, alignment=TA_CENTER,
        fontName="Helvetica-Bold", fontSize=6.2, leading=7, textColor=colors.white,
    )
    story = [
        Paragraph("WEEKLY TASKS · LABORATORY ROUTINE WORKPLAN", eyebrow_style),
        Paragraph(f"Task schedule for {escape(month_label)}", title_style),
        Paragraph(escape(summary), scope_style),
    ]

    def paragraph(value, style=cell_style):
        return Paragraph(escape(str(value or "")).replace("\n", "<br/>"), style)

    if scope_issue:
        message = Table([[paragraph(empty_message)]], colWidths=[available_width])
        message.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FFF4E5")),
            ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#E8B971")),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#9A3412")),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        story.append(message)
    else:
        data = [[paragraph(label, header_style) for label in headers]]
        if not has_weeks:
            data.append([paragraph("No weeks")] + [""] * (len(headers) - 1))
        else:
            data.extend([[paragraph(value) for value in row] for row in rows])
        task_count = max(1, len(headers) - 1)
        first_width = min(48 * mm, available_width * 0.28)
        remaining_width = available_width - first_width
        widths = [first_width] + [remaining_width / task_count] * task_count
        table = Table(data, repeatRows=1, colWidths=widths, hAlign="LEFT")
        table_styles = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#15536A")),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#B8C7D1")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3.5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ]
        for row_index in range(1, len(data)):
            if row_index % 2 == 0:
                table_styles.append(("BACKGROUND", (0, row_index), (-1, row_index), colors.HexColor("#F0F5F7")))
        if not has_weeks:
            table_styles.append(("SPAN", (0, 1), (-1, 1)))
        table.setStyle(TableStyle(table_styles))
        story.append(table)

    document.build(story)
    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    return response


def _export_docx(rows, headers, filename, month_label, summary, *, has_weeks, scope_issue, empty_message):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    document = Document()
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width = Inches(11)
    section.page_height = Inches(8.5)
    section.left_margin = Inches(0.35)
    section.right_margin = Inches(0.35)
    section.top_margin = Inches(0.4)
    section.bottom_margin = Inches(0.4)

    eyebrow = document.add_paragraph("WEEKLY TASKS · LABORATORY ROUTINE WORKPLAN")
    for run in eyebrow.runs:
        run.bold = True
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(23, 115, 147)
    title = document.add_heading(f"Task schedule for {month_label}", level=1)
    for run in title.runs:
        run.font.size = Pt(15)
        run.font.color.rgb = RGBColor(24, 34, 48)
    subtitle = document.add_paragraph(summary)
    for run in subtitle.runs:
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(82, 103, 119)

    def shade_cell(cell, fill):
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), fill)
        cell._tc.get_or_add_tcPr().append(shading)

    if scope_issue:
        message = document.add_paragraph(empty_message)
        for run in message.runs:
            run.bold = True
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(154, 52, 18)
    else:
        table = document.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False
        available_width = 10.3
        week_width = 1.55
        task_width = (available_width - week_width) / max(1, len(headers) - 1)
        widths = [week_width] + [task_width] * (len(headers) - 1)
        header_row = table.rows[0]
        header_properties = header_row._tr.get_or_add_trPr()
        repeat_header = OxmlElement("w:tblHeader")
        repeat_header.set(qn("w:val"), "true")
        header_properties.append(repeat_header)
        for index, label in enumerate(headers):
            cell = header_row.cells[index]
            cell.text = label
            cell.width = Inches(widths[index])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            shade_cell(cell, "15536A")
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.bold = True
                    run.font.size = Pt(7)
                    run.font.color.rgb = RGBColor(255, 255, 255)

        if not has_weeks:
            cells = table.add_row().cells
            merged = cells[0].merge(cells[-1])
            merged.text = "No weeks"
            merged.width = Inches(available_width)
            for run in merged.paragraphs[0].runs:
                run.font.size = Pt(8)
                run.font.color.rgb = RGBColor(82, 103, 119)
        else:
            for row_index, values in enumerate(rows):
                cells = table.add_row().cells
                for index, value in enumerate(values):
                    cell = cells[index]
                    cell.text = value
                    cell.width = Inches(widths[index])
                    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                    if row_index % 2:
                        shade_cell(cell, "F0F5F7")
                    for paragraph in cell.paragraphs:
                        for run in paragraph.runs:
                            run.font.size = Pt(7)
                            if index == 0:
                                run.bold = True
                                run.font.color.rgb = RGBColor(23, 59, 75)

    output = BytesIO()
    document.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}.docx"'
    return response
