from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from decimal import Decimal

from ca.models import (
    ChemicalAnalysisProcess,
    ChemicalAnalysisRequest,
    ChemicalBatch,
    ChemicalBatchInspection,
    ChemicalInspectionReportVote,
    ChemicalInventoryMovement,
    ChemicalWorkflowAlert,
)


def pending_present_committee_report_reviews(user, plant_id=None):
    reviews = ChemicalBatchInspection.objects.filter(
        status=ChemicalBatchInspection.Status.PASS,
        report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.PENDING,
        committee_members=user,
        committee_members__is_active=True,
    ).distinct()
    if plant_id:
        reviews = reviews.filter(batch__treatment_plant_id=plant_id)
    elif not getattr(user, "is_superuser", False):
        assigned_plant_id = getattr(user, "assigned_treatment_plant_id", None)
        if not assigned_plant_id:
            return reviews.none()
        reviews = reviews.filter(batch__treatment_plant_id=assigned_plant_id)
    return reviews


@transaction.atomic
def notify_inspection_report_review(inspection):
    inspection = ChemicalBatchInspection.objects.select_for_update(of=("self",)).select_related(
        "batch", "batch__chemical", "batch__treatment_plant"
    ).get(pk=inspection.pk)
    if inspection.status != ChemicalBatchInspection.Status.PASS:
        return []
    if inspection.report_approval_status != ChemicalBatchInspection.ReportApprovalStatus.PENDING:
        return []

    target = reverse(
        "ca:inspection-report-review",
        kwargs={"pk": inspection.batch_id, "inspection_pk": inspection.pk},
    )
    created = []
    for member in inspection.committee_members.filter(is_active=True).iterator(chunk_size=100):
        alert, was_created = ChemicalWorkflowAlert.objects.get_or_create(
            recipient=member,
            dedupe_key=f"inspection-report-review:{inspection.pk}:{member.pk}",
            defaults={
                "batch": inspection.batch,
                "alert_type": "ca_inspection_report_review",
                "title": f"Inspection complete · {inspection.batch.sample_id}",
                "message": (
                    f"The committee inspection report for {inspection.batch.chemical.name} "
                    f"batch {inspection.batch.batch_number} is ready. Review the recorded findings "
                    f"and approve or reject the report. Approval threshold: "
                    f"{inspection.approval_threshold} of {inspection.committee_members.count()} present."
                ),
                "url": target,
                "severity": "high",
            },
        )
        if was_created:
            created.append(alert)
    if created:
        transaction.on_commit(lambda: _broadcast_report_alerts(created, inspection))
    return created


def _broadcast_report_alerts(alerts, inspection):
    try:
        from ca.signals import broadcast_dashboard_event

        broadcast_dashboard_event(
            "chemical_workflow_alert",
            {
                "alert_ids": [alert.pk for alert in alerts],
                "batch_id": inspection.batch_id,
                "alert_type": "ca_inspection_report_review",
                "plant_id": inspection.batch.treatment_plant_id,
            },
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Could not broadcast inspection report alerts")


@transaction.atomic
def record_inspection_report_vote(*, inspection, member, decision, remarks="", attachment=None):
    inspection = ChemicalBatchInspection.objects.select_for_update(of=("self",)).select_related(
        "batch", "batch__chemical", "batch__treatment_plant"
    ).get(pk=inspection.pk)
    if inspection.status != ChemicalBatchInspection.Status.PASS:
        raise ValidationError("Only a passed committee inspection can be approved.")
    if inspection.report_approval_status != ChemicalBatchInspection.ReportApprovalStatus.PENDING:
        raise ValidationError("Committee report voting is closed.")
    if not inspection.committee_members.filter(pk=member.pk).exists():
        raise PermissionDenied("Action restricted: Only committee members recorded present may vote on this report.")
    if ChemicalInspectionReportVote.objects.filter(
        inspection=inspection,
        member=member,
    ).exists():
        raise ValidationError("You have already submitted your vote on this report. Votes cannot be changed.")
    if decision not in ChemicalInspectionReportVote.Decision.values:
        raise ValidationError("Choose approve or reject.")

    vote_attachment = attachment
    if decision == ChemicalInspectionReportVote.Decision.REJECT:
        if len(str(remarks or "").strip()) < 5:
            raise ValidationError("Add a reason of at least five characters to reject the report.")
        if not vote_attachment:
            raise ValidationError("Attach a PDF or image as evidence to reject the report.")

    ChemicalInspectionReportVote.objects.create(
        inspection=inspection,
        member=member,
        decision=decision,
        remarks=str(remarks or "").strip(),
        attachment=vote_attachment,
    )
    approvals = inspection.report_votes.filter(
        decision=ChemicalInspectionReportVote.Decision.APPROVE
    ).count()
    rejections = inspection.report_votes.filter(
        decision=ChemicalInspectionReportVote.Decision.REJECT
    ).count()
    threshold = inspection.approval_threshold

    outcome = "pending"
    if approvals >= threshold:
        inspection.report_approval_status = ChemicalBatchInspection.ReportApprovalStatus.APPROVED
        inspection.save(update_fields=("report_approval_status", "updated_at"))
        _finalize_approved_inspection(inspection, member)
        outcome = "approved"
    elif rejections >= threshold:
        inspection.report_approval_status = ChemicalBatchInspection.ReportApprovalStatus.REJECTED
        inspection.save(update_fields=("report_approval_status", "updated_at"))
        process = ChemicalAnalysisProcess.objects.filter(batch_id=inspection.batch_id).first()
        if process:
            from ca.chemical_flow import _complete_committee_report_gate

            _complete_committee_report_gate(process)
        _notify_supply_chain_report_rejection(inspection)
        outcome = "rejected"

    from ca.services.workflow_notifications import close_workflow_alerts

    review_alerts = ChemicalWorkflowAlert.objects.filter(
        batch_id=inspection.batch_id,
        alert_type="ca_inspection_report_review",
        dedupe_key__startswith=f"inspection-report-review:{inspection.pk}:",
    )
    # A member's notification is complete as soon as that member has voted,
    # even if the rest of the committee still needs to reach its threshold.
    close_workflow_alerts(review_alerts.filter(recipient_id=member.pk))
    # Once the report reaches a final decision, remaining voting prompts are
    # stale and are closed for every committee member.
    if outcome in {"approved", "rejected"}:
        close_workflow_alerts(review_alerts)

    return {
        "inspection": inspection,
        "outcome": outcome,
        "approvals": approvals,
        "rejections": rejections,
        "threshold": threshold,
    }


def _finalize_approved_inspection(inspection, actor):
    batch = ChemicalBatch.objects.select_for_update().get(pk=inspection.batch_id)
    accepted_count = inspection.accepted_package_count
    if accepted_count < 1:
        raise ValidationError("The inspection has no accepted packages to receive.")
    accepted_quantity = (
        inspection.declared_package_weight * accepted_count
    ).quantize(Decimal("0.000001"))

    has_receipt = batch.inventory_movements.filter(
        movement_type=ChemicalInventoryMovement.MovementType.RECEIPT
    ).exists()
    if not has_receipt:
        batch.quantity_received = accepted_quantity
        batch._allow_verified_quantity_update = True
        try:
            batch.save(update_fields=("quantity_received", "updated_at"))
        finally:
            batch.__dict__.pop("_allow_verified_quantity_update", None)
        ChemicalInventoryMovement.record(
            batch=batch,
            movement_type=ChemicalInventoryMovement.MovementType.RECEIPT,
            quantity=accepted_quantity,
            actor=actor,
            idempotency_key=f"batch:{batch.pk}:receipt",
            notes=(
                f"Committee report approved: {accepted_count} packages accepted; "
                f"{inspection.rejected_package_count} rejected."
            ),
            inspection=inspection,
        )

    request, _created = ChemicalAnalysisRequest.objects.get_or_create(
        batch=batch,
        defaults={
            "delivery_date": batch.received_date,
            "requested_by": inspection.completed_by,
        },
    )
    process = ChemicalAnalysisProcess.objects.select_for_update().filter(batch=batch).first()
    if process is None:
        raise ValidationError("The chemical workflow process could not be found.")
    if process.analysis_request_id and process.analysis_request_id != request.pk:
        raise ValidationError("The workflow is already linked to another analysis request.")
    if process.analysis_request_id is None:
        process.analysis_request = request
        process.save(update_fields=("analysis_request", "updated_at"))
    if process.status == ChemicalAnalysisProcess.WorkflowStatus.RECEIVED:
        process.transition_to(
            ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
            performed_by=actor,
            auto=True,
        )

    from ca.chemical_flow import _complete_committee_report_gate

    _complete_committee_report_gate(process)

    # Resolve the report gate before assignment. The request's post-save signal
    # also retries after commit, but this synchronous pass makes the approved
    # request route to the current task owner immediately in this transaction.
    assigned = request.auto_assign_analysts_if_due()
    if assigned.exists():
        from ca.chemical_flow import advance_analyst_assignment_workflow

        advance_analyst_assignment_workflow(process, automatic=True)


def _notify_supply_chain_report_rejection(inspection):
    User = get_user_model()
    managers = User.objects.filter(is_active=True).filter(
        is_superuser=True
    ) | User.objects.filter(
        is_active=True,
        assigned_treatment_plant_id=inspection.batch.treatment_plant_id,
    )
    target = f"/ca/batches/{inspection.batch_id}/?stage=inspection"
    for manager in managers.distinct().iterator(chunk_size=100):
        if not manager.is_superuser and not manager.has_perm("ca.reject_chemical_batch"):
            continue
        ChemicalWorkflowAlert.objects.get_or_create(
            recipient=manager,
            dedupe_key=f"inspection-report-rejected:{inspection.pk}:{manager.pk}",
            defaults={
                "batch": inspection.batch,
                "alert_type": "ca_inspection_report_rejected",
                "title": f"Inspection report rejected · {inspection.batch.sample_id}",
                "message": (
                    f"The present committee rejected the inspection report for "
                    f"{inspection.batch.chemical.name} batch {inspection.batch.batch_number}. "
                    "Supply Chain review is required."
                ),
                "url": target,
                "severity": "high",
            },
        )
