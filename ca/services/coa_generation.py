from django.core.exceptions import ValidationError
from django.db import transaction

from ca.models import ChemicalAnalysisProcess, ChemicalBatch, ChemicalCoA
from ca.services.policies import validate_chemist_cert_approver


def generate_nonconforming_coa_report(*, process, actor):
    """Issue an unapproved, reporting-only Certificate of Analysis for a rejected analysis."""
    if process is None or not process.batch_id:
        raise ValidationError("A chemical analysis process and batch are required.")

    with transaction.atomic():
        locked_process = (
            ChemicalAnalysisProcess.objects
            .select_for_update()
            .select_related("analysis_request")
            .get(pk=process.pk)
        )
        batch = ChemicalBatch.objects.select_for_update().get(pk=locked_process.batch_id)
        locked_process.batch = batch

        if locked_process.status not in {
            ChemicalAnalysisProcess.WorkflowStatus.REJECTED,
            ChemicalAnalysisProcess.WorkflowStatus.RETURNED,
            ChemicalAnalysisProcess.WorkflowStatus.COMPLETED,
        } or batch.status not in {
            ChemicalBatch.Status.REJECTED,
            ChemicalBatch.Status.RETURNED,
        }:
            raise ValidationError("A non-conforming Certificate of Analysis is available after the failed batch has been rejected.")
        if not locked_process.is_analysis_complete or locked_process.has_pending_tests:
            raise ValidationError("All analytical results must be finalized before the report is generated.")
        if not locked_process.failed_tests.exists():
            raise ValidationError("This certificate is only available when the completed analysis has failed results.")

        validate_chemist_cert_approver(actor, locked_process, exc_class=ValidationError)

        coa, _created = ChemicalCoA.objects.select_for_update().get_or_create(batch=batch)
        if coa.is_approved:
            raise ValidationError("An approved certificate cannot be replaced by a non-conforming certificate.")

        coa.prepare_for_generation()
        coa.save(generate_assets=False, regenerate_watermark=True)

        from ca.signals import _generate_coa_assets

        _generate_coa_assets(coa, force=True)
        coa.refresh_from_db()
        if coa.is_approved or not coa.pdf_file or not coa.qr_code:
            raise ValidationError("The non-conforming Certificate of Analysis could not be generated completely.")

        batch.coa_generated = True
        batch.save(update_fields=["coa_generated", "updated_at"])

        from ca.services.workflow_enhancements import record_workflow_event

        certificate_number = coa.certificate_number
        record_workflow_event(
            locked_process,
            event_type="nonconforming_coa_generated",
            action=f"Non-conforming Certificate of Analysis generated ({certificate_number})",
            actor=actor,
            from_status=locked_process.status,
            to_status=locked_process.status,
            details={
                "coa_id": coa.pk,
                "certificate_number": certificate_number,
                "approved": False,
                "reporting_only": True,
            },
        )

    return coa
