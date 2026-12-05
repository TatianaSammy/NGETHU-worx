from __future__ import annotations

import io
import math
import unicodedata

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from ca.models import CHEMICAL_INSPECTION_CHECKLIST


INK = colors.HexColor("#14263b")
MUTED = colors.HexColor("#60748a")
TEAL = colors.HexColor("#087f91")
PANEL = colors.HexColor("#f3f7fb")
LINE = colors.HexColor("#d5e0e9")
RED = colors.HexColor("#b63132")
GREEN = colors.HexColor("#17845b")
AMBER = colors.HexColor("#a76a12")


def _plain(value, fallback="—"):
    if value is None or value == "":
        return fallback
    value = str(value).replace("±", "+/-").replace("×", "x").replace("·", "-").replace("Δ", "diff")
    return unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii") or fallback


def _user_label(user):
    if user is None:
        return "—"
    return _plain(user.get_full_name().strip() or user.get_username())


def _date(value, fmt="%d %b %Y"):
    return value.strftime(fmt) if value else "—"


def _wrapped(c, value, x, y, width, *, font="Helvetica", size=7, color=INK, leading=None, max_lines=2):
    lines = simpleSplit(_plain(value), font, size, width)[:max_lines]
    c.setFont(font, size)
    c.setFillColor(color)
    line_height = leading or size + 2
    for index, line in enumerate(lines):
        c.drawString(x, y - index * line_height, line)
    return len(lines) * line_height


def _card(c, x, y, width, height, title, accent=TEAL):
    c.setFillColor(colors.white)
    c.setStrokeColor(LINE)
    c.roundRect(x, y, width, height, 7, stroke=1, fill=1)
    c.setFillColor(accent)
    c.roundRect(x, y + height - 4, width, 4, 2, stroke=0, fill=1)
    c.setFillColor(INK)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(x + 10, y + height - 17, _plain(title))


def _field(c, label, value, x, y, width, *, value_size=7.4):
    c.setFillColor(MUTED)
    c.setFont("Helvetica-Bold", 5.8)
    c.drawString(x, y, _plain(label).upper())
    _wrapped(c, value, x, y - 10, width, font="Helvetica-Bold", size=value_size, leading=value_size + 1, max_lines=2)


def _fit(value, width, font, size):
    value = _plain(value)
    if stringWidth(value, font, size) <= width:
        return value
    while value and stringWidth(value + "...", font, size) > width:
        value = value[:-1]
    return value + "..." if value else "..."


def _inspection_failures(inspection, samples):
    labels = dict(CHEMICAL_INSPECTION_CHECKLIST)
    reasons = [labels[key] for key in inspection.failed_criteria if key in labels]
    if inspection.observed_package_count != inspection.package_count:
        reasons.append(
            f"Package count differs: {inspection.observed_package_count or 'not recorded'} observed; "
            f"{inspection.package_count} expected"
        )
    if not inspection.manufacturer_batch_number:
        reasons.append("Manufacturer batch number is missing")
    if not inspection.observed_storage_conditions:
        reasons.append("Storage conditions are missing")
    today = timezone.localtime(inspection.completed_at).date() if inspection.completed_at else None
    if not (
        inspection.manufacture_date
        and inspection.expiry_date
        and inspection.manufacture_date <= inspection.expiry_date
        and (today is None or inspection.manufacture_date <= today)
        and (today is None or inspection.expiry_date >= today)
    ):
        reasons.append("Manufacture or expiry date is invalid")
    reasons.extend(
        f"Package {sample.package_number} weight is outside the allowed tolerance"
        for sample in samples
        if sample.within_tolerance is False
    )
    return list(dict.fromkeys(reasons))


def committee_inspection_report_context(batch, inspection):
    samples = list(inspection.samples.order_by("package_number"))
    checklist_labels = dict(CHEMICAL_INSPECTION_CHECKLIST)
    checklist = [
        {
            "label": checklist_labels.get(key, key.replace("_", " ").title()),
            "result": inspection.checklist_results.get(key, "NOT RECORDED"),
        }
        for key, _label in CHEMICAL_INSPECTION_CHECKLIST
    ]
    members = list(inspection.committee_members.order_by("last_name", "first_name", "pk"))
    reviewed_at = inspection.reviewed_at
    return {
        "batch": batch,
        "inspection": inspection,
        "samples": samples,
        "checklist": checklist,
        "failure_reasons": _inspection_failures(inspection, samples),
        "committee_members": members,
        "completed_by_label": _user_label(inspection.completed_by),
        "reviewed_by_label": _user_label(inspection.reviewed_by),
        "reviewed_at_local": reviewed_at,
        "completed_at_local": inspection.completed_at,
        "generated_at": timezone.localtime(),
        "chemical_label": " ".join(
            part for part in (
                getattr(batch.chemical, "name", ""),
                getattr(batch.chemical, "grade", ""),
            ) if part
        ),
        "package_quantity": getattr(batch, "package_quantity_display", "") or (
            f"{batch.package_count or '—'} packages · {batch.quantity_received or '—'} {batch.unit}"
        ),
        "inspection_failure_labels": _inspection_failures(inspection, samples),
    }


def build_committee_inspection_pdf(batch, inspection):
    output = io.BytesIO()
    page_width, page_height = landscape(A4)
    c = canvas.Canvas(output, pagesize=(page_width, page_height), pageCompression=1)
    c.setTitle(f"Committee inspection report - {batch.sample_id}")
    c.setAuthor("NCWSC Water Quality Management System")
    margin = 27
    width = page_width - 2 * margin

    c.setFillColor(colors.HexColor("#edf3f8"))
    c.rect(0, 0, page_width, page_height, stroke=0, fill=1)
    c.setFillColor(INK)
    c.roundRect(margin, page_height - 62, width, 48, 8, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#54d5df"))
    c.circle(margin + 19, page_height - 38, 5, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 7)
    c.drawString(margin + 32, page_height - 33, "NCWSC  /  WATER QUALITY MANAGEMENT SYSTEM")
    c.setFont("Helvetica-Bold", 15)
    c.drawString(margin + 32, page_height - 51, "Committee inspection report")
    c.setFillColor(colors.HexColor("#ffb8b5"))
    c.roundRect(page_width - margin - 105, page_height - 51, 92, 24, 7, stroke=0, fill=1)
    c.setFillColor(RED)
    c.setFont("Helvetica-Bold", 9)
    c.drawCentredString(page_width - margin - 59, page_height - 42, "FAILED  /  REVIEW")
    c.setFillColor(MUTED)
    c.setFont("Helvetica", 6.2)
    c.drawRightString(page_width - margin - 8, page_height - 60, "CONTROLLED WORKFLOW RECORD  /  PAGE 1 / 1")

    batch_y, batch_h = page_height - 126, 56
    _card(c, margin, batch_y, width, batch_h, "BATCH IDENTITY", TEAL)
    batch_values = [
        ("Sample / batch reference", batch.sample_id),
        ("Chemical / grade", f"{batch.chemical.name} / {getattr(batch.chemical, 'grade', '') or '—'}"),
        ("Supplier", getattr(batch.supplier, "name", "—")),
        ("Treatment plant", getattr(batch.treatment_plant, "name", "—")),
        ("Delivery note", batch.delivery_note_number),
        ("Received / quantity", f"{_date(batch.received_date)}  ·  {batch.quantity_received or '—'} {batch.unit}"),
    ]
    col_width = (width - 24) / 3
    for index, (label, value) in enumerate(batch_values):
        row, col = divmod(index, 3)
        _field(c, label, value, margin + 12 + col * col_width, batch_y + 29 - row * 17, col_width - 10, value_size=7)

    inspection_y, inspection_h = batch_y - 76, 68
    _card(c, margin, inspection_y, width, inspection_h, f"INSPECTION ATTEMPT {inspection.attempt}  ·  COMPLETED {_date(inspection.completed_at)}", AMBER)
    inspection_fields = [
        ("Vehicle registration", inspection.vehicle_registration),
        ("Delivery seal", inspection.vehicle_seal_number or "Not recorded"),
        ("Manufacturer batch", inspection.manufacturer_batch_number),
        ("Manufacture / expiry", f"{_date(inspection.manufacture_date)} / {_date(inspection.expiry_date)}"),
        ("Packages counted", f"{inspection.observed_package_count or '—'} observed / {inspection.package_count} expected"),
        ("Declared weight / tolerance", f"{inspection.declared_package_weight} / ±{inspection.weight_tolerance} {batch.unit}"),
        ("Storage conditions", inspection.observed_storage_conditions),
        ("Inspection labels", f"Expiry label: {getattr(inspection.expiry_label_attachment, 'name', '') or '—'}  ·  Batch number label: {getattr(inspection.batch_number_label_attachment, 'name', '') or '—'}"),
    ]
    ins_col = (width - 24) / 4
    for index, (label, value) in enumerate(inspection_fields):
        row, col = divmod(index, 4)
        _field(c, label, value, margin + 12 + col * ins_col, inspection_y + 45 - row * 25, ins_col - 8, value_size=6.6)

    checklist_y, checklist_h = inspection_y - 119, 111
    _card(c, margin, checklist_y, width, checklist_h, "INSPECTION FORM  /  CHECKLIST RESULTS", TEAL)
    checklist_labels = dict(CHEMICAL_INSPECTION_CHECKLIST)
    checklist_count = len(CHEMICAL_INSPECTION_CHECKLIST)
    half = math.ceil(checklist_count / 2)
    col_gap = 16
    checklist_col_width = (width - 32 - col_gap) / 2
    row_height = 15
    for index, (key, fallback_label) in enumerate(CHEMICAL_INSPECTION_CHECKLIST):
        col = 0 if index < half else 1
        row = index if col == 0 else index - half
        x = margin + 12 + col * (checklist_col_width + col_gap)
        y = checklist_y + checklist_h - 31 - row * row_height
        result = inspection.checklist_results.get(key, "NOT RECORDED")
        result_color = RED if result == "FAIL" else GREEN if result == "PASS" else AMBER
        c.setFillColor(result_color)
        c.circle(x + 3, y + 1.5, 2.2, stroke=0, fill=1)
        c.setFillColor(INK)
        c.setFont("Helvetica", 6.7)
        label = _plain(checklist_labels.get(key, fallback_label))
        c.drawString(x + 9, y, c.stringWidth(label, "Helvetica", 6.7) > checklist_col_width - 58 and label[:62] + "..." or label)
        c.setFillColor(result_color)
        c.setFont("Helvetica-Bold", 6.2)
        c.drawRightString(x + checklist_col_width - 2, y, _plain(result))

    samples = list(inspection.samples.order_by("package_number"))
    sample_columns = 5
    rows_per_column = max(1, math.ceil(len(samples) / sample_columns))
    sample_y, sample_h = checklist_y - 101, 93
    _card(
        c,
        margin,
        sample_y,
        width,
        sample_h,
        f"SYSTEMATIC RANDOM SAMPLE  /  START P{inspection.random_start}  /  INTERVAL {inspection.sampling_interval}  /  {len(samples)} OF {inspection.package_count} PACKAGES  /  ±{inspection.weight_tolerance} {batch.unit}",
        TEAL,
    )
    available_height = sample_h - 30
    row_height = min(9.4, available_height / rows_per_column)
    sample_font = max(2.7, min(6.4, row_height - 1.2))
    sample_col_width = (width - 24) / sample_columns
    for index, sample in enumerate(samples):
        col = index // rows_per_column
        row = index % rows_per_column
        x = margin + 12 + col * sample_col_width
        y = sample_y + sample_h - 29 - row * row_height
        measured = str(sample.measured_weight) if sample.measured_weight is not None else "not recorded"
        difference = "—" if sample.weight_difference is None else f"{sample.weight_difference:+}"
        result = "PASS" if sample.within_tolerance else "FAIL" if sample.within_tolerance is False else "PENDING"
        result_color = GREEN if result == "PASS" else RED if result == "FAIL" else AMBER
        entry = f"P{sample.package_number:02d}  {sample.declared_weight}>{measured}  d{difference}"
        c.setFillColor(INK)
        c.setFont("Helvetica", sample_font)
        c.drawString(x, y, _fit(entry, sample_col_width - 34, "Helvetica", sample_font))
        c.setFillColor(result_color)
        c.setFont("Helvetica-Bold", sample_font)
        c.drawRightString(x + sample_col_width - 3, y, result)
    if not samples:
        c.setFillColor(MUTED)
        c.setFont("Helvetica-Oblique", 7)
        c.drawString(margin + 12, sample_y + 46, "No package sample records were available for this inspection.")

    disposition_y, disposition_h = sample_y - 77, 69
    _card(c, margin, disposition_y, width, disposition_h, "FAILURE SUMMARY  /  SUPPLY CHAIN DISPOSITION", RED)
    failures = _inspection_failures(inspection, samples)
    split = (width - 36) / 2
    left_x = margin + 12
    right_x = margin + 24 + split
    c.setFillColor(MUTED)
    c.setFont("Helvetica-Bold", 5.8)
    c.drawString(left_x, disposition_y + disposition_h - 28, "INSPECTION NOTES")
    _wrapped(c, inspection.inspection_notes or "No additional inspection notes.", left_x, disposition_y + disposition_h - 40, split - 10, size=6.4, leading=8, max_lines=3)
    failure_line = "; ".join(failures)
    if failure_line:
        _wrapped(c, "Failed criteria: " + failure_line, left_x, disposition_y + 14, split - 10, font="Helvetica-Bold", size=5.5, color=RED, leading=7, max_lines=2)
    reviewer = _user_label(inspection.reviewed_by)
    if inspection.reviewed_at:
        decision = inspection.get_supply_chain_decision_display() or inspection.supply_chain_decision
        review_summary = f"{decision} · {reviewer} · {_date(inspection.reviewed_at)}"
        review_note = inspection.supply_chain_remarks
    else:
        review_summary = "Pending Supply Chain manager review"
        review_note = "The failed inspection is routed for a documented decision."
    c.setFillColor(MUTED)
    c.setFont("Helvetica-Bold", 5.8)
    c.drawString(right_x, disposition_y + disposition_h - 28, "REVIEW DECISION")
    _wrapped(c, review_summary, right_x, disposition_y + disposition_h - 40, split - 10, font="Helvetica-Bold", size=7, max_lines=1)
    _wrapped(c, review_note, right_x, disposition_y + disposition_h - 52, split - 10, size=6.2, color=MUTED, leading=7, max_lines=2)

    c.setFillColor(MUTED)
    c.setFont("Helvetica", 6)
    members = ", ".join(_user_label(member) for member in inspection.committee_members.all()) or "No committee member list recorded"
    submitted = f"Submitted by {_user_label(inspection.completed_by)} · {_date(inspection.completed_at, '%d %b %Y %H:%M') if inspection.completed_at else '—'}"
    c.drawString(margin, 47, _plain(submitted))
    member_text = "Committee: " + members
    c.drawString(margin, 37, _plain(member_text[:170] + ("..." if len(member_text) > 170 else "")))
    c.setFillColor(TEAL)
    c.setFont("Helvetica-Bold", 6.2)
    c.drawRightString(page_width - margin, 37, f"GENERATED {_date(timezone.localtime(), '%d %b %Y %H:%M')}")

    c.showPage()
    c.save()
    return output.getvalue()
