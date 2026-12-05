"""Celery background tasks & automated alert dispatchers for WSP Operations."""

from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

logger = logging.getLogger(__name__)


def _dispatch_wsp_websocket_alert(title: str, message: str, priority: str = "high"):
    """Best-effort alert dispatch via existing alerts websocket helper."""
    try:
        from alerts.tasks import send_websocket_notification
        send_websocket_notification(message=message, title=title, priority=priority)
    except Exception as exc:
        logger.warning("WSP websocket alert fallback skipped: %s", exc)


@shared_task(name="wsp.send_shift_chemical_flow_report")
def send_shift_chemical_flow_report(
    treatment_plant: str = "Ngethu",
    shift_name: str = "Day",
    recipients: list[str] | None = None,
):
    """Compile chemical flow readings for the active shift and email/notify Section Head."""
    from .models_ops import ChemicalFlowLog

    today = timezone.localdate()
    logs = list(
        ChemicalFlowLog.objects.filter(
            treatment_plant_name=treatment_plant,
            shift_name=shift_name,
            log_date=today,
        ).order_by("hour_slot")
    )
    lines = [
        f"NCWSC WSP Shift Chemical Flow Summary — {treatment_plant} ({shift_name} Shift, {today})",
        "",
    ]
    for row in logs:
        conf = "Confirmed (2-hr)" if row.supervisor_confirmed else "Pending Verification"
        lines.append(
            f"- {row.hour_slot:02d}:00 | {row.get_chemical_type_display()} | "
            f"{row.flow_rate_l_hr} L/hr ({row.get_measurement_method_display()}) [{conf}]"
        )
    if not logs:
        lines.append("No hourly flow logs recorded for this shift yet.")

    body = "\n".join(lines)
    to_list = recipients or [getattr(settings, "DEFAULT_FROM_EMAIL", "wsp@nairobiwater.co.ke")]
    sent = 0
    try:
        send_mail(
            subject=f"[WSP] Chemical Flow Shift Summary — {treatment_plant} ({shift_name})",
            message=body,
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@nairobiwater.co.ke"),
            recipient_list=to_list,
            fail_silently=True,
        )
        sent = len(to_list)
    except Exception as exc:
        logger.warning("Shift chemical flow email failed: %s", exc)

    ChemicalFlowLog.objects.filter(id__in=[r.id for r in logs]).update(
        shift_report_emailed_at=timezone.now()
    )
    _dispatch_wsp_websocket_alert(
        title=f"Shift Flow Summary: {treatment_plant}",
        message=f"{shift_name} shift chemical flow summary compiled ({len(logs)} hourly entries).",
        priority="medium",
    )
    return {"logs_count": len(logs), "emails_dispatched": sent}


@shared_task(name="wsp.send_weekly_optimization_reminder")
def send_weekly_optimization_reminder():
    """Weekly notification reminding Chemists to complete Jar, pH Adj & Chlorine Demand tests."""
    msg = (
        "Weekly WSP Process Optimization Reminder: Please log this week's Jar Tests, "
        "pH Adjustment Tests, and Chlorine Demand Tests per phase against monthly targets."
    )
    _dispatch_wsp_websocket_alert(
        title="Weekly Process Optimization Reminder (Chemists)",
        message=msg,
        priority="high",
    )
    return {"status": "sent", "timestamp": timezone.now().isoformat()}


@shared_task(name="wsp.check_equipment_calibration_alerts")
def check_equipment_calibration_alerts():
    """Alert on QAC equipment failures, calibration due within 14 days, or low lab chemical stock."""
    from .models_ops import WSPEquipmentStatus, WSPChemicalStock

    soon = timezone.localdate() + timedelta(days=14)
    qac_issues = WSPEquipmentStatus.objects.filter(qac_failure_flag=True).count()
    cal_due = WSPEquipmentStatus.objects.filter(next_calibration_date__lte=soon).count()
    low_stock = [s for s in WSPChemicalStock.objects.all() if s.is_low_stock]

    if qac_issues or cal_due or low_stock:
        _dispatch_wsp_websocket_alert(
            title="WSP Lab Equipment & Stock Alert",
            message=(
                f"{qac_issues} QAC failures, {cal_due} calibration due (<=14d), "
                f"{len(low_stock)} chemical reagents below ideal stock."
            ),
            priority="high",
        )
    return {"qac_issues": qac_issues, "calibration_due": cal_due, "low_stock": len(low_stock)}
