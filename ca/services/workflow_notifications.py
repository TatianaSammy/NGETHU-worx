"""Permission-aware, plant-scoped CA reminders and SLA escalation."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from ca.models import (
    ChemicalAnalysisProcess,
    ChemicalAnalysisRequest,
    ChemicalBatch,
    ChemicalWorkflowAlert,
)

logger = logging.getLogger(__name__)


def _eligible_users(batch, permissions):
    User = get_user_model()
    users = User.objects.filter(is_active=True)
    if batch.treatment_plant_id:
        users = users.filter(
            Q(assigned_treatment_plant_id=batch.treatment_plant_id) | Q(is_superuser=True)
        )
    recipients = []
    for user in users.iterator(chunk_size=200):
        if user.is_superuser or any(user.has_perm(permission) for permission in permissions):
            recipients.append(user)
    return recipients


@transaction.atomic
def create_workflow_alert(
    *, batch, alert_type, title, message, url, severity="medium", dedupe_key,
    permissions, request=None, exclude_user_ids=(),
):
    created = []
    excluded_ids = {int(value) for value in (exclude_user_ids or ()) if value is not None}
    for recipient in _eligible_users(batch, permissions):
        if recipient.pk in excluded_ids:
            continue
        alert, was_created = ChemicalWorkflowAlert.objects.get_or_create(
            recipient=recipient,
            dedupe_key=str(dedupe_key),
            defaults={
                "batch": batch,
                "analysis_request": request,
                "alert_type": str(alert_type),
                "title": str(title)[:180],
                "message": str(message),
                "url": str(url),
                "severity": str(severity).lower(),
            },
        )
        if was_created:
            created.append(alert)
    if created:
        try:
            from ca.signals import broadcast_dashboard_event

            transaction.on_commit(lambda: broadcast_dashboard_event(
                "chemical_workflow_alert",
                {
                    "alert_ids": [item.pk for item in created],
                    "batch_id": batch.pk,
                    "alert_type": alert_type,
                    "plant_id": batch.treatment_plant_id,
                },
            ))
        except Exception:
            logger.exception("Could not broadcast a CA workflow notification")
    return created


@transaction.atomic
def notify_inspection_committee(batch):
    """Deliver a receipt alert to every currently appointed plant committee member."""
    from ca.services.inspection_committee import inspection_committee_setup_errors

    setup_errors = inspection_committee_setup_errors(batch.treatment_plant_id)
    if setup_errors:
        from django.core.exceptions import ValidationError

        raise ValidationError(setup_errors)

    from ca.models import ChemicalInspectionCommitteeMember

    members = ChemicalInspectionCommitteeMember.objects.filter(
        treatment_plant_id=batch.treatment_plant_id,
        is_active=True,
        user__is_active=True,
    ).select_related("user")
    network = batch.treatment_plant.chemical_inspection_network
    inspection = batch.inspections.order_by("-attempt").first()
    sample_summary = (
        f"A 10% systematic random sample has been generated ({inspection.sample_count} packages). "
        if inspection else "The systematic random sample plan will be generated when inspection opens. "
    )
    attendance_guidance = (
        "Acknowledge this persistent notification from the treatment plant LAN to record your attendance. "
        if network.ip_restriction_enabled
        else "Acknowledge this persistent notification to record your attendance. "
    )
    created = []
    for appointment in members.iterator(chunk_size=100):
        alert, was_created = ChemicalWorkflowAlert.objects.get_or_create(
            recipient=appointment.user,
            dedupe_key=f"inspection-committee-receipt:{batch.pk}",
            defaults={
                "batch": batch,
                "alert_type": "ca_inspection_committee_receipt",
                "title": f"Inspection required · {batch.sample_id}",
                "message": (
                    f"{batch.chemical.name} consignment {batch.sample_id} has been received at "
                    f"{batch.treatment_plant}. {sample_summary}"
                    f"{attendance_guidance}The inspection checklist unlocks when at least two-thirds "
                    "of active committee members, excluding the secretary, have acknowledged their alerts. "
                    "The secretary must also acknowledge to submit the checklist."
                ),
                "url": f"/ca/batches/{batch.pk}/?stage=inspection",
                "severity": "high",
            },
        )
        if was_created:
            created.append(alert)

    if created:
        try:
            from ca.signals import broadcast_dashboard_event

            transaction.on_commit(lambda: broadcast_dashboard_event(
                "chemical_workflow_alert",
                {
                    "alert_ids": [item.pk for item in created],
                    "batch_id": batch.pk,
                    "alert_type": "ca_inspection_committee_receipt",
                    "plant_id": batch.treatment_plant_id,
                },
            ))
        except Exception:
            logger.exception("Could not broadcast an Inspection Committee receipt alert")
    return created


@transaction.atomic
def notify_unassigned_analysis_request(analysis_request):
    """Create or reopen assignment prompts until this request gets an analyst."""
    if (
        not getattr(analysis_request, "pk", None)
        or analysis_request.status != ChemicalAnalysisRequest.Status.PENDING
        or analysis_request.assigned_analysts.exists()
        or not analysis_request.batch_id
    ):
        return []
    batch = analysis_request.batch
    if batch is None:
        return []

    now = timezone.now()
    dedupe_key = f"assignment-pending:{analysis_request.pk}"
    message = (
        f"Assign an eligible Laboratory analyst rostered on the active Shift Control shift "
        f"to {batch.chemical.name} batch {batch.batch_number}."
        if batch.chemical_id else
        f"Assign an eligible Laboratory analyst rostered on the active Shift Control shift "
        f"to batch {batch.batch_number}."
    )
    changed = []
    reopened = []
    for recipient in _eligible_users(batch, ("ca.create_analysis_request",)):
        alert, created = ChemicalWorkflowAlert.objects.get_or_create(
            recipient=recipient,
            dedupe_key=dedupe_key,
            defaults={
                "batch": batch,
                "analysis_request": analysis_request,
                "alert_type": "ca_assignment_pending",
                "title": "Analysis request needs an analyst",
                "message": message,
                "url": f"/ca/requests/{analysis_request.pk}/assign-analyst/",
                "severity": "medium",
            },
        )
        if created:
            changed.append(alert)
        elif alert.acknowledged_at:
            ChemicalWorkflowAlert.objects.filter(pk=alert.pk).update(
                acknowledged_at=None,
                acknowledged_by=None,
                created_at=now,
                message=message,
            )
            alert.refresh_from_db()
            changed.append(alert)
            reopened.append(alert)
            try:
                from alerts.models import VoiceAlert

                VoiceAlert.objects.filter(source_key=f"ca-workflow:{alert.pk}").update(
                    repeat_due_at=None,
                    repeat_count=0,
                )
            except Exception:
                logger.exception("Could not reset CA assignment voice reminders for alert %s", alert.pk)

    if changed:
        try:
            from ca.signals import broadcast_dashboard_event

            transaction.on_commit(lambda: broadcast_dashboard_event(
                "chemical_workflow_alert",
                {
                    "alert_ids": [item.pk for item in changed],
                    "batch_id": batch.pk,
                    "alert_type": "ca_assignment_pending",
                    "plant_id": batch.treatment_plant_id,
                },
            ))
        except Exception:
            logger.exception("Could not broadcast a CA analyst assignment prompt")
    for alert in reopened:
        def queue_reopened_voice(alert_id=alert.pk):
            try:
                from alerts.models import AlertConfig
                from alerts.tasks import generate_voice_notification

                config_id = AlertConfig.objects.filter(
                    alert_type="ca_assignment_pending", active=True
                ).values_list("pk", flat=True).first()
                generate_voice_notification.delay(
                    message=alert.message,
                    title=alert.title,
                    source_key=f"ca-workflow:{alert_id}",
                    alert_config_id=config_id,
                    recipient_ids=[alert.recipient_id],
                )
            except Exception:
                logger.exception("Could not restart CA assignment voice alert %s", alert_id)

        transaction.on_commit(queue_reopened_voice)
    return changed


def close_workflow_alerts(queryset):
    """Close matching workflow alerts, stop voice repeats, and update live inboxes."""
    alerts = list(
        queryset.filter(acknowledged_at__isnull=True)
        .values_list("pk", "recipient_id")
    )
    if not alerts:
        return 0
    now = timezone.now()
    ids = [alert_id for alert_id, _recipient_id in alerts]
    ChemicalWorkflowAlert.objects.filter(pk__in=ids).update(acknowledged_at=now)
    try:
        from alerts.models import VoiceAlert

        VoiceAlert.objects.filter(source_key__in=[f"ca-workflow:{alert_id}" for alert_id in ids]).update(
            repeat_due_at=None
        )
    except Exception:
        logger.exception("Could not stop CA assignment voice reminders")

    def broadcast_cleared():
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer

            layer = get_channel_layer()
            if not layer:
                return
            for alert_id, recipient_id in alerts:
                async_to_sync(layer.group_send)(
                    f"user_{recipient_id}_alerts",
                    {
                        "type": "alert_acknowledged",
                        "id": f"ca_workflow_alert_{alert_id}",
                        "timestamp": now.isoformat(),
                    },
                )
        except Exception:
            logger.exception("Could not broadcast cleared CA workflow alerts")

    transaction.on_commit(broadcast_cleared)
    return len(alerts)


def clear_assignment_notifications(analysis_request):
    """Clear unassigned-request prompts and escalations after an analyst is assigned."""
    if not getattr(analysis_request, "pk", None):
        return 0
    if not analysis_request.assigned_analysts.exists():
        return 0
    return close_workflow_alerts(ChemicalWorkflowAlert.objects.filter(
        analysis_request=analysis_request,
        alert_type__in=("ca_assignment_pending", "ca_assignment_escalation"),
    ))


def _resolve_shift_and_date_for_analyst(*, analyst, plant_id, now=None):
    """Resolve the treatment-plant-scoped (Shift, roster_date) for an assignment."""
    from sc.models import Shift, ShiftAssignment
    from weeklytasks.models import DailyTaskAssignment

    local_now = timezone.localtime(now or timezone.now())
    today = local_now.date()
    current_time = local_now.time()

    active_shift = Shift.get_shift_for_time(local_now, treatment_plant=plant_id)
    active_date = None
    if active_shift is not None:
        active_date = (
            today - timedelta(days=1)
            if active_shift.extends_past_midnight and current_time < active_shift.end_time
            else today
        )
        if ShiftAssignment.objects.filter(
            staff_id=analyst.pk,
            shift_id=active_shift.pk,
            date=active_date,
            is_deleted=False,
            shift__is_deleted=False,
            shift__treatment_plant_id=plant_id,
        ).exclude(attendance_status=ShiftAssignment.ATTENDANCE_ABSENT).exists():
            return active_shift, active_date

    yesterday = today - timedelta(days=1)
    for candidate in (
        ShiftAssignment.objects.filter(
            staff_id=analyst.pk,
            date=yesterday,
            is_deleted=False,
            shift__is_deleted=False,
            shift__treatment_plant_id=plant_id,
        )
        .exclude(attendance_status=ShiftAssignment.ATTENDANCE_ABSENT)
        .select_related("shift")
    ):
        if candidate.shift.extends_past_midnight and current_time < candidate.shift.end_time:
            return candidate.shift, candidate.date

    today_assignment = (
        ShiftAssignment.objects.filter(
            staff_id=analyst.pk,
            date=today,
            is_deleted=False,
            shift__is_deleted=False,
            shift__treatment_plant_id=plant_id,
        )
        .exclude(attendance_status=ShiftAssignment.ATTENDANCE_ABSENT)
        .select_related("shift")
        .order_by("shift__start_time", "pk")
        .first()
    )
    if today_assignment is not None:
        return today_assignment.shift, today_assignment.date

    if active_shift is not None:
        return active_shift, active_date

    daily_task = (
        DailyTaskAssignment.objects.filter(
            user_id=analyst.pk,
            date=today,
            task__treatment_plant_id=plant_id,
            shift__isnull=False,
            shift__is_deleted=False,
            shift__treatment_plant_id=plant_id,
        )
        .select_related("shift")
        .first()
    )
    if daily_task is not None:
        return daily_task.shift, daily_task.date

    return None, None


def _scheduled_section_users_for_shift(*, plant_id, section_id, shift, shift_date, now):
    """Return active users scheduled in section_id on shift & shift_date for plant_id."""
    from sc.models import AnnualLeave, ShiftAssignment, ShiftSupervisor

    if not (plant_id and section_id and shift and shift_date):
        return []

    User = get_user_model()
    unavailable_ids = set(
        AnnualLeave.objects.filter(
            treatment_plant_id=plant_id,
            status__in=AnnualLeave.UNAVAILABLE_STATUSES,
            start_date__lte=shift_date,
            end_date__gte=shift_date,
        ).values_list("staff_id", flat=True)
    )
    recipient_ids = set(
        ShiftAssignment.objects.filter(
            shift_id=shift.pk,
            date=shift_date,
            is_deleted=False,
            shift__is_deleted=False,
            shift__treatment_plant_id=plant_id,
            staff__is_active=True,
            staff__assigned_treatment_plant_id=plant_id,
            staff__section_id=section_id,
        )
        .exclude(attendance_status=ShiftAssignment.ATTENDANCE_ABSENT)
        .exclude(staff_id__in=unavailable_ids)
        .values_list("staff_id", flat=True)
    )
    recipient_ids.update(
        ShiftAssignment.objects.filter(
            shift_id=shift.pk,
            date=shift_date,
            is_deleted=False,
            shift__is_deleted=False,
            shift__treatment_plant_id=plant_id,
            staff__section_id=section_id,
            temp_supervisor__is_active=True,
            temp_supervisor__assigned_treatment_plant_id=plant_id,
            temp_supervisor__section_id=section_id,
            temp_supervisor_start__lte=now,
            temp_supervisor_end__gte=now,
        )
        .exclude(temp_supervisor_id__in=unavailable_ids)
        .values_list("temp_supervisor_id", flat=True)
    )
    designated_sup = ShiftSupervisor.get_active_supervisor(
        treatment_plant_id=plant_id,
        section_id=section_id,
        shift_id=shift.pk,
        assignment_date=shift_date,
    )
    if (
        designated_sup is not None
        and designated_sup.is_active
        and designated_sup.assigned_treatment_plant_id == plant_id
        and designated_sup.section_id == section_id
        and designated_sup.pk not in unavailable_ids
    ):
        recipient_ids.add(designated_sup.pk)
    if not recipient_ids:
        return []
    return list(
        User.objects.filter(
            pk__in=recipient_ids,
            is_active=True,
            assigned_treatment_plant_id=plant_id,
            section_id=section_id,
        ).order_by("pk")
    )


def analyst_target_url_for_request(analysis_request, *, user=None):
    """Return the active workflow destination for an assigned/reassigned analyst."""
    if not getattr(analysis_request, "pk", None):
        return "/ca/"
    batch = getattr(analysis_request, "batch", None)
    if not batch:
        return reverse("ca:request-detail", kwargs={"pk": analysis_request.pk})

    process = ChemicalAnalysisProcess.objects.filter(analysis_request=analysis_request).first()
    if process is None:
        process = ChemicalAnalysisProcess.objects.filter(batch_id=batch.pk).first()
    if process is not None:
        preferred_order = {
            "checklist": 0,
            "start_analysis": 1,
            "record_result": 2,
            "retest": 3,
            "retest_result": 4,
            "retest_input": 5,
            "complete_retest": 6,
        }
        active_tasks = [
            task
            for task in process.task_set.filter(status__in=("NEW", "ASSIGNED", "STARTED"))
            if getattr(getattr(task, "flow_task", None), "name", "") in preferred_order
        ]
        active_tasks.sort(key=lambda t: (preferred_order[t.flow_task.name], t.pk))
        for task in active_tasks:
            node = task.flow_task
            node_name = node.name
            if node_name in {"checklist", "start_analysis", "record_result"}:
                return reverse(
                    "ca:batch-workflow-action",
                    kwargs={"pk": batch.pk, "node_name": node_name},
                )
            try:
                if user is not None and task.owner_id == user.pk and node.can_execute(user, task):
                    return reverse(
                        f"ca:chemicalanalysis:{node_name}:execute",
                        args=[process.pk, task.pk],
                    )
                return reverse(
                    "ca:batch-task-claim",
                    kwargs={"pk": batch.pk, "task_pk": task.pk},
                )
            except (AttributeError, NoReverseMatch, PermissionError, TypeError):
                continue

        from ca.workflow_ui import next_stage_key

        return f"{reverse('ca:batch-detail', kwargs={'pk': batch.pk})}?stage={next_stage_key(process)}"

    return f"{reverse('ca:batch-detail', kwargs={'pk': batch.pk})}?stage=analysis"


@transaction.atomic
def notify_analyst_assignment(analysis_request, *, now=None):
    """Create persistent assignment notifications visible to scheduled shift/section peers.

    Recipients include every assigned analyst (plant-scoped) and all active users
    scheduled on the resolved shift in the analyst's section at the batch's
    treatment plant. Only an assigned/reassigned analyst may open or acknowledge
    the alert.
    """
    if not getattr(analysis_request, "pk", None) or not getattr(analysis_request, "batch_id", None):
        return []
    if analysis_request.status in {
        ChemicalAnalysisRequest.Status.COMPLETED,
        ChemicalAnalysisRequest.Status.CANCELLED,
    }:
        return []

    batch = analysis_request.batch
    plant_id = getattr(batch, "treatment_plant_id", None)
    if not plant_id:
        return []

    from ca.analyst_eligibility import laboratory_section_for_plant
    from core.plant_section_scope import section_belongs_to_plant

    assigned_analysts = [
        analyst
        for analyst in analysis_request.assigned_analysts.select_related("section").filter(is_active=True)
        if analyst.is_superuser or getattr(analyst, "assigned_treatment_plant_id", None) == plant_id
    ]
    if not assigned_analysts:
        return []

    # Close any open assignment notifications from earlier assignment/reassignment rounds.
    close_workflow_alerts(
        ChemicalWorkflowAlert.objects.filter(
            analysis_request=analysis_request,
            alert_type="ca_analysis_assignment",
            acknowledged_at__isnull=True,
        )
    )

    local_now = timezone.localtime(now or timezone.now())
    recipients_by_id = {}
    section_shift_labels = []
    seen_labels = set()
    fallback_lab_section = laboratory_section_for_plant(plant_id)

    for analyst in assigned_analysts:
        recipients_by_id[analyst.pk] = analyst
        section = analyst.section if (
            analyst.section_id
            and analyst.section.is_active
            and section_belongs_to_plant(analyst.section, plant_id)
        ) else fallback_lab_section
        section_id = getattr(section, "pk", None)
        shift, shift_date = _resolve_shift_and_date_for_analyst(
            analyst=analyst,
            plant_id=plant_id,
            now=local_now,
        )
        if section_id and shift is not None and shift_date is not None:
            label = f"{section.name} · {shift.name}"
            if label not in seen_labels:
                seen_labels.add(label)
                section_shift_labels.append(label)
            for peer in _scheduled_section_users_for_shift(
                plant_id=plant_id,
                section_id=section_id,
                shift=shift,
                shift_date=shift_date,
                now=local_now,
            ):
                recipients_by_id[peer.pk] = peer
        elif section is not None and section.name not in seen_labels:
            seen_labels.add(section.name)
            section_shift_labels.append(section.name)

    if not recipients_by_id:
        return []

    analyst_names = ", ".join(
        analyst.get_full_name().strip() or analyst.get_username()
        for analyst in assigned_analysts
    )
    chemical_name = batch.chemical.name if batch.chemical_id else "Chemical"
    batch_ref = batch.sample_id or batch.batch_number or str(batch.pk)
    scope_label = "; ".join(section_shift_labels) if section_shift_labels else str(batch.treatment_plant)
    round_token = f"{timezone.now().strftime('%Y%m%d%H%M%S%f')}-{secrets.token_hex(3)}"
    dedupe_key = f"analysis-assignment:{analysis_request.pk}:{round_token}"
    title = f"Analyst assigned ({analyst_names}) · {batch_ref}"
    message = (
        f"{analyst_names} assigned to {chemical_name} batch {batch.batch_number} "
        f"({scope_label} · {batch.treatment_plant}). Only the assigned analyst can open this notification."
    )

    created = []
    for recipient in recipients_by_id.values():
        alert = ChemicalWorkflowAlert.objects.create(
            recipient=recipient,
            batch=batch,
            analysis_request=analysis_request,
            alert_type="ca_analysis_assignment",
            title=title[:180],
            message=message,
            url="",
            severity="high",
            dedupe_key=dedupe_key,
        )
        open_url = reverse("ca:workflow-alert-open", kwargs={"pk": alert.pk})
        ChemicalWorkflowAlert.objects.filter(pk=alert.pk).update(url=open_url)
        alert.url = open_url
        created.append(alert)

    if created:
        try:
            from ca.signals import broadcast_dashboard_event

            transaction.on_commit(lambda: broadcast_dashboard_event(
                "chemical_workflow_alert",
                {
                    "alert_ids": [item.pk for item in created],
                    "batch_id": batch.pk,
                    "alert_type": "ca_analysis_assignment",
                    "plant_id": plant_id,
                },
            ))
        except Exception:
            logger.exception("Could not broadcast CA analyst assignment notification")
    return created


@transaction.atomic
def notify_analysis_completed(process, *, completed_by=None, now=None):
    """Notify the active Laboratory roster and eligible CoA approvers.

    Notifications are idempotent for each recorded analysis completion and are
    visible in the CA workflow inbox. The active SC shift roster is resolved at
    the completion timestamp; assigned performers and eligible independent
    Chemical Cert Approvers are included even if they are not in that roster.
    """
    if not getattr(process, "pk", None) or not getattr(process, "batch_id", None):
        return []

    batch = process.batch
    plant_id = batch.treatment_plant_id
    if not plant_id:
        return []

    local_now = timezone.localtime(
        now or process.analysis_completed_at or timezone.now()
    )
    recipients_by_id = {}
    from ca.analyst_eligibility import current_laboratory_roster_context
    from sc.models import ShiftAssignment

    laboratory_section, active_shift, roster_date = current_laboratory_roster_context(
        treatment_plant_id=plant_id,
        now=local_now,
    )
    if laboratory_section is not None and active_shift is not None and roster_date is not None:
        # Include every active employee listed on the SC roster for the shift,
        # including staff whose attendance has not been marked present yet.
        roster_assignments = ShiftAssignment.objects.filter(
            shift_id=active_shift.pk,
            date=roster_date,
            is_deleted=False,
            shift__is_deleted=False,
            shift__treatment_plant_id=plant_id,
            staff__is_active=True,
            staff__assigned_treatment_plant_id=plant_id,
            staff__section_id=laboratory_section.pk,
        ).select_related("staff")
        for assignment in roster_assignments:
            recipients_by_id[assignment.staff_id] = assignment.staff

        # Add temporary and designated shift supervisors as roster recipients.
        for user in _scheduled_section_users_for_shift(
            plant_id=plant_id,
            section_id=laboratory_section.pk,
            shift=active_shift,
            shift_date=roster_date,
            now=local_now,
        ):
            recipients_by_id[user.pk] = user

    assigned_analysts = []
    if process.analysis_request_id:
        assigned_analysts = list(
            process.analysis_request.assigned_analysts.filter(is_active=True)
        )
    for user in (*assigned_analysts, completed_by, process.assigned_analyst):
        if (
            user is not None
            and getattr(user, "is_active", False)
            and (
                user.is_superuser
                or user.assigned_treatment_plant_id == plant_id
            )
        ):
            recipients_by_id[user.pk] = user

    from ca.services.policies import eligible_chemist_cert_approvers

    for approver in eligible_chemist_cert_approvers(process):
        user = approver.user
        if user.is_superuser or user.assigned_treatment_plant_id == plant_id:
            recipients_by_id[user.pk] = user

    if not recipients_by_id:
        logger.warning(
            "Analysis %s completed for batch %s but no duty-roster or certificate-approver recipients were found.",
            process.pk,
            batch.pk,
        )
        return []

    chemical_name = batch.chemical.name if batch.chemical_id else "Chemical"
    batch_ref = batch.sample_id or batch.batch_number or str(batch.pk)
    title = f"Analysis complete · {batch_ref}"
    message = (
        f"Chemical analysis for {chemical_name} batch {batch_ref} is complete. "
        "All required parameters have been recorded. The batch is awaiting "
        "independent Chemist Review and Certificate of Analysis issuance."
    )
    completed_at = process.analysis_completed_at or local_now
    dedupe_key = (
        f"analysis-complete:{process.pk}:"
        f"{timezone.localtime(completed_at):%Y%m%d%H%M%S%f}"
    )
    url = f"{reverse('ca:batch-detail', kwargs={'pk': batch.pk})}?stage=quality"

    created = []
    for recipient in recipients_by_id.values():
        alert, was_created = ChemicalWorkflowAlert.objects.get_or_create(
            recipient=recipient,
            dedupe_key=dedupe_key,
            defaults={
                "batch": batch,
                "analysis_request_id": process.analysis_request_id,
                "alert_type": "ca_analysis_complete",
                "title": title[:180],
                "message": message,
                "url": url,
                "severity": "medium",
            },
        )
        if was_created:
            created.append(alert)

    if created:
        try:
            from ca.signals import broadcast_dashboard_event

            transaction.on_commit(lambda: broadcast_dashboard_event(
                "chemical_workflow_alert",
                {
                    "alert_ids": [alert.pk for alert in created],
                    "batch_id": batch.pk,
                    "process_id": process.pk,
                    "alert_type": "ca_analysis_complete",
                    "plant_id": plant_id,
                },
            ))
        except Exception:
            logger.exception(
                "Could not broadcast chemical analysis completion notification for process %s",
                process.pk,
            )
    return created


def escalate_due_chemical_workflows(*, now=None):
    now = now or timezone.now()
    counts = {"assignment_pending": 0, "assignment": 0, "analysis": 0, "supplier_collection": 0, "stalled": 0}

    # Backfill persistent reminders for pending requests created before this
    # notification lifecycle was installed. The helper is idempotent.
    pending_requests = ChemicalAnalysisRequest.objects.filter(
        status=ChemicalAnalysisRequest.Status.PENDING,
        assigned_analysts__isnull=True,
    ).select_related("batch", "batch__chemical").distinct()
    for request in pending_requests.iterator(chunk_size=100):
        try:
            counts["assignment_pending"] += len(notify_unassigned_analysis_request(request))
        except Exception:
            logger.exception("Could not create CA assignment prompt for request %s", request.pk)

    due_assignments = (
        ChemicalAnalysisRequest.objects.filter(
            status=ChemicalAnalysisRequest.Status.PENDING,
            assigned_analysts__isnull=True,
        )
        .select_related("batch", "batch__chemical")
        .distinct()
    )
    for request in due_assignments.iterator(chunk_size=100):
        batch = request.batch
        if not batch:
            continue
        try:
            assigned = request.auto_assign_analysts_if_due(now=now)
            if assigned.exists():
                try:
                    process = request.analysis_process
                except ChemicalAnalysisProcess.DoesNotExist:
                    process = None
                if process is not None:
                    from ca.chemical_flow import advance_analyst_assignment_workflow

                    advance_analyst_assignment_workflow(
                        process,
                        automatic=True,
                    )
                continue
            key_day = now.date().isoformat()
            created = create_workflow_alert(
                batch=batch,
                alert_type="ca_assignment_escalation",
                title="Chemical analysis has no assigned analyst",
                message=(
                    f"No eligible owner of the Water Treatment Chemical Analysis weekly task "
                    f"was rostered and available on the active shift for {batch.chemical.name} "
                    f"batch {batch.batch_number}. Assign a currently rostered Laboratory analyst."
                ),
                url=f"/ca/requests/{request.pk}/assign-analyst/",
                severity="high",
                dedupe_key=f"assignment-overdue:{request.pk}:{key_day}",
                permissions=("ca.create_analysis_request",),
                request=request,
            )
            counts["assignment"] += len(created)
        except Exception:
            logger.exception("CA assignment escalation failed for request %s", request.pk)

    overdue = (
        ChemicalAnalysisRequest.objects.filter(
            status=ChemicalAnalysisRequest.Status.IN_PROGRESS,
            analysis_deadline__lt=now,
        )
        .select_related("batch", "batch__chemical")
        .distinct()
    )
    for request in overdue.iterator(chunk_size=100):
        batch = request.batch
        if not batch:
            continue
        try:
            created = create_workflow_alert(
                batch=batch,
                alert_type="ca_analysis_sla_escalation",
                title="Chemical analysis deadline missed",
                message=f"Analysis request {request.request_id} for batch {batch.batch_number} is overdue.",
                url=f"/ca/requests/{request.pk}/",
                severity="critical",
                dedupe_key=f"analysis-overdue:{request.pk}:{now.date().isoformat()}",
                permissions=("ca.start_chemical_analysis", "ca.complete_chemical_analysis", "ca.review_chemical_analysis"),
                request=request,
            )
            counts["analysis"] += len(created)
        except Exception:
            logger.exception("CA analysis SLA escalation failed for request %s", request.pk)

    overdue_collections = ChemicalBatch.objects.filter(
        status=ChemicalBatch.Status.REJECTED,
        supplier_collection_due_at__lt=now,
        supplier_collected_at__isnull=True,
    ).select_related("chemical", "supplier")
    for batch in overdue_collections.iterator(chunk_size=100):
        try:
            created = create_workflow_alert(
                batch=batch,
                alert_type="ca_supplier_collection_overdue",
                title="Supplier collection deadline missed",
                message=(
                    f"{batch.supplier.name} has not collected rejected consignment {batch.sample_id}. "
                    f"The 24-hour collection deadline was {timezone.localtime(batch.supplier_collection_due_at):%d %b %Y %H:%M}. "
                    "Record the handover when collection occurs."
                ),
                url=f"/ca/batches/{batch.pk}/?stage=disposition",
                severity="high",
                dedupe_key=f"supplier-collection-overdue:{batch.pk}:{now.date().isoformat()}",
                permissions=("ca.return_chemical_batch", "ca.reject_chemical_batch"),
            )
            counts["supplier_collection"] += len(created)
        except Exception:
            logger.exception("Supplier collection SLA escalation failed for batch %s", batch.pk)

    stalled_before = now - timedelta(hours=24)
    stalled = ChemicalAnalysisProcess.objects.filter(
        updated_at__lt=stalled_before,
        status__in=(
            ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
            ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
            ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED,
            ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
            ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
            ChemicalAnalysisProcess.WorkflowStatus.RETEST,
            ChemicalAnalysisProcess.WorkflowStatus.QA,
            ChemicalAnalysisProcess.WorkflowStatus.APPROVED,
        ),
    ).select_related("batch", "batch__chemical")
    for process in stalled.iterator(chunk_size=100):
        batch = process.batch
        if not batch:
            continue
        permission_by_status = {
            "RECEIVED": ("ca.receive_chemical_batch",),
            "REQUESTED": ("ca.create_analysis_request",),
            "ASSIGNED": ("ca.start_chemical_analysis",),
            "CHECKLIST": ("ca.complete_receiving_checklist",),
            "ANALYSIS": ("ca.record_chemical_result", "ca.complete_chemical_analysis"),
            "RETEST": ("ca.perform_chemical_retest", "ca.record_chemical_result"),
            "QA": ("ca.review_chemical_analysis", "ca.approve_chemical_batch"),
            "APPROVED": ("ca.approve_chemical_coa", "ca.utilize_chemical_batch", "ca.return_chemical_batch"),
        }
        try:
            created = create_workflow_alert(
                batch=batch,
                request=process.analysis_request if process.analysis_request_id else None,
                alert_type="ca_workflow_stalled",
                title="Chemical workflow needs attention",
                message=f"Batch {batch.batch_number} has remained in {dict(process.WorkflowStatus.choices).get(process.status, process.status)} for over 24 hours.",
                url=f"/ca/processes/{process.pk}/",
                severity="medium",
                dedupe_key=f"stalled:{process.pk}:{now.date().isoformat()}",
                permissions=permission_by_status.get(process.status, ("ca.view_chemicalanalysisprocess",)),
            )
            counts["stalled"] += len(created)
        except Exception:
            logger.exception("CA stalled-workflow alert failed for process %s", process.pk)

    return counts
