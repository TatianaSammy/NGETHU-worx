from __future__ import annotations

import datetime
import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import logging
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View as DjangoView

from inventory.models import LaboratoryReagent
from standardization.forms import StandardizationForm, WorkflowStandardizationForm
from standardization.models import Standardization

from viewflow import this
from viewflow.workflow import flow, lock
from viewflow.workflow.flow import views
from viewflow.workflow.flow.views import mixins

from .signals import _generate_coa_assets
from .services.policies import (
    assigned_analyst_consult_message,
    authorized_cert_approver_names,
    format_user_full_name,
    validate_chemist_cert_approver,
)
from .assay_procedures import (
    alumina_procedure_for_chemical,
    basicity_method_matches_chemical,
    basicity_procedure_for_chemical,
    build_assay_procedure_for_parameter,
    is_alumina_edta_method,
    is_alumina_parameter,
    is_basicity_parameter,
    is_ph_parameter,
    ph_method_matches_chemical,
    ph_procedure_for_chemical,
)
from .forms import (
    AnalystAssignmentForm,
    AnalystAutoAssignmentForm,
    ApprovalForm,
    BatchTestResultForm,
    CAPAForm,
    ChemicalAnalysisInputForm,
    ChemicalAnalysisRequestForm,
    ChemicalBatchForm,
    ChemicalBatchInspectionForm,
    ChemicalInspectionReportGateForm,
    ChecklistForm,
    CoAApprovalForm,
    CoAGenerationForm,
    CompleteAnalysisForm,
    CompleteChecklistForm,
    ConfirmActionForm,
    DynamicChemicalAnalysisInputForm,
    FormulaDrivenChemicalAnalysisForm,
    QAReviewForm,
    ReceiveChemicalBatchForm,
    RejectAnalysisForm,
    RetestForm,
    ReturnToSupplierForm,
    StartAnalysisForm,
    SupplyChainInspectionReviewForm,
    UtilizationForm,
)
from .models import (
    BatchTestResult,
    ChemicalAnalysisInput,
    ChemicalAnalysisProcess,
    ChemicalAnalysisRequest,
    ChemicalBatch,
    ChemicalBatchInspection,
    ChemicalCoA,
    ChemicalCorrectiveAction,
    ChemicalOOSInvestigation,
    ChemicalWorkflowAlert,
    ChemicalWorkflowEvent,
    CHEMICAL_INSPECTION_CONSIGNMENT_CHECKLIST,
    CHEMICAL_INSPECTION_VEHICLE_CHECKLIST,
    CHEMICAL_RECEIVING_CHECKLIST,
    ChecklistForWaterTreatmentChemicalAnalysis,
    LEGACY_CHEMICAL_RECEIVING_CHECKLIST_KEYS,
    format_test_result_value,
    quantize_test_result_value,
)
from .workflow_ui import analysis_parameter_order_key, next_stage_key


User = get_user_model()
logger = logging.getLogger(__name__)


class ChemicalWorkflowTaskView(
    LoginRequiredMixin,
    mixins.TaskSuccessUrlMixin,
    DjangoView,
):
    form_class = None
    template_name = "ca/workflow/task.html"
    post_methods = {"POST", "PUT", "PATCH"}

    def dispatch(self, request, *args, **kwargs):
        # Restrict the committee checklist before any task page is rendered.
        # The form and save hooks repeat this check so direct POSTs are also
        # protected if a request bypasses normal page navigation.
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.request = request
        activation = getattr(request, "activation", None)
        if getattr(getattr(activation, "flow_task", None), "name", "") == "inspection_committee":
            self._require_appointed_member()
        return super().dispatch(request, *args, **kwargs)

    def get_activation(self):
        activation = getattr(self.request, "activation", None)
        if activation is None:
            raise PermissionDenied("Workflow access denied: Task execution must run inside Viewflow.")
        return activation

    def get_process(self):
        process = self.get_activation().process
        if process is None:
            raise PermissionDenied("Workflow access denied: No active process is bound to this task.")
        if not isinstance(process, ChemicalAnalysisProcess):
            process = (
                ChemicalAnalysisProcess.objects
                .select_related("batch", "analysis_request")
                .get(pk=process.pk)
            )
        return process

    def get_batch(self):
        batch = self.get_process().batch
        if batch is None:
            raise ValidationError("This workflow has no chemical batch.")
        return batch

    def get_analysis_request(self):
        request = self.get_process().analysis_request
        if request is None:
            raise ValidationError("This workflow has no analysis request.")
        return request

    def get_task_data(self) -> dict[str, Any]:
        data = self.get_activation().task.data
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _json_safe(val: Any) -> Any:
        if isinstance(val, Decimal):
            return str(val)
        if isinstance(val, (datetime.date, datetime.datetime)):
            return val.isoformat()
        if isinstance(val, UUID):
            return str(val)
        if isinstance(val, dict):
            return {k: ChemicalWorkflowTaskView._json_safe(v) for k, v in val.items()}
        if isinstance(val, (list, tuple)):
            return [ChemicalWorkflowTaskView._json_safe(v) for v in val]
        return val

    def set_task_data(self, **values: Any):
        task = self.get_activation().task
        data = task.data if isinstance(task.data, dict) else {}
        for k, v in values.items():
            data[k] = self._json_safe(v)
        task.data = data
        task.save(update_fields=["data"])
        return data

    def get_form_kwargs(self):
        if self.request.method in self.post_methods:
            return {
                "data": self.request.POST,
                "files": self.request.FILES,
            }
        return {}

    def get_form(self):
        if self.form_class is None:
            raise ImproperlyConfigured("form_class must be defined.")
        kwargs = {
            "user": self.request.user,
            "process": self.get_process(),
            "batch": self.get_batch(),
        }
        kwargs.update(self.get_form_kwargs())
        while True:
            try:
                return self.form_class(**kwargs)
            except TypeError as exc:
                msg = str(exc)
                popped = False
                for key in ("batch", "process", "user"):
                    if key in kwargs and f"unexpected keyword argument '{key}'" in msg:
                        kwargs.pop(key, None)
                        popped = True
                        break
                if not popped:
                    raise

    def get_context_data(self, *, form, **extra):
        activation = self.get_activation()
        process = self.get_process()
        flow_task = activation.flow_task
        task_name = getattr(flow_task, "name", "")
        task_prompts = {
            "receive": "Check the delivery note, batch identity, quantity, packaging and physical condition before confirming receipt.",
            "inspection_committee": "Complete the active systematic sample and package checks.",
            "committee_report_gate": "Await the present committee members' report decision.",
            "supply_chain_review": "Review and document the failed consignment inspection, then reject the batch and set the supplier collection deadline.",
            "create_request": "Confirm the analysis request details. The request will be linked to this batch and routed for analyst assignment.",
            "assign_analysts": "Select or reassign the permitted analyst who will carry out this chemical analysis.",
            "checklist": "Verify chemical integrity, stability, reactivity, and analytical baseline factors that directly impact laboratory test accuracy.",
            "complete_checklist": "Review the saved checklist and confirm it is complete before laboratory work begins.",
            "start_analysis": "Confirm to open the ordered analysis workbench. Reagent standardization opens first whenever the selected methods require it, followed by the required assay parameters.",
            "record_result": "Enter the measured analytical values. The system calculates the result, checks the specification and records the appropriate pass/fail remark.",
            "record_input": "Enter the method-specific measurements and instrument inputs requested for this result.",
            "complete_analysis": "Finalize analysis after every required parameter has a result and all method inputs are recorded.",
            "qa_review": "Review all analytical results against approved specifications. Accepting the analysis automatically approves the batch and issues the signed, stamped Certificate of Analysis.",
            "retest": "Archived compatibility node.",
            "retest_result": "Archived compatibility node.",
            "complete_retest": "Archived compatibility node.",
            "capa": "Archived compatibility node.",
            "approval": "Archived workflow compatibility task for batches started before approval moved into chemist review.",
            "generate_coa": "Archived workflow compatibility task: Certificate of Analysis generation is now integrated into Chemist Review.",
            "approve_coa": "Verify the certificate details and approve its release before recording batch disposition.",
            "batch_disposition": "Choose whether the approved batch will be utilized or returned to the supplier.",
            "utilize": "Record the quantity put into use and any utilization remarks to close this batch disposition.",
            "return_to_supplier": "Record the quantity returned and the reason. A rejected batch must be returned to close the process.",
            "reject": "Record the rejection reason. The workflow will then require a supplier return.",
            "supplier_collection": "Confirm the rejected consignment has been collected by the supplier. Record the handover and close the return within 24 hours of rejection.",
        }
        annotation = getattr(flow_task, "annotation", None)
        task_title = (
            getattr(annotation, "title", None)
            or getattr(flow_task, "title", None)
            or task_name.replace("_", " ").capitalize()
            or "Chemical batch workflow"
        )
        context = {
            "form": form,
            "process": process,
            "batch": process.batch,
            "analysis_request": process.analysis_request,
            "activation": activation,
            "task": activation.task,
            "flow_task": activation.flow_task,
            "workflow_status": process.status,
            "task_data": self.get_task_data(),
            "task_title": task_title,
            "task_prompt": task_prompts.get(
                task_name,
                "Complete the requested workflow step. The next eligible task will open automatically after submission.",
            ),
        }
        if task_name == "checklist":
            context["checklist_rows"] = [
                {
                    "number": index,
                    "key": key,
                    "label": label,
                    "field": form[key],
                }
                for index, (key, label) in enumerate(CHEMICAL_RECEIVING_CHECKLIST, start=1)
            ]
            context["form_groups"] = [
                {
                    "title": "Analytical chemical integrity checklist",
                    "description": "Verify each chemical factor affecting analytical accuracy (Pass or Fail) prior to laboratory testing.",
                    "icon": "fa-clipboard-check",
                    "fields": [form[key] for key, _label in CHEMICAL_RECEIVING_CHECKLIST],
                },
            ]
        elif task_name == "inspection_committee":
            inspection = getattr(self, "_inspection", None)
            from ca.services.inspection_committee import committee_attendance_status

            attendance = committee_attendance_status(process.batch)
            context.update(
                inspection=inspection,
                inspection_samples=list(inspection.samples.order_by("package_number")) if inspection else [],
                inspection_failed_criteria=(inspection.failed_criteria_labels if inspection else []),
                committee_attendance=attendance,
                inspection_today=timezone.localdate().isoformat(),
            )
            if inspection is not None:
                context["task_prompt"] = (
                    f"Complete the {inspection.sampling_stage}% systematic random sample "
                    f"({inspection.sample_count} of {inspection.package_count} packages)."
                )
            context["form_tabs"] = [
                {
                    "key": "committee",
                    "title": "Committee inspection",
                    "step": "01",
                    "groups": [
                        {
                            "title": "Vehicle and transport condition",
                            "description": "Committee attendance is recorded from acknowledged receipt alerts; verify the delivery vehicle and transport condition.",
                            "icon": "fa-truck",
                            "fields": [
                                form["vehicle_registration"],
                                form["vehicle_seal_number"],
                                *[form[key] for key, _label in CHEMICAL_INSPECTION_VEHICLE_CHECKLIST],
                            ],
                        },
                        {
                            "title": "Package identification",
                            "description": "Capture package markings and verify the delivered quantity.",
                            "icon": "fa-box-open",
                            "fields": [
                                form["country_of_origin"],
                                form["bill_of_lading"],
                                form["manufacturer_batch_number"],
                                form["manufacture_date"],
                                form["expiry_date"],
                                form["observed_storage_conditions"],
                                form["observed_package_count"],
                                form["expiry_label_attachment"],
                                form["batch_number_label_attachment"],
                            ],
                        },
                        {
                            "title": "Condition and compliance",
                            "description": "Record the package, label and storage checks.",
                            "icon": "fa-clipboard-check",
                            "fields": [
                                *[form[key] for key, _label in CHEMICAL_INSPECTION_CONSIGNMENT_CHECKLIST],
                                form["inspection_notes"],
                            ],
                        },
                    ],
                },
                {
                    "key": "sampling",
                    "title": "Systematic random sample",
                    "step": "02",
                    "groups": [
                        {
                            "title": f"{inspection.sampling_stage if inspection else 10}% package sample",
                            "description": "Weigh every package in the active systematic sample.",
                            "icon": "fa-scale-balanced",
                            "fields": [
                                form["declared_package_weight"],
                                *[form[name] for name in getattr(form, "sample_field_names", [])],
                            ],
                        },
                    ],
                },
            ]
        elif task_name == "supply_chain_review":
            inspection = getattr(self, "_inspection", None)
            context.update(
                inspection=inspection,
                inspection_samples=list(inspection.samples.order_by("package_number")) if inspection else [],
                inspection_failed_criteria=(inspection.failed_criteria_labels if inspection else []),
            )
        elif task_name == "qa_review":
            from .models import ChemicalCertApprover
            from .services.committee_inspection_report import committee_inspection_report_context

            qa_results = list(
                BatchTestResult.objects.filter(batch=process.batch)
                .select_related("parameter", "analyst", "inventory_equipment")
                .order_by("parameter__parameter_name", "id")
            )
            passed_count = sum(1 for r in qa_results if r.status == BatchTestResult.Status.PASS)
            failed_count = sum(1 for r in qa_results if r.status == BatchTestResult.Status.FAIL)
            not_rated_count = sum(1 for r in qa_results if r.status == BatchTestResult.Status.NOT_RATED)
            cert_approver = (
                ChemicalCertApprover.objects.select_related("user")
                .filter(user_id=self.request.user.pk)
                .first()
            )
            try:
                validate_chemist_cert_approver(self.request.user, process)
                qa_approver_ready = True
                qa_approver_warning = ""
            except (PermissionDenied, ValidationError) as exc:
                qa_approver_ready = False
                qa_approver_warning = str(exc)

            inspections_qs = (
                process.batch.inspections
                .select_related("completed_by", "reviewed_by")
                .prefetch_related("committee_members", "samples", "report_votes__member")
            )
            qa_inspection = (
                inspections_qs.filter(status=ChemicalBatchInspection.Status.PASS).order_by("-attempt").first()
                or inspections_qs.order_by("-attempt").first()
            )
            qa_inspection_report = (
                committee_inspection_report_context(process.batch, qa_inspection)
                if qa_inspection is not None
                else None
            )
            qa_inspection_attendance = list(
                process.batch.inspection_attendance
                .select_related("committee_member__user")
                .order_by("acknowledged_at", "pk")
            )
            qa_inspection_votes = (
                list(qa_inspection.report_votes.select_related("member").order_by("created_at", "pk"))
                if qa_inspection is not None
                else []
            )

            checklist_qs = ChecklistForWaterTreatmentChemicalAnalysis.objects.select_related(
                "sampled_by", "requested_by", "completed_by", "chemical"
            )
            if process.analysis_request_id:
                req_checklists = checklist_qs.filter(chemical_analysis_request_id=process.analysis_request_id)
            else:
                req_checklists = checklist_qs.filter(chemical_analysis_request__batch_id=process.batch_id)
            qa_checklist = (
                req_checklists.filter(completed=True).order_by("-completed_at", "-pk").first()
                or req_checklists.order_by("-created_at", "-pk").first()
            )
            qa_checklist_rows = []
            if qa_checklist is not None:
                checks_dict = qa_checklist.receiving_checks if isinstance(qa_checklist.receiving_checks, dict) else {}
                if set(checks_dict) == LEGACY_CHEMICAL_RECEIVING_CHECKLIST_KEYS:
                    items = [
                        (k, k.replace("_", " ").capitalize())
                        for k in sorted(LEGACY_CHEMICAL_RECEIVING_CHECKLIST_KEYS)
                    ]
                else:
                    items = list(CHEMICAL_RECEIVING_CHECKLIST)
                for idx, (key, label) in enumerate(items, start=1):
                    qa_checklist_rows.append({
                        "number": idx,
                        "key": key,
                        "label": label,
                        "status": checks_dict.get(key) or "NOT RECORDED",
                    })
            context.update(
                qa_results=qa_results,
                qa_stats={
                    "total": len(qa_results),
                    "passed": passed_count,
                    "failed": failed_count,
                    "not_rated": not_rated_count,
                },
                qa_cert_approver=cert_approver,
                qa_approver_ready=qa_approver_ready,
                qa_approver_warning=qa_approver_warning,
                qa_inspection=qa_inspection,
                qa_inspection_report=qa_inspection_report,
                qa_inspection_attendance=qa_inspection_attendance,
                qa_inspection_votes=qa_inspection_votes,
                qa_checklist=qa_checklist,
                qa_checklist_rows=qa_checklist_rows,
            )
        context.update(extra)
        return context

    def get(self, request, *args, **kwargs):
        is_access_check = request.headers.get("X-Qad-Access-Check") == "1"
        try:
            form = self.get_form()
        except ValidationError as exc:
            if is_access_check:
                return JsonResponse({"allowed": True})
            messages.warning(
                request,
                " ".join(str(m) for m in getattr(exc, "messages", [exc])),
            )
            return redirect(self.get_success_url())
        if is_access_check:
            return JsonResponse({"allowed": True})
        return render(request, self.template_name, self.get_context_data(form=form))

    def post(self, request, *args, **kwargs):
        try:
            form = self.get_form()
        except ValidationError as exc:
            messages.warning(
                request,
                " ".join(str(m) for m in getattr(exc, "messages", [exc])),
            )
            return redirect(self.get_success_url())
        if not form.is_valid():
            return render(request, self.template_name, self.get_context_data(form=form))
        if self.submit_confirmation_required(form):
            return render(
                request,
                self.template_name,
                self.get_context_data(
                    form=form,
                    inspection_confirmation_required=True,
                    inspection_confirmation_reasons=self._inspection_confirmation_reasons,
                ),
            )

        try:
            keep_task_open = False
            with transaction.atomic():
                process = (
                    ChemicalAnalysisProcess.objects
                    .select_for_update(of=("self",))
                    .select_related("batch", "analysis_request")
                    .get(pk=self.get_process().pk)
                )
                self.assert_process_scope(process)
                status_before = process.status
                task_name = getattr(self.get_activation().flow_task, "name", "workflow_task")
                result = self.save_form(form)
                self.after_save(form=form, result=result)
                keep_task_open = self.keep_task_open(result)
                if not keep_task_open:
                    activation = self.get_activation()
                    # Domain actions can update the workflow process through a
                    # separately locked model instance. Viewflow may retain a
                    # different process instance on the activation, so refresh
                    # it before advancing the task. Otherwise activation.execute()
                    # can try to save a stale status and trip the process
                    # transition guard after a valid disposition was recorded.
                    if activation.process is not None:
                        activation.process.refresh_from_db()
                    activation.execute()
                    from .services.workflow_enhancements import record_workflow_event

                    process.refresh_from_db()
                    record_workflow_event(
                        process,
                        event_type="task_completed",
                        action=task_name,
                        actor=request.user,
                        from_status=status_before,
                        to_status=process.status,
                        details={
                            "task_name": task_name,
                            "result_type": result.__class__.__name__ if result is not None else "",
                            "result_id": getattr(result, "pk", None),
                        },
                    )
        except ValidationError as exc:
            # Business-rule failures are expected workflow feedback. Return
            # them on the task form instead of crashing the task page with a
            # 500; atomic() has already rolled back any partial changes.
            #
            # Model-level ValidationErrors may carry field-keyed messages
            # (e.g. "analyst") that don't exist on the current form class.
            # Django's add_error() would raise ValueError in that case, so
            # we flatten any unknown-field messages into non-field errors.
            if hasattr(exc, "message_dict"):
                for field, msgs in exc.message_dict.items():
                    target = None if field not in form.fields else field
                    for msg in msgs:
                        form.add_error(target, msg)
            else:
                form.add_error(None, exc)
            return render(request, self.template_name, self.get_context_data(form=form))

        if keep_task_open:
            messages.info(
                request,
                f"Sample plan escalated to {result.sampling_stage}%. Complete the new sample to continue.",
            )
            return redirect(request.path)

        try:
            self.after_task_success(process=process, task_name=task_name, result=result)
        except Exception:
            # The workflow transaction is already committed. A success notice
            # must never turn a completed inspection into an apparent failure.
            logger.exception("Could not prepare the success notice for %s", task_name)
        return redirect(self.get_task_success_url(task_name, result=result))

    def get_task_success_url(self, task_name, *, result=None):
        """Return completed workflow steps to the batch workbench."""
        process = self.get_process()
        process.refresh_from_db()
        if task_name == "start_analysis":
            return reverse(
                "ca:batch-workflow-action",
                kwargs={"pk": process.batch_id, "node_name": "record_result"},
            )
        result_is_required_assay = (
            isinstance(result, BatchTestResult)
            and result.batch_id == process.batch_id
            and result.parameter_id in set(
                process.required_specifications().values_list("pk", flat=True)
            )
        )
        if (
            result_is_required_assay
            and process.is_analysis_complete
            and not process.has_pending_tests
            and not process.pending_inputs.exists()
        ):
            return (
                f"{reverse('ca:batch-detail', kwargs={'pk': process.batch_id})}"
                "?stage=analysis&analysis_complete=1"
            )
        if task_name == "checklist" and process.status == ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS:
            return (
                f"{reverse('ca:batch-detail', kwargs={'pk': process.batch_id})}"
                "?stage=analysis"
            )
        return self.get_success_url()

    def get_success_url(self):
        """Return to the batch workbench after any completed workflow step."""
        process = self.get_process()
        return reverse("ca:batch-detail", kwargs={"pk": process.batch_id})

    def assert_process_scope(self, process):
        user = self.request.user
        if user.is_superuser:
            return
        plant_id = getattr(user, "assigned_treatment_plant_id", None)
        if plant_id is None:
            raise PermissionDenied("Access restricted: Your account has no assigned treatment plant scope.")
        if process.batch is None or process.batch.treatment_plant_id != plant_id:
            raise PermissionDenied("Access restricted: This record belongs to another treatment plant.")

    def require_permission(self, permission):
        if self.request.user.is_superuser:
            return
        if not self.request.user.has_perm(permission):
            raise PermissionDenied("Access restricted: Insufficient privileges for this operation.")

    def require_active_user(self):
        if not self.request.user.is_active:
            raise PermissionDenied("Access restricted: Your account is currently inactive.")

    def require_status(self, *statuses):
        if self.get_process().status not in statuses:
            raise ValidationError("This workflow task is not available at the current stage.")

    def save_form(self, form):
        return form.save()

    def submit_confirmation_required(self, form):
        return False

    def after_save(self, *, form, result):
        return None

    def after_task_success(self, *, process, task_name, result):
        return None

    def keep_task_open(self, result):
        return False


class StartChemicalBatchView(LoginRequiredMixin, views.CreateArtifactView):
    model = ChemicalBatch
    form_class = ChemicalBatchForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        activation = getattr(self.request, "activation", None)
        if activation is None:
            raise PermissionDenied("Workflow access denied: Task execution must run inside Viewflow.")

        with transaction.atomic():
            self.object = form.save()
            process = activation.process
            batch = self.object

            if batch.treatment_plant_id is None:
                raise ValidationError("A treatment plant is required for a chemical batch.")
            if (
                not self.request.user.is_superuser
                and batch.treatment_plant_id != getattr(
                    self.request.user, "assigned_treatment_plant_id", None
                )
            ):
                raise PermissionDenied("Access restricted: This record belongs to another treatment plant.")

            process.batch = batch
            process.initiated_by = self.request.user
            process.status = ChemicalAnalysisProcess.WorkflowStatus.CREATED
            process.artifact = batch
            activation.execute()

        return redirect(self.get_success_url())

    def get_success_url(self):
        if getattr(self, "object", None) is not None:
            return reverse("ca:batch-detail", kwargs={"pk": self.object.pk})
        return super().get_success_url()


@transaction.atomic
def start_chemical_analysis_for_batch(batch, analysis_request, user, http_request):
    """Create the Viewflow process for a batch received through the CA dashboard.

    Dashboard intake records the consignment. Inventory is posted only after
    the committee verifies package weights. Mark the
    receive step complete in Viewflow, then route to inspection. A passing
    inspection creates its analysis request automatically.
    """
    existing = (
        ChemicalAnalysisProcess.objects.select_for_update()
        .filter(batch=batch)
        .first()
    )
    if existing is not None:
        if analysis_request is not None and existing.analysis_request_id != analysis_request.pk:
            if existing.analysis_request_id:
                raise ValidationError(
                    "The chemical batch workflow is linked to a different analysis request."
                )
            existing.analysis_request = analysis_request
            existing.save(update_fields=["analysis_request"])
            _complete_unclaimed_view_task(existing, "create_request")
        return existing
    if batch.status != ChemicalBatch.Status.RECEIVED:
        raise ValidationError("The chemical batch must be received before its workflow can start.")

    start_task = ChemicalAnalysisFlow.start
    activation = start_task.activation_class.create(start_task, None, None)
    # Viewflow's start activation reads ``request.user`` even for a process
    # created by Celery or the inbox reconciler. Give background starts an
    # anonymous request context so the initial workflow task remains unowned.
    activation.start(
        http_request if http_request is not None else SimpleNamespace(user=None)
    )
    activation.process.batch = batch
    activation.process.analysis_request = analysis_request
    activation.process.initiated_by = user
    activation.process.status = ChemicalAnalysisProcess.WorkflowStatus.CREATED
    activation.process.artifact = batch
    activation.execute()
    process = activation.process
    process.transition_to(
        ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
        performed_by=user,
    )

    # Receipt is already persisted on the batch, so acknowledge this gate as
    # a system action even when a background reconciler created the process.
    _complete_unclaimed_view_task(process, "receive")

    return process


def _complete_unclaimed_view_task(process, node_name):
    """Advance a Viewflow node already completed in the CA domain records."""
    for task in process.task_set.select_for_update().all():
        node = task.flow_task
        if not node or node.name != node_name or task.status not in {"NEW", "ASSIGNED"}:
            continue
        # A claimed task belongs to its current owner. Only reconcile unclaimed
        # tasks whose domain work has already been saved and verified.
        if task.owner_id is not None:
            return False
        activation = node.activation_class(task)
        if task.status == "NEW":
            task.status = "ASSIGNED"
            task.save(update_fields=["status"])
        activation.start(None)
        activation.execute()
        return True
    return False


def _complete_committee_report_gate(process):
    for task in process.task_set.select_for_update().all():
        node = task.flow_task
        if not node or node.name != "committee_report_gate" or task.status not in {"NEW", "ASSIGNED", "STARTED"}:
            continue
        activation = node.activation_class(task)
        if task.status == "NEW":
            task.status = "ASSIGNED"
            task.save(update_fields=["status"])
        if task.status == "ASSIGNED":
            activation.start(None)
        activation.execute()
        return True
    return False


def _complete_persisted_receive_task(process):
    """Close a receive node when the batch already records confirmed receipt.

    Older processes can retain an assigned receive node after the batch was
    marked received through the dashboard. The persisted batch state is the
    source of truth for that gate, so it is safe to reconcile the stale node
    even when Viewflow had assigned it to a user.
    """
    for task in process.task_set.select_for_update().all():
        node = task.flow_task
        if (
            not node
            or node.name != "receive"
            or task.status not in {"NEW", "ASSIGNED", "STARTED"}
        ):
            continue

        activation = node.activation_class(task)
        if task.status in {"NEW", "ASSIGNED"}:
            if task.status == "NEW":
                task.status = "ASSIGNED"
                task.save(update_fields=["status"])
            activation.start(None)
        activation.execute()
        return True
    return False


@transaction.atomic
def advance_analyst_assignment_workflow(
    process,
    *,
    assigned_by=None,
    http_request=None,
    automatic=False,
):
    """Sync a direct assignment with an already waiting Viewflow assignment task.

    Analyst assignment can also be submitted from the request page or an
    assignment notification. When the flow is waiting at its assignment node,
    complete that node here so the assigned analyst immediately receives the
    receiving checklist. Automatic assignment can complete an unclaimed
    assignment node as a system action. Intake and checklist nodes are never
    skipped by this helper.
    """
    if process is None or not process.pk:
        return False

    process = (
        ChemicalAnalysisProcess.objects.select_for_update(of=("self",))
        .select_related("analysis_request", "batch")
        .get(pk=process.pk)
    )
    if not process.analysis_request_id or not process.has_assigned_analysts:
        return False

    # Reconcile processes created before dashboard intake began auto-closing
    # its Viewflow receive node. Receipt itself is already persisted on the
    # batch; this only aligns the process and its task graph with that fact.
    if (
        process.batch_id
        and process.batch.status == ChemicalBatch.Status.RECEIVED
    ):
        if process.status == ChemicalAnalysisProcess.WorkflowStatus.CREATED:
            process.transition_to(
                ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
                auto=True,
            )
        completed_receive_task = _complete_persisted_receive_task(process)
        if not completed_receive_task and any(
            task.flow_task
            and task.flow_task.name == "receive"
            and task.status in {"NEW", "ASSIGNED", "STARTED"}
            for task in process.task_set.all()
        ):
            return False

    if (
        process.batch_id
        and not process.batch.inspections.filter(
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status__in=(
                ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
                ChemicalBatchInspection.ReportApprovalStatus.NOT_REQUIRED,
            ),
        ).exists()
    ):
        # Manual and automatic analyst assignment helpers must not skip the
        # Inspection Committee gate. The flow is waiting at inspection.
        return False

    has_completed_checklist = process.analysis_request.checklists.filter(completed=True).exists()
    if (
        has_completed_checklist
        and process.status in {
            ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
            ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
            ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED,
        }
    ):
        checklist = (
            process.analysis_request.checklists.filter(completed=True)
            .order_by("-completed_at", "-pk")
            .first()
        )
        process.transition_to(
            ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
            performed_by=None,
            extra_fields={
                "checklist_completed_at": process.checklist_completed_at
                or (checklist.completed_at if checklist else None)
                or timezone.now(),
            },
            auto=True,
        )
        _complete_unclaimed_view_task(process, "checklist")
        _complete_unclaimed_view_task(process, "complete_checklist")

    if process.status in {
        ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
        ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
        ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
    }:
        process.transition_to(
            ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED,
            performed_by=assigned_by,
            auto=automatic,
        )

    active_statuses = {"NEW", "ASSIGNED"}
    pending_assignment = None
    for task in process.task_set.select_for_update().all():
        node = task.flow_task
        if (
            node
            and node.name == "assign_analysts"
            and task.status in active_statuses
        ):
            pending_assignment = (task, node)
            break

    if pending_assignment is None:
        return False

    task, node = pending_assignment
    activation = node.activation_class(task)
    if automatic:
        if task.status == "NEW":
            # The system has already validated and recorded the eligible
            # analyst assignment. Move only this unclaimed assignment node
            # into Viewflow's executable state before completing it.
            task.status = "ASSIGNED"
            task.save(update_fields=["status"])
        elif task.owner_id is not None:
            # Respect a manager who has already claimed the assignment task.
            return False
        activation.start(None)
        assignment_mode = "AUTOMATIC"
    else:
        if assigned_by is None:
            return False
        if task.status == "NEW":
            if not node.can_assign(assigned_by, task):
                return False
            activation.assign(assigned_by)
        elif task.status == "ASSIGNED" and task.owner_id != assigned_by.pk:
            # Do not take over a task another staff member has already claimed.
            return False
        if not node.can_execute(assigned_by, task):
            return False
        activation.start(http_request)
        assignment_mode = "MANUAL"

    data = task.data if isinstance(task.data, dict) else {}
    data.update(
        assignment_mode=assignment_mode,
        assigned_analyst_ids=list(
            process.assigned_analysts.values_list("pk", flat=True)
        ),
        assigned_at=timezone.now().isoformat(),
        assignment_completed_by_id=assigned_by.pk if assigned_by else None,
    )
    task.data = data
    task.save(update_fields=["data"])
    activation.execute()
    return True


class ReceiveChemicalBatchTaskView(ChemicalWorkflowTaskView):
    form_class = ReceiveChemicalBatchForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(batch=self.get_batch(), process=self.get_process(), user=self.request.user)
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.receive_chemical_batch")
        self.require_status(
            ChemicalAnalysisProcess.WorkflowStatus.CREATED,
            ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
        )
        batch = self.get_batch()
        if batch.status != ChemicalBatch.Status.RECEIVED:
            raise ValidationError("The chemical batch must be in RECEIVED state.")
        remarks = (form.cleaned_data.get("remarks") or "").strip()
        if remarks:
            batch.remarks = remarks
            batch.save(update_fields=["remarks", "updated_at"])
        process = self.get_process()
        process.transition_to(
            ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
            performed_by=self.request.user,
        )
        return batch


class ChemicalBatchInspectionTaskView(ChemicalWorkflowTaskView):
    form_class = ChemicalBatchInspectionForm

    def submit_confirmation_required(self, form):
        return False

    def _require_appointed_member(self):
        from ca.services.inspection_committee import (
            can_access_committee_inspection_form,
            committee_attendance_status,
            is_active_committee_secretary,
        )

        batch = self.get_batch()
        if not is_active_committee_secretary(self.request.user, batch.treatment_plant_id):
            raise PermissionDenied("Action restricted: Only the appointed Inspection Committee secretary may submit this checklist.")
        attendance = committee_attendance_status(batch)
        if not attendance["quorum_possible"]:
            raise PermissionDenied("Quorum unmet: Appoint at least one additional active committee member alongside the secretary.")
        if not attendance["network_configured"]:
            raise PermissionDenied("Configuration required: Treatment plant committee attendance policy is not configured.")
        if not attendance["quorum_met"]:
            raise PermissionDenied(
                f"Inspection locked: Two-thirds committee quorum required "
                f"({attendance['quorum_present_count']}/{attendance['quorum_member_count']} present; "
                f"{attendance['required_count']} required)."
            )
        if not can_access_committee_inspection_form(self.request.user, batch, attendance=attendance):
            raise PermissionDenied("Prerequisite pending: The appointed secretary must confirm receipt attendance first.")
        return batch

    def get_inspection(self):
        if not hasattr(self, "_inspection"):
            batch = self.get_batch()
            inspection = batch.inspections.order_by("-attempt").first()
            if (
                inspection is None
                or inspection.status == ChemicalBatchInspection.Status.FAIL
                or (
                    inspection.report_approval_status == ChemicalBatchInspection.ReportApprovalStatus.REJECTED
                    and inspection.reviewed_at
                    and inspection.supply_chain_decision == ChemicalBatchInspection.SupplyChainDecision.REINSPECT
                )
            ):
                inspection = ChemicalBatchInspection.create_attempt(batch)
            if inspection.status != ChemicalBatchInspection.Status.PENDING:
                raise ValidationError("A pending Inspection Committee attempt is not available.")
            self._inspection = inspection
        return self._inspection

    def get_form_kwargs(self):
        batch = self._require_appointed_member()
        kwargs = super().get_form_kwargs()
        process = self.get_process()
        self.assert_process_scope(process)
        kwargs.update(
            inspection=self.get_inspection(),
            batch=batch,
            user=self.request.user,
        )
        return kwargs

    def save_form(self, form):
        self._require_appointed_member()
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.RECEIVED:
            raise ValidationError("The consignment inspection must finish before analysis is requested.")
        batch = self.get_batch()
        inspection = form.save_inspection()
        self.set_task_data(
            inspection_id=inspection.pk,
            inspection_attempt=inspection.attempt,
            inspection_status=inspection.status,
            sampling_stage=inspection.sampling_stage,
            failed_criteria=inspection.failed_criteria,
        )
        return inspection

    def keep_task_open(self, result):
        return bool(
            isinstance(result, ChemicalBatchInspection)
            and result.status == ChemicalBatchInspection.Status.PENDING
            and getattr(result, "_sampling_escalated_to", None)
        )

    def after_task_success(self, *, process, task_name, result):
        if task_name != "inspection_committee" or not isinstance(result, ChemicalBatchInspection):
            return

        batch = (
            ChemicalBatch.objects
            .select_related("chemical")
            .get(pk=process.batch_id)
        )
        from ca.services.workflow_notifications import close_workflow_alerts

        close_workflow_alerts(ChemicalWorkflowAlert.objects.filter(
            batch_id=batch.pk,
            alert_type="ca_inspection_committee_receipt",
        ))
        chemical_name = batch.chemical.name if batch.chemical_id else "Chemical"
        batch_reference = batch.sample_id or batch.batch_number or str(batch.pk)
        completed_on = timezone.localtime(result.completed_at).strftime("%A, %d %B %Y")

        if result.status == ChemicalBatchInspection.Status.PASS:
            from ca.services.committee_approval import notify_inspection_report_review

            notify_inspection_report_review(result)
            messages.success(
                self.request,
                (
                    f"Committee inspection for {chemical_name}; chemical batch {batch_reference} "
                    f"on {completed_on} is complete and awaits committee report approval."
                ),
                extra_tags="committee-inspection-success",
            )
            return

        messages.warning(
            self.request,
            (
                f"Committee inspection for {chemical_name}; chemical batch {batch_reference} "
                f"on {completed_on} was completed and did not meet acceptance criteria. "
                "The consignment has been forwarded to the Supply Chain Manager for disposition."
            ),
            extra_tags="committee-inspection-review",
        )


class ChemicalInspectionReportGateTaskView(ChemicalWorkflowTaskView):
    form_class = ChemicalInspectionReportGateForm

    def get_inspection(self):
        inspection = self.get_batch().inspections.order_by("-attempt").first()
        if inspection is None or inspection.status != ChemicalBatchInspection.Status.PASS:
            raise ValidationError("A completed committee inspection is required.")
        return inspection

    def get_context_data(self, *, form, **extra):
        context = super().get_context_data(form=form, **extra)
        inspection = self.get_inspection()
        context.update(
            inspection=inspection,
            report_approval_status=inspection.report_approval_status,
            report_approval_threshold=inspection.approval_threshold,
            report_approval_count=inspection.report_votes.filter(decision="APPROVE").count(),
        )
        return context

    def save_form(self, form):
        inspection = self.get_inspection()
        if inspection.report_approval_status == ChemicalBatchInspection.ReportApprovalStatus.PENDING:
            raise ValidationError("Present committee members must approve or reject the report from its review link.")
        return inspection


class SupplyChainInspectionReviewTaskView(ChemicalWorkflowTaskView):
    form_class = SupplyChainInspectionReviewForm

    def get_inspection(self):
        if not hasattr(self, "_inspection"):
            self._inspection = (
                self.get_batch().inspections
                .filter(reviewed_at__isnull=True)
                .filter(
                    Q(status=ChemicalBatchInspection.Status.FAIL)
                    | Q(report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.REJECTED)
                )
                .order_by("-attempt")
                .first()
            )
            if self._inspection is None:
                raise ValidationError("There is no failed inspection awaiting Supply Chain review.")
        return self._inspection

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        self.assert_process_scope(self.get_process())
        kwargs.update(inspection=self.get_inspection(), user=self.request.user)
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.reject_chemical_batch")
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.RECEIVED:
            raise ValidationError("Supply Chain inspection review must finish before analysis begins.")
        inspection = form.save_review()
        decision = form.cleaned_data["decision"]
        if decision == ChemicalBatchInspection.SupplyChainDecision.REINSPECT:
            next_inspection = ChemicalBatchInspection.create_attempt(self.get_batch())
            self.set_task_data(
                decision=decision,
                inspection_id=inspection.pk,
                next_inspection_id=next_inspection.pk,
            )
        else:
            reason = f"Failed consignment inspection attempt {inspection.attempt}. {inspection.supply_chain_remarks}".strip()
            process.mark_rejected(
                performed_by=self.request.user,
                reason=reason,
                permission="ca.reject_chemical_batch",
            )
            batch = self.get_batch()
            batch.refresh_from_db()
            if batch.status != ChemicalBatch.Status.REJECTED or not process.rejected_at:
                raise ValidationError("The rejected consignment could not be placed on the supplier-collection clock.")
            batch.supplier_collection_due_at = process.rejected_at + datetime.timedelta(hours=24)
            batch.save(update_fields=("supplier_collection_due_at", "updated_at"))
            from .services.workflow_notifications import create_workflow_alert

            create_workflow_alert(
                batch=batch,
                alert_type="ca_supplier_collection_due",
                title="Rejected consignment: supplier collection required",
                message=(
                    f"{batch.supplier.name} must collect rejected consignment {batch.sample_id} "
                    f"by {timezone.localtime(batch.supplier_collection_due_at):%d %b %Y %H:%M}."
                ),
                url=f"/ca/batches/{batch.pk}/?stage=disposition",
                severity="high",
                dedupe_key=f"supplier-collection-due:{batch.pk}",
                permissions=("ca.return_chemical_batch",),
            )
            self.set_task_data(
                decision=decision,
                inspection_id=inspection.pk,
                rejection_reason=reason,
                supplier_collection_due_at=batch.supplier_collection_due_at.isoformat(),
            )
        return inspection


class CreateChemicalAnalysisRequestTaskView(ChemicalWorkflowTaskView):
    form_class = ChemicalAnalysisRequestForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        batch = self.get_batch()
        kwargs.update(
            user=self.request.user,
            batch=batch,
            process=self.get_process(),
            treatment_plant=batch.treatment_plant,
        )
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.create_analysis_request")
        process = self.get_process()
        batch = self.get_batch()
        if batch.status != ChemicalBatch.Status.RECEIVED:
            raise ValidationError("The chemical batch must be received before creating the analysis request.")
        if process.analysis_request_id:
            raise ValidationError("An analysis request already exists for this process.")
        inspection = batch.inspections.filter(status=ChemicalBatchInspection.Status.PASS).order_by("-attempt").first()
        if inspection is None or inspection.report_approval_status not in {
            ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
            ChemicalBatchInspection.ReportApprovalStatus.NOT_REQUIRED,
        }:
            raise ValidationError("The committee report must reach its approval threshold before the analysis request can be generated.")

        form.instance.batch = batch
        form.instance.requested_by = self.request.user
        request = form.save()

        process.transition_to(
            ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
            performed_by=self.request.user,
            extra_fields={"analysis_request": request},
        )

        request.auto_assign_analysts_if_due()
        return request


class AnalystAssignmentTaskView(ChemicalWorkflowTaskView):
    form_class = AnalystAssignmentForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(process=self.get_process(), user=self.request.user)
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.create_analysis_request")
        process = self.get_process()
        request = self.get_analysis_request()
        analysts = form.cleaned_data.get("analysts")
        if request.status not in {
            ChemicalAnalysisRequest.Status.PENDING,
            ChemicalAnalysisRequest.Status.IN_PROGRESS,
        }:
            raise ValidationError("Analyst assignment is only available while the analysis request is active.")
        request.assign_analysts(analysts, assigned_by=self.request.user, manual=True)
        assignment_mode = "MANUAL"
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED:
            process.transition_to(
                ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED,
                performed_by=self.request.user,
            )
        self.set_task_data(
            assignment_mode=assignment_mode,
            assigned_analyst_ids=list(request.assigned_analysts.values_list("pk", flat=True)),
            assigned_at=timezone.now().isoformat(),
        )
        return request


class AnalystAutoAssignmentTaskView(ChemicalWorkflowTaskView):
    form_class = AnalystAutoAssignmentForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(process=self.get_process(), user=self.request.user)
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.create_analysis_request")
        request = self.get_analysis_request()
        if not request.assignment_overdue and not request.has_assigned_analysts:
            raise ValidationError("An analyst is already assigned to this request.")
        assigned = request.auto_assign_analysts_if_due()
        if not assigned.exists():
            raise ValidationError(
                "No owner of the Water Treatment Chemical Analysis task is rostered and available "
                "on the active Laboratory shift at this plant."
            )
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED:
            process.transition_to(
                ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED,
                performed_by=self.request.user,
            )
        self.set_task_data(
            assignment_mode="AUTOMATIC",
            assigned_analyst_ids=list(assigned.values_list("pk", flat=True)),
            assigned_at=timezone.now().isoformat(),
        )
        return request


class ChecklistTaskView(ChemicalWorkflowTaskView):
    form_class = ChecklistForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        analysis_request = self.get_analysis_request()
        kwargs.update(
            request=analysis_request,
            user=self.request.user,
            process=self.get_process(),
            batch=self.get_batch(),
            instance=(
                analysis_request.checklists
                .filter(completed=False)
                .order_by("-pk")
                .first()
            ),
        )
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.complete_receiving_checklist")
        self.require_active_user()
        process = self.get_process()
        if not self.request.user.is_superuser and not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied(assigned_analyst_consult_message(process))
        if self.get_analysis_request().checklists.filter(completed=True).exists():
            raise ValidationError("The receiving checklist is already complete.")
        self.require_status(
            ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
            ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
            ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED,
            ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
        )
        action = self.request.POST.get("checklist_action", "save_close")
        if action not in {"start_analysis", "save_close"}:
            raise ValidationError("Submit the completed receiving checklist to continue.")

        checklist = form.save()
        checklist.mark_completed(performed_by=self.request.user)
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST:
            process.transition_to(
                ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
                performed_by=self.request.user,
                extra_fields={
                    "checklist_completed_at": checklist.completed_at or timezone.now(),
                },
            )
        elif not process.checklist_completed_at:
            process.checklist_completed_at = checklist.completed_at or timezone.now()
            process.save(update_fields=["checklist_completed_at", "updated_at"])

        self.set_task_data(
            checklist_id=checklist.pk,
            completed_by_id=self.request.user.pk,
            completed_at=checklist.completed_at.isoformat() if checklist.completed_at else timezone.now().isoformat(),
            next_action="open_ordered_analysis_workbench",
        )

        # The checklist is the analyst's final readiness confirmation. Start
        # analysis in this same submission so the flow advances directly to
        # the first standardization or assay tab without another confirmation.
        if process.is_authorized_analyst(self.request.user):
            process.move_to_analysis(performed_by=self.request.user)
            process.mark_analysis_started(performed_by=self.request.user)

        return checklist

class CompleteChecklistTaskView(ChemicalWorkflowTaskView):
    form_class = CompleteChecklistForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(
            user=self.request.user,
            process=self.get_process(),
            batch=self.get_batch(),
        )
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.complete_receiving_checklist")
        process = self.get_process()
        request = self.get_analysis_request()
        checklist = (
            ChecklistForWaterTreatmentChemicalAnalysis.objects
            .select_for_update()
            .filter(chemical_analysis_request=request)
            .order_by("-pk")
            .first()
        )
        if checklist is None:
            raise ValidationError("The receiving checklist must exist before completion.")
        if not checklist.completed:
            checklist.completed = True
            checklist.completed_at = timezone.now()
            checklist.completed_by = self.request.user
            checklist.save(update_fields=["completed", "completed_at", "completed_by", "updated_at"])
        process.transition_to(
            ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
            performed_by=self.request.user,
            extra_fields={
                "checklist_completed_at": process.checklist_completed_at or checklist.completed_at or timezone.now(),
            },
        )
        return process


class StartAnalysisTaskView(ChemicalWorkflowTaskView):
    form_class = StartAnalysisForm

    def get_context_data(self, *, form, **extra):
        context = super().get_context_data(form=form, **extra)
        process = self.get_process()
        parameters = sorted(
            list(process.required_specifications().select_related("method")),
            key=analysis_parameter_order_key,
        )
        standardization_first = any(
            RecordTestResultTaskView._parameter_requires_standardization(parameter)
            for parameter in parameters
        )
        analysis_steps = []
        if standardization_first:
            analysis_steps.append({
                "label": "Reagent standardization",
                "kind": "standardization",
            })
        analysis_steps.extend(
            {"label": parameter.parameter_name, "kind": "parameter"}
            for parameter in parameters
        )
        request = process.analysis_request
        context.update(
            analysis_start_steps=analysis_steps,
            analysis_start_standardization_first=standardization_first,
            analysis_start_analysts=list(request.assigned_analysts.all()) if request else [],
        )
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.start_chemical_analysis")
        process = self.get_process()
        if process.status not in {
            ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
            ChemicalAnalysisProcess.WorkflowStatus.ASSIGNED,
        }:
            raise ValidationError("Chemical analysis can only start after the receiving checklist is complete.")
        if not process.analysis_ready:
            raise ValidationError("A completed receiving checklist is required before analysis.")
        request = self.get_analysis_request()
        if not request.has_assigned_analysts:
            request.auto_assign_analysts_if_due()
            request.refresh_from_db()
        if not request.has_assigned_analysts:
            raise ValidationError(
                "No eligible analyst could be assigned from the active Laboratory shift. "
                "Assign a currently rostered analyst before starting the analysis."
            )
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied(assigned_analyst_consult_message(process))
        process.move_to_analysis(performed_by=self.request.user)
        process.mark_analysis_started(performed_by=self.request.user)
        process.refresh_from_db()
        return process


class RecordTestResultTaskView(ChemicalWorkflowTaskView):
    form_class = BatchTestResultForm

    def _required_parameters(self):
        parameters = list(
            self.get_process()
            .required_specifications()
            .select_related("method")
            .order_by("pk")
        )
        return self._ordered_parameters(parameters)

    @staticmethod
    def _parameter_order_key(parameter):
        return analysis_parameter_order_key(parameter)

    def _ordered_parameters(self, parameters):
        return sorted(parameters, key=self._parameter_order_key)

    @staticmethod
    def _parameter_requires_standardization(parameter):
        method = getattr(parameter, "method", None)
        definitions = method.get_input_definitions() if method else []
        if isinstance(definitions, str):
            try:
                definitions = json.loads(definitions)
            except (TypeError, ValueError):
                definitions = []
        if not isinstance(definitions, (list, tuple)):
            return False
        return any(
            isinstance(definition, dict) and definition.get("uses_standardization")
            for definition in definitions
        )

    def _has_compatible_standardization(self, parameter, form=None):
        if parameter is None:
            return False
        value = (
            form["standardization"].value()
            if form is not None and "standardization" in form.fields
            else self.request.GET.get("standardization", "")
        )
        if value in (None, "") or not str(value).isdigit():
            return False
        return self._standardizations_for_parameter(parameter).filter(pk=int(value)).exists()

    def _completed_results(self):
        results = (
            BatchTestResult.objects
            .filter(batch=self.get_batch())
            .exclude(status__isnull=True)
            .exclude(status="")
            .select_related("parameter")
            .order_by("-tested_at", "-pk")
        )
        by_parameter = {}
        for result in results:
            by_parameter.setdefault(result.parameter_id, result)
        return by_parameter

    def _result_page_url(self, *, tab, parameter_id=None, standardization_id=None, fresh_std=False):
        params = {"tab": tab}
        if parameter_id:
            params["parameter_id"] = parameter_id
        if standardization_id:
            params["standardization"] = standardization_id
        if fresh_std:
            params["fresh_std"] = "1"
        return f"{self.request.path}?{urlencode(params)}"

    def _ph_procedure_events(self, parameter, event_type):
        task = self.get_activation().task
        return ChemicalWorkflowEvent.objects.filter(
            process=self.get_process(),
            batch=self.get_batch(),
            event_type=event_type,
            details__task_id=task.pk,
            details__parameter_id=parameter.pk,
        ).order_by("occurred_at", "pk")

    def _ph_procedure_for_parameter(self, parameter):
        batch = self.get_batch()
        return ph_procedure_for_chemical(
            chemical=getattr(batch, "chemical", None),
            parameter=parameter,
        )

    def _ph_procedure_state(self, parameter):
        procedure = self._ph_procedure_for_parameter(parameter)
        steps = procedure["steps"]
        reading_step = procedure["reading_step"]
        final_step = procedure["final_step"]
        step_events = list(self._ph_procedure_events(parameter, "ph_procedure_step_checked"))
        checked_steps = []
        checked_events = {}
        for event in step_events:
            try:
                number = int((event.details or {}).get("step_number"))
            except (TypeError, ValueError):
                continue
            if number == len(checked_steps) + 1:
                checked_steps.append(number)
                checked_events[number] = event

        reading_event = (
            self._ph_procedure_events(parameter, "ph_stabilized_reading_recorded")
            .order_by("-occurred_at", "-pk")
            .first()
        )
        reading = (reading_event.details or {}).get("reading") if reading_event else None
        complete = len(checked_steps) == len(steps)
        next_step = None if complete else len(checked_steps) + 1
        last_event = checked_events.get(len(checked_steps)) if checked_steps else None
        wait_seconds = int(
            (procedure.get("step_wait_seconds") or {}).get(next_step, 5)
            if next_step is not None else 0
        )
        next_available_at = (
            last_event.occurred_at + datetime.timedelta(seconds=wait_seconds)
            if last_event and not complete else None
        )
        remaining = (
            max(0, math.ceil((next_available_at - timezone.now()).total_seconds()))
            if next_available_at else 0
        )
        return {
            "checked_steps": checked_steps,
            "next_step": next_step,
            "next_available_at": next_available_at.isoformat() if next_available_at else None,
            "remaining_seconds": remaining,
            "wait_seconds": wait_seconds,
            "can_check": bool(next_step and remaining == 0 and (next_step != final_step or reading is not None)),
            "reading": str(reading) if reading is not None else "",
            "reading_recorded": reading is not None,
            "reading_prompt_due": reading_step in checked_steps and not complete and reading is None,
            "can_edit_reading": reading_step in checked_steps and not complete,
            "complete": complete,
            "step_count": len(steps),
            "reading_step": reading_step,
            "final_step": final_step,
            "procedure_key": procedure["key"],
        }

    def _ph_procedure_json(self, parameter, *, success=True, message="", status=200):
        state = self._ph_procedure_state(parameter)
        return JsonResponse(
            {"success": success, "message": message, "state": state},
            status=status,
        )

    def _handle_ph_procedure_action(self):
        from .services.workflow_enhancements import record_workflow_event

        parameter = self.get_next_parameter()
        if parameter is None or not is_ph_parameter(parameter):
            return JsonResponse({"success": False, "message": "The pH procedure is not active for this parameter."}, status=400)

        form = self.get_form()
        input_name = getattr(form, "ph_input_name", None)
        if not isinstance(form, FormulaDrivenChemicalAnalysisForm) or not input_name:
            return JsonResponse({"success": False, "message": "The stabilized pH reading input is not configured."}, status=400)

        procedure = self._ph_procedure_for_parameter(parameter)
        steps = procedure["steps"]
        reading_step = procedure["reading_step"]
        final_step = procedure["final_step"]
        action = self.request.POST.get("ph_procedure_action")
        state = self._ph_procedure_state(parameter)
        details = {
            "task_id": self.get_activation().task.pk,
            "parameter_id": parameter.pk,
            "procedure": procedure["key"],
            "chemical_family": procedure["chemical_family"],
        }
        if action == "save_reading":
            if not state["can_edit_reading"]:
                return self._ph_procedure_json(parameter, success=False, message=f"Complete procedure step {reading_step} before recording the stabilized reading.", status=409)
            if state["complete"]:
                return self._ph_procedure_json(parameter, success=False, message="The pH reading is locked after the final rinse step.", status=409)
            try:
                value = form.fields[input_name].clean(self.request.POST.get(input_name))
            except ValidationError as exc:
                return self._ph_procedure_json(parameter, success=False, message=" ".join(str(item) for item in exc.messages), status=400)
            record_workflow_event(
                self.get_process(),
                event_type="ph_stabilized_reading_recorded",
                action="Record stabilized pH meter reading",
                actor=self.request.user,
                details={**details, "step_number": reading_step, "reading": str(value), "unit": parameter.unit or "pH"},
            )
            return self._ph_procedure_json(parameter, message="Stabilized pH reading recorded.")

        if action != "check_step":
            return JsonResponse({"success": False, "message": "Unknown pH procedure action."}, status=400)
        try:
            step_number = int(self.request.POST.get("step_number", ""))
        except (TypeError, ValueError):
            return JsonResponse({"success": False, "message": "Select a valid procedure step."}, status=400)
        if step_number < 1 or step_number > len(steps):
            return JsonResponse({"success": False, "message": "Select a valid procedure step."}, status=400)
        if step_number in state["checked_steps"]:
            return self._ph_procedure_json(parameter, message="This procedure step is already recorded.")
        if step_number != state["next_step"]:
            return self._ph_procedure_json(parameter, success=False, message="Check each procedure step in order.", status=409)
        if state["remaining_seconds"] > 0:
            return self._ph_procedure_json(parameter, success=False, message="Wait at least 5 seconds after the previous check.", status=429)

        step_details = {**details, "step_number": step_number, "instruction": steps[step_number - 1]}
        if step_number == final_step:
            reading = state["reading"]
            if not reading:
                return self._ph_procedure_json(parameter, success=False, message="Record the stabilized pH reading in the prompt before the final rinse check.", status=400)
            try:
                submitted_reading = form.fields[input_name].clean(self.request.POST.get(input_name))
            except ValidationError as exc:
                return self._ph_procedure_json(parameter, success=False, message=" ".join(str(item) for item in exc.messages), status=400)
            if submitted_reading != Decimal(str(reading)):
                return self._ph_procedure_json(parameter, success=False, message=f"The pH value must match the reading saved at step {reading_step}.", status=400)
            step_details["reading"] = str(submitted_reading)

        record_workflow_event(
            self.get_process(),
            event_type="ph_procedure_step_checked",
            action=f"Check pH procedure step {step_number}",
            actor=self.request.user,
            details=step_details,
        )
        return self._ph_procedure_json(parameter, message=f"Procedure step {step_number} recorded.")

    def _validate_ph_procedure_completion(self, form, parameter):
        procedure = self._ph_procedure_for_parameter(parameter)
        state = self._ph_procedure_state(parameter)
        if not state["complete"]:
            raise ValidationError(f"Complete all {len(procedure['steps'])} pH procedure checks in order, waiting at least 5 seconds between checks.")
        input_name = getattr(form, "ph_input_name", None)
        if not input_name or not state["reading"]:
            raise ValidationError(f"Record the stabilized pH meter reading at procedure step {procedure['reading_step']}.")
        try:
            recorded = Decimal(str(state["reading"]))
            submitted = form.cleaned_data[input_name]
        except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
            raise ValidationError("The stabilized pH reading could not be verified.") from exc
        if submitted != recorded:
            raise ValidationError(f"The submitted pH value must match the reading recorded at procedure step {procedure['reading_step']}.")

    def _assay_procedure_events(self, parameter, event_types):
        task = self.get_activation().task
        if isinstance(event_types, str):
            event_types = (event_types,)
        return ChemicalWorkflowEvent.objects.filter(
            process=self.get_process(),
            batch=self.get_batch(),
            event_type__in=list(event_types),
            details__task_id=task.pk,
            details__parameter_id=parameter.pk,
        ).order_by("occurred_at", "pk")

    def _assay_procedure_for_parameter(self, parameter, form=None):
        if form is not None and getattr(form, "assay_procedure", None):
            return form.assay_procedure
        batch = self.get_batch()
        method = getattr(parameter, "method", None)
        definitions = method.get_input_definitions() if method is not None else []
        if isinstance(definitions, str):
            try:
                definitions = json.loads(definitions)
            except (TypeError, ValueError):
                definitions = []
        return build_assay_procedure_for_parameter(
            chemical=getattr(batch, "chemical", None),
            parameter=parameter,
            method=method,
            definitions=definitions,
            has_standardization=any(
                isinstance(d, dict) and d.get("uses_standardization")
                for d in (definitions or [])
            ),
        )

    def _alumina_procedure_for_parameter(self, parameter):
        return self._assay_procedure_for_parameter(parameter)

    @staticmethod
    def _event_names_for_procedure(procedure):
        if procedure and procedure.get("kind") == "alumina_edta":
            return "alumina_procedure_step_checked", "alumina_input_recorded"
        return "assay_procedure_step_checked", "assay_input_recorded"

    def _assay_linked_al2o3_value(self, parameter):
        if not is_basicity_parameter(parameter):
            return ""
        batch = self.get_batch()
        if batch is None:
            return ""
        for existing_res in (
            BatchTestResult.objects
            .select_related("parameter")
            .filter(batch=batch, value__isnull=False)
            .order_by("-tested_at", "-pk")
        ):
            if is_alumina_parameter(existing_res.parameter):
                return format_test_result_value(existing_res.value)
        return ""

    def _assay_procedure_state(self, parameter, form=None):
        procedure = self._assay_procedure_for_parameter(parameter, form=form)
        if not procedure:
            return None
        steps = procedure["steps"]
        step_fields = procedure["step_fields"]
        step_field_groups = procedure.get("step_field_groups") or {
            step_num: (fname,) for step_num, fname in step_fields.items()
        }
        final_step = procedure["final_step"]
        step_events = list(
            self._assay_procedure_events(
                parameter,
                ("alumina_procedure_step_checked", "assay_procedure_step_checked"),
            )
        )
        checked_steps = []
        checked_events = {}
        for event in step_events:
            try:
                number = int((event.details or {}).get("step_number"))
            except (TypeError, ValueError):
                continue
            if number == len(checked_steps) + 1:
                checked_steps.append(number)
                checked_events[number] = event

        allowed_fields = {"standardization"}
        for group in step_field_groups.values():
            allowed_fields.update(group)
        method = getattr(parameter, "method", None)
        method_definitions = method.get_input_definitions() if method else []
        if isinstance(method_definitions, str):
            try:
                method_definitions = json.loads(method_definitions)
            except (TypeError, ValueError):
                method_definitions = []
        standardization_definitions = [
            definition
            for definition in method_definitions
            if isinstance(definition, dict) and definition.get("uses_standardization")
        ] if isinstance(method_definitions, (list, tuple)) else []
        allowed_fields.update(
            str(definition.get("name") or "").strip()
            for definition in standardization_definitions
            if definition.get("name")
        )

        input_events = list(
            self._assay_procedure_events(
                parameter,
                ("alumina_input_recorded", "assay_input_recorded"),
            )
        )
        recorded_inputs = {}
        recorded_n1 = ""
        recorded_c1 = ""
        recorded_c2 = ""
        recorded_std_label = ""
        for event in input_events:
            details = event.details or {}
            field_name = str(details.get("field_name") or "").strip()
            if field_name in allowed_fields:
                recorded_inputs[field_name] = str(details.get("value") or "").strip()
                if field_name == "standardization":
                    recorded_n1 = str(details.get("n1") or details.get("standard_normality") or "").strip()
                    recorded_c1 = str(details.get("c1") or details.get("standard_normality") or "").strip()
                    recorded_c2 = str(details.get("c2") or details.get("actual_normality") or "").strip()
                    recorded_std_label = str(details.get("label") or "").strip()
                    # Map actual_normality onto basicity C1 when method binds C1 -> actual_normality
                    if procedure.get("kind") == "basicity_kemira":
                        recorded_c1 = str(details.get("actual_normality") or details.get("c1") or "").strip()

        selected_standardization_id = recorded_inputs.get("standardization", "")
        if selected_standardization_id.isdigit():
            selected_standardization = self._standardizations_for_parameter(parameter).filter(
                pk=int(selected_standardization_id)
            ).first()
            if selected_standardization is not None:
                for definition in standardization_definitions:
                    field_name = str(definition.get("name") or "").strip()
                    source = str(definition.get("standardization_value") or "actual_normality").strip()
                    if field_name not in allowed_fields or source not in {"standard_normality", "actual_normality"}:
                        continue
                    value = getattr(selected_standardization, source, None)
                    if value is not None:
                        recorded_inputs[field_name] = str(value)

        if procedure.get("kind") == "basicity_kemira":
            linked_al = self._assay_linked_al2o3_value(parameter)
            if linked_al and not recorded_inputs.get("al2o3_percent"):
                recorded_inputs["al2o3_percent"] = linked_al
            if not recorded_inputs.get("silicon_percent"):
                recorded_inputs["silicon_percent"] = "0.00"

        v_average = ""
        v_average_display = ""
        if procedure.get("derived_average") and all(recorded_inputs.get(k) for k in ("V1", "V2", "V3")):
            try:
                titres = [Decimal(recorded_inputs[k]) for k in ("V1", "V2", "V3")]
                mean_full = (sum(titres, Decimal("0")) / Decimal("3")).quantize(
                    Decimal("0.00000001"), rounding=ROUND_HALF_UP
                )
                mean_display = (sum(titres, Decimal("0")) / Decimal("3")).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP
                )
                v_average = f"{mean_full:f}".rstrip("0").rstrip(".") or "0"
                v_average_display = f"{mean_display:f}"
            except (InvalidOperation, ValueError):
                v_average = ""
                v_average_display = ""

        required_fields_all = []
        prior_required_fields = []
        for s_num in sorted(step_field_groups):
            for fname in step_field_groups[s_num]:
                if fname == "silicon_percent":
                    continue
                required_fields_all.append(fname)
                if s_num < final_step:
                    prior_required_fields.append(fname)

        pending_step = None
        pending_field = ""
        pending_fields = []
        for step_num in checked_steps:
            group = [
                fname for fname in step_field_groups.get(step_num, ())
                if fname != "silicon_percent" and not recorded_inputs.get(fname)
            ]
            if group:
                pending_step = step_num
                pending_fields = group
                pending_field = group[0]
                break

        complete = len(checked_steps) == len(steps)
        next_step = None if complete else len(checked_steps) + 1
        last_event = checked_events.get(len(checked_steps)) if checked_steps else None
        wait_seconds = int(
            (procedure.get("step_wait_seconds") or {}).get(next_step, 5)
            if next_step is not None else 0
        )
        next_available_at = (
            last_event.occurred_at + datetime.timedelta(seconds=wait_seconds)
            if last_event and not complete else None
        )
        remaining = (
            max(0, math.ceil((next_available_at - timezone.now()).total_seconds()))
            if next_available_at else 0
        )
        all_inputs_recorded = all(bool(recorded_inputs.get(key)) for key in required_fields_all)
        all_prior_inputs_recorded = all(bool(recorded_inputs.get(key)) for key in prior_required_fields)
        can_check = bool(
            next_step
            and remaining == 0
            and pending_field == ""
            and (next_step != final_step or all_prior_inputs_recorded)
        )
        inputs_payload = {
            **recorded_inputs,
            "standardization_label": recorded_std_label,
        }
        if recorded_n1:
            inputs_payload.setdefault("N1", recorded_n1)
        if procedure.get("kind") == "pac_alumina_edta":
            if recorded_c1:
                inputs_payload.setdefault("C1", recorded_c1)
            if recorded_c2:
                inputs_payload.setdefault("C2", recorded_c2)
        elif procedure.get("kind") == "basicity_kemira":
            if recorded_c1:
                inputs_payload.setdefault("C1", recorded_c1)
        else:
            for norm_field in procedure.get("standardization_normality_fields", ()):
                if norm_field not in inputs_payload and (recorded_c2 or recorded_n1):
                    inputs_payload[norm_field] = recorded_c2 or recorded_n1

        if procedure.get("derived_average"):
            inputs_payload["V"] = v_average
            inputs_payload["V_display"] = v_average_display

        return {
            "checked_steps": checked_steps,
            "next_step": next_step,
            "next_available_at": next_available_at.isoformat() if next_available_at else None,
            "remaining_seconds": remaining,
            "wait_seconds": wait_seconds,
            "can_check": can_check,
            "pending_step": pending_step,
            "pending_field": pending_field,
            "pending_fields": pending_fields,
            "prompt_due": bool(pending_field and not (complete and not pending_fields)),
            "inputs": inputs_payload,
            "all_inputs_recorded": all_inputs_recorded,
            "complete": complete,
            "step_count": len(steps),
            "final_step": final_step,
            "step_fields": {str(k): v for k, v in step_fields.items()},
            "step_field_groups": {str(k): list(v) for k, v in step_field_groups.items()},
            "step_ranges": procedure.get("step_ranges", {}),
            "procedure_key": procedure["key"],
            "procedure_kind": procedure.get("kind", "general_formula"),
        }

    def _alumina_procedure_state(self, parameter):
        return self._assay_procedure_state(parameter)

    def _assay_procedure_json(self, parameter, *, success=True, message="", status=200):
        state = self._assay_procedure_state(parameter)
        return JsonResponse(
            {"success": success, "message": message, "state": state},
            status=status,
        )

    def _alumina_procedure_json(self, parameter, *, success=True, message="", status=200):
        return self._assay_procedure_json(parameter, success=success, message=message, status=status)

    def _record_standardization_for_parameter(
        self,
        parameter,
        record,
        *,
        auto_check_step=True,
        fresh_standardization=False,
    ):
        """Record standardization input (and optionally check Step 1) for a parameter procedure."""
        from .services.workflow_enhancements import record_workflow_event

        procedure = self._assay_procedure_for_parameter(parameter)
        if not procedure:
            return False
        step_fields = procedure.get("step_fields", {})
        std_step = next((step for step, fname in step_fields.items() if fname == "standardization"), None)
        if not std_step:
            return False
        if not self._standardizations_for_parameter(parameter).filter(pk=record.pk).exists():
            return False

        step_evt_type, input_evt_type = self._event_names_for_procedure(procedure)
        task = self.get_activation().task
        details = {
            "task_id": task.pk,
            "parameter_id": parameter.pk,
            "procedure": procedure["key"],
        }
        state = self._assay_procedure_state(parameter)
        standardization_value = str(record.pk)
        standardization_already_recorded = (
            state["inputs"].get("standardization") == standardization_value
        )
        if auto_check_step and std_step == 1 and 1 not in state["checked_steps"]:
            record_workflow_event(
                self.get_process(),
                event_type=step_evt_type,
                action=f"Check assay step {std_step}",
                actor=self.request.user,
                details={
                    **details,
                    "step_number": std_step,
                    "instruction": procedure["steps"][std_step - 1],
                    "fresh_standardization": bool(fresh_standardization),
                },
            )
        if not standardization_already_recorded:
            record_workflow_event(
                self.get_process(),
                event_type=input_evt_type,
                action=f"Record assay step {std_step} (standardization)",
                actor=self.request.user,
                details={
                    **details,
                    "step_number": std_step,
                    "field_name": "standardization",
                    "value": standardization_value,
                    "n1": str(record.standard_normality or ""),
                    "c1": str(record.standard_normality or ""),
                    "c2": str(record.actual_normality or ""),
                    "standard_normality": str(record.standard_normality or ""),
                    "actual_normality": str(record.actual_normality or ""),
                    "label": str(record),
                },
            )
        return True

    def _auto_record_selected_standardization(self, parameter, form):
        """Auto-complete Step 1 when a compatible prepared standard is selected."""
        if self.request.method != "GET" or parameter is None:
            return False

        procedure = self._assay_procedure_for_parameter(parameter, form=form)
        step_fields = procedure.get("step_fields", {}) if procedure else {}
        standardization_step = next(
            (step for step, field_name in step_fields.items() if field_name == "standardization"),
            None,
        )
        if standardization_step != 1:
            return False

        selected_id = self.request.GET.get("standardization", "")
        if not selected_id and "standardization" in form.fields:
            selected_id = str(form["standardization"].value() or "")
        if not str(selected_id).isdigit():
            return False

        record = self._standardizations_for_parameter(parameter).filter(pk=int(selected_id)).first()
        if record is None:
            return False
        if not self.request.user.is_superuser and not self.request.user.has_perm("ca.record_chemical_result"):
            return False

        state = self._assay_procedure_state(parameter, form=form)
        if (
            state
            and 1 in state["checked_steps"]
            and state["inputs"].get("standardization") == str(record.pk)
        ):
            return True
        return self._record_standardization_for_parameter(parameter, record, auto_check_step=True)

    def _validate_step_range(self, procedure, field_name, cleaned_value):
        if cleaned_value is None or field_name == "standardization":
            return
        range_cfg = (procedure.get("step_ranges") or {}).get(field_name)
        if not range_cfg:
            return
        try:
            dec_val = Decimal(str(cleaned_value))
        except (InvalidOperation, ValueError, TypeError):
            return
        min_raw = range_cfg.get("min")
        max_raw = range_cfg.get("max")
        unit = range_cfg.get("unit") or ""
        unit_suffix = f" {unit}" if unit else ""
        if min_raw not in (None, ""):
            min_dec = Decimal(str(min_raw))
            if dec_val < min_dec:
                raise ValidationError(
                    f"Value must be at least {min_raw}{unit_suffix} (allowed range {min_raw}–{max_raw or '∞'}{unit_suffix})."
                )
        if max_raw not in (None, ""):
            max_dec = Decimal(str(max_raw))
            if dec_val > max_dec:
                raise ValidationError(
                    f"Value must not exceed {max_raw}{unit_suffix} (allowed range {min_raw or '0'}–{max_raw}{unit_suffix})."
                )

    def _handle_assay_procedure_action(self):
        from .services.workflow_enhancements import record_workflow_event

        parameter = self.get_next_parameter()
        form = self.get_form() if parameter is not None else None
        procedure = (
            self._assay_procedure_for_parameter(parameter, form=form)
            if parameter is not None
            else None
        )
        if parameter is None or not isinstance(form, FormulaDrivenChemicalAnalysisForm) or not procedure:
            return JsonResponse(
                {"success": False, "message": "No chronological assay procedure is active for this parameter."},
                status=400,
            )

        steps = procedure["steps"]
        step_fields = procedure["step_fields"]
        step_field_groups = procedure.get("step_field_groups") or {
            step_num: (fname,) for step_num, fname in step_fields.items()
        }
        field_to_step = {}
        for s_num, group in step_field_groups.items():
            for fname in group:
                field_to_step[fname] = s_num

        final_step = procedure["final_step"]
        step_evt_type, input_evt_type = self._event_names_for_procedure(procedure)
        action = (
            self.request.POST.get("assay_procedure_action")
            or self.request.POST.get("alumina_procedure_action")
        )
        state = self._assay_procedure_state(parameter, form=form)
        details = {
            "task_id": self.get_activation().task.pk,
            "parameter_id": parameter.pk,
            "procedure": procedure["key"],
        }

        if action == "record_input":
            # Support recording one field (field_name + value) OR a JSON map of fields for a step.
            values_json_raw = self.request.POST.get("values_json")
            if values_json_raw:
                try:
                    batch_values = json.loads(values_json_raw)
                except (TypeError, ValueError):
                    return self._assay_procedure_json(parameter, success=False, message="Invalid measurement payload.", status=400)
                if not isinstance(batch_values, dict) or not batch_values:
                    return self._assay_procedure_json(parameter, success=False, message="Enter all measurements required for this step.", status=400)
            else:
                single_field = str(self.request.POST.get("field_name") or "").strip()
                raw_val = self.request.POST.get("value")
                if raw_val in (None, ""):
                    raw_val = self.request.POST.get(single_field)
                batch_values = {single_field: raw_val}

            saved_labels = []
            for field_name, raw_value in batch_values.items():
                field_name = str(field_name or "").strip()
                required_step = field_to_step.get(field_name)
                if not required_step or field_name not in form.fields:
                    return self._assay_procedure_json(parameter, success=False, message=f"Invalid measurement field '{field_name}'.", status=400)
                if required_step not in state["checked_steps"]:
                    return self._assay_procedure_json(parameter, success=False, message=f"Complete step {required_step} before recording {field_name}.", status=409)
                # Lock edits once all steps & inputs are done, except while completing the final step's own prompt
                if state["complete"] and not state["prompt_due"]:
                    return self._assay_procedure_json(parameter, success=False, message="Procedure steps are locked after final confirmation.", status=409)

                try:
                    cleaned_value = form.fields[field_name].clean(raw_value)
                    self._validate_step_range(procedure, field_name, cleaned_value)
                except ValidationError as exc:
                    return self._assay_procedure_json(parameter, success=False, message=" ".join(str(item) for item in exc.messages), status=400)

                event_details = {**details, "step_number": required_step, "field_name": field_name}
                if field_name == "standardization":
                    if cleaned_value is None:
                        return self._assay_procedure_json(parameter, success=False, message="Select a compatible reagent standardization record.", status=400)
                    if not self._standardizations_for_parameter(parameter).filter(pk=cleaned_value.pk).exists():
                        return self._assay_procedure_json(parameter, success=False, message="Select a compatible standardization record for this parameter.", status=400)
                    event_details["value"] = str(cleaned_value.pk)
                    event_details["n1"] = str(cleaned_value.standard_normality or "")
                    event_details["c1"] = str(cleaned_value.standard_normality or "")
                    event_details["c2"] = str(cleaned_value.actual_normality or "")
                    event_details["standard_normality"] = str(cleaned_value.standard_normality or "")
                    event_details["actual_normality"] = str(cleaned_value.actual_normality or "")
                    event_details["label"] = str(cleaned_value)
                    saved_labels.append("Reagent standardization")
                else:
                    if cleaned_value is None and field_name != "silicon_percent":
                        return self._assay_procedure_json(parameter, success=False, message=f"Enter a valid value for {field_name}.", status=400)
                    event_details["value"] = str(cleaned_value if cleaned_value is not None else "0.00")
                    saved_labels.append(str(form.fields[field_name].label or field_name))

                record_workflow_event(
                    self.get_process(),
                    event_type=input_evt_type,
                    action=f"Record step {required_step} ({field_name})",
                    actor=self.request.user,
                    details=event_details,
                )
            return self._assay_procedure_json(parameter, message=f"{', '.join(saved_labels)} recorded.")

        if action != "check_step":
            return JsonResponse({"success": False, "message": "Unknown assay procedure action."}, status=400)

        try:
            step_number = int(self.request.POST.get("step_number", ""))
        except (TypeError, ValueError):
            return JsonResponse({"success": False, "message": "Select a valid procedure step."}, status=400)
        if step_number < 1 or step_number > len(steps):
            return JsonResponse({"success": False, "message": "Select a valid procedure step."}, status=400)
        if step_number in state["checked_steps"]:
            return self._assay_procedure_json(parameter, message="This procedure step is already recorded.")
        if step_number != state["next_step"]:
            return self._assay_procedure_json(parameter, success=False, message="Check each assay step in chronological order.", status=409)
        if state["pending_field"]:
            return self._assay_procedure_json(
                parameter,
                success=False,
                message=f"Record the measurement for step {state['pending_step']} before advancing.",
                status=409,
            )
        if state["remaining_seconds"] > 0:
            wait_seconds = int(state.get("wait_seconds") or 5)
            return self._assay_procedure_json(
                parameter,
                success=False,
                message=(
                    f"Wait for the prescribed {wait_seconds}-second procedure interval after step {step_number - 1}. "
                    "The next checkpoint will unlock automatically."
                ),
                status=429,
            )

        step_details = {**details, "step_number": step_number, "instruction": steps[step_number - 1]}
        if step_number == final_step:
            final_group = set(step_field_groups.get(final_step, ())) - {"silicon_percent"}
            prior_required = []
            for s_num, group in step_field_groups.items():
                if s_num < final_step:
                    prior_required.extend(f for f in group if f != "silicon_percent")
            missing_prior = [f for f in prior_required if not state["inputs"].get(f)]
            if missing_prior and not final_group:
                return self._assay_procedure_json(
                    parameter,
                    success=False,
                    message=f"Record all preceding measurements ({', '.join(missing_prior)}) first.",
                    status=400,
                )
            if missing_prior:
                return self._assay_procedure_json(
                    parameter,
                    success=False,
                    message=f"Record all preceding measurements ({', '.join(missing_prior)}) before completing the final step.",
                    status=400,
                )
            if procedure.get("derived_average"):
                step_details["v_average"] = state["inputs"].get("V", "")

        record_workflow_event(
            self.get_process(),
            event_type=step_evt_type,
            action=f"Check assay step {step_number}",
            actor=self.request.user,
            details=step_details,
        )
        return self._assay_procedure_json(parameter, message=f"Procedure step {step_number} recorded.")

    def _handle_alumina_procedure_action(self):
        return self._handle_assay_procedure_action()

    def _validate_assay_procedure_completion(self, form, parameter):
        procedure = self._assay_procedure_for_parameter(parameter, form=form)
        state = self._assay_procedure_state(parameter, form=form)
        if not procedure or not state or not state["complete"]:
            step_total = len(procedure["steps"]) if procedure else 5
            raise ValidationError(
                f"Complete all {step_total} procedure steps in chronological order, including each method-prescribed wait period."
            )
        step_field_groups = procedure.get("step_field_groups") or {}
        required_keys = []
        for s_num in sorted(step_field_groups):
            for fname in step_field_groups[s_num]:
                if fname != "silicon_percent":
                    required_keys.append(fname)
        recorded = state["inputs"]
        missing = [key for key in required_keys if not recorded.get(key)]
        if missing:
            raise ValidationError(f"Record required chronological inputs in the checklist popups before submission ({', '.join(missing)}).")

        if "standardization" in required_keys:
            selected_std = form.cleaned_data.get("standardization")
            if selected_std is None or str(selected_std.pk) != str(recorded["standardization"]):
                raise ValidationError("The selected standardization record must match the record confirmed in procedure step 1.")
        for key in required_keys:
            if key == "standardization":
                continue
            try:
                expected_dec = Decimal(str(recorded[key]))
                submitted_dec = form.cleaned_data[key]
            except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
                raise ValidationError(f"Recorded chronological value for {key} could not be verified.") from exc
            if submitted_dec != expected_dec:
                raise ValidationError(f"Submitted {key} must match the value recorded during the timed bench procedure.")

    def _validate_alumina_procedure_completion(self, form, parameter):
        return self._validate_assay_procedure_completion(form, parameter)

    @staticmethod
    def _reagent_named(fragment):
        return LaboratoryReagent.objects.filter(rname__icontains=fragment).order_by("rname", "pk").first()

    def _standardization_initial(self):
        """Preselect the configured method pair without inventing concentrations."""
        initial = {}
        batch = self.get_batch()
        parameter = None
        try:
            parameter = self.get_next_parameter()
        except Exception:
            parameter = None
        if is_basicity_parameter(parameter):
            khp = (
                self._reagent_named("Potassium Hydrogen Phthalate")
                or self._reagent_named("KHP")
            )
            naoh = (
                self._reagent_named("Sodium Hydroxide")
                or self._reagent_named("NaOH")
            )
            if khp:
                initial["standard"] = khp.pk
            if naoh:
                initial["titrant"] = naoh.pk
            return initial
        method = getattr(parameter, "method", None)
        method_tags = getattr(method, "tags", None) or []
        if isinstance(method_tags, str):
            method_tags = [method_tags]
        method_tags = {str(tag).strip().casefold() for tag in method_tags}
        if method_tags & {"quicklime_iodine", "hydrated_lime_iodine", "calcium_hypochlorite_available_chlorine"}:
            thiosulphate = (
                self._reagent_named("Sodium Thiosulphate")
                or self._reagent_named("Sodium Thiosulfate")
                or self._reagent_named("Na2S2O3")
            )
            iodine = self._reagent_named("Iodine")
            if thiosulphate:
                initial["titrant"] = thiosulphate.pk
            if iodine:
                initial["standard"] = iodine.pk
            return initial
        if method_tags & {"quicklime_sugar", "hydrated_lime_sugar"}:
            khp = self._reagent_named("Potassium Hydrogen Phthalate") or self._reagent_named("KHP")
            naoh = self._reagent_named("Sodium Hydroxide") or self._reagent_named("NaOH")
            if khp:
                initial["standard"] = khp.pk
            if naoh:
                initial["titrant"] = naoh.pk
            return initial
        is_pac = "polyaluminium chloride" in (batch.chemical.name or "").casefold()
        edta = self._reagent_named("EDTA")
        if is_pac:
            titrant = (
                self._reagent_named("Zinc Sulphate")
                or self._reagent_named("Zinc Sulfate")
                or self._reagent_named("ZnSO4")
            )
        else:
            titrant = (
                self._reagent_named("Zinc Chloride")
                or self._reagent_named("ZincChloride")
                or self._reagent_named("ZnCl2")
            )
        if edta:
            initial["standard"] = edta.pk
        if titrant:
            initial["titrant"] = titrant.pk
        return initial

    def _standardizations_for_parameter(self, parameter):
        queryset = Standardization.objects.select_related("titrant", "standard", "prepared_by")
        method = getattr(parameter, "method", None)
        definitions = method.get_input_definitions() if method else []
        if isinstance(definitions, str):
            try:
                definitions = json.loads(definitions)
            except (TypeError, ValueError):
                definitions = []
        standardization_inputs = [
            definition for definition in definitions
            if isinstance(definition, dict) and definition.get("uses_standardization")
        ]
        description = " ".join(
            str(definition.get(key, ""))
            for definition in standardization_inputs
            for key in ("name", "label", "help_text")
        ).casefold()
        if (
            "iodine" in description
            and any(token in description for token in ("thiosulphate", "thiosulfate", "na2s2o3"))
        ):
            thiosulphate = (
                Q(titrant__rname__icontains="Sodium Thiosulphate")
                | Q(titrant__rname__icontains="Sodium Thiosulfate")
                | Q(titrant__rname__icontains="Na2S2O3")
            )
            iodine = Q(standard__rname__icontains="Iodine") | Q(standard__rname__icontains="I₂")
            queryset = queryset.filter(thiosulphate & iodine)
        elif "edta" in description and ("zinc chloride" in description or "zncl2" in description):
            queryset = queryset.filter(
                (
                    Q(titrant__rname__icontains="Zinc Chloride")
                    | Q(titrant__rname__icontains="ZincChloride")
                    | Q(titrant__rname__icontains="ZnCl2")
                )
                & (
                    Q(standard__rname__icontains="EDTA")
                )
            )
        elif "edta" in description and any(
            reagent_name in description
            for reagent_name in ("zinc sulphate", "zinc sulfate", "znso4")
        ):
            queryset = queryset.filter(
                (
                    Q(titrant__rname__icontains="Zinc Sulphate")
                    | Q(titrant__rname__icontains="Zinc Sulfate")
                    | Q(titrant__rname__icontains="ZnSO4")
                )
                & Q(standard__rname__icontains="EDTA")
            )
        elif "sodium hydroxide" in description or "naoh" in description or is_basicity_parameter(parameter):
            naoh_qs = queryset.filter(
                Q(titrant__rname__icontains="Sodium Hydroxide")
                | Q(titrant__rname__icontains="NaOH")
            )
            if naoh_qs.exists():
                queryset = naoh_qs
        return queryset.order_by("-preparation_date", "-created_at", "-pk")

    @staticmethod
    def _validate_formula_specification(parameter):
        method = getattr(parameter, "method", None)
        if method is None:
            raise ValidationError(
                "No analytical method is assigned to this specification. "
                "Configure its method before recording results."
            )
        if not (method.formula or "").strip():
            raise ValidationError(
                "This analysis method has input measurements but no calculation formula. "
                "Configure the approved formula before recording results."
            )
        if not method.get_input_fields():
            raise ValidationError(
                "This analysis method has a formula but no input measurements. "
                "Configure its input fields before continuing."
            )
        method_tags = getattr(method, "tags", None) or []
        if isinstance(method_tags, str):
            method_tags = [method_tags]
        allows_unrated = "report_without_acceptance_limits" in {
            str(tag).strip().casefold() for tag in method_tags
        }
        if parameter.min_limit is None and parameter.max_limit is None and not allows_unrated:
            raise ValidationError(
                "Automated pass/fail needs a minimum or maximum specification limit. "
                "Configure the parameter limits before continuing."
            )
        method_unit = (method.unit or "").strip().casefold()
        specification_unit = (parameter.unit or "").strip().casefold()
        if method_unit and specification_unit and method_unit != specification_unit:
            raise ValidationError(
                "The method output unit does not match the chemical specification unit. "
                "Correct the method or specification setup before recording results."
            )
        if is_ph_parameter(parameter):
            matches, reason = ph_method_matches_chemical(method, getattr(parameter, "chemical", None))
            if not matches:
                raise ValidationError(reason)
        if is_basicity_parameter(parameter):
            matches, reason = basicity_method_matches_chemical(method, getattr(parameter, "chemical", None))
            if not matches:
                raise ValidationError(reason)

    def get_retest_parameter_id(self):
        value = self.get_task_data().get("retest_parameter_id")
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError("The retest parameter reference is invalid.") from exc

    def get_next_parameter(self):
        retest_parameter_id = self.get_retest_parameter_id()
        required = self._required_parameters()
        if retest_parameter_id is not None:
            parameter = next(
                (spec for spec in required if spec.pk == retest_parameter_id),
                None,
            )
            if parameter is None:
                raise ValidationError("The selected retest parameter is invalid.")
            return parameter

        completed_ids = set(self._completed_results())
        selected_id = self.request.GET.get("parameter_id")
        if selected_id:
            try:
                selected_id = int(selected_id)
            except (TypeError, ValueError) as exc:
                raise ValidationError("The selected analysis parameter is invalid.") from exc
            parameter = next(
                (spec for spec in required if spec.pk == selected_id),
                None,
            )
            if parameter is None:
                raise ValidationError("The selected analysis parameter is not required for this batch.")
            if parameter.pk in completed_ids:
                # Old tabs and post-standardization links may still point to
                # the parameter that was just completed. Resolve those stale
                # links to the next required parameter so the workflow keeps
                # moving in order instead of stranding the analyst.
                selected_id = None
        pending = self._ordered_parameters(
            spec for spec in required if spec.pk not in completed_ids
        )
        if not pending:
            return None
        next_parameter = pending[0]
        if selected_id and parameter.pk != next_parameter.pk:
            raise ValidationError(
                f"Analysis must follow the required order. Complete {next_parameter.parameter_name} next."
            )
        return next_parameter

    def get_form_kwargs(self):
        process = self.get_process()
        process.refresh_assigned_analysts()
        if not process.has_assigned_analysts:
            raise ValidationError("No active analyst is assigned to this analysis.")
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied(assigned_analyst_consult_message(process))
        kwargs = super().get_form_kwargs()
        kwargs.update(
            process=None if process.status == ChemicalAnalysisProcess.WorkflowStatus.RETEST else process,
            batch=self.get_batch(),
            analyst=self.request.user,
            user=self.request.user,
        )
        return kwargs

    def get_form(self):
        parameter = self.get_next_parameter()
        kwargs = self.get_form_kwargs()
        if parameter is None:
            if self.request.method in self.post_methods and self.request.POST.get("workflow_action") != "save_standardization":
                raise ValidationError("All required analytical parameters have been completed.")
            # The standardization tab remains available after the last result;
            # there is no result form to render in that state.
            kwargs = super().get_form_kwargs()
            return BatchTestResultForm(**kwargs)
        kwargs.pop("user", None)
        kwargs.update(
            parameter=parameter,
            batch=self.get_batch(),
            process=self.get_process(),
            analyst=self.request.user,
        )
        form = FormulaDrivenChemicalAnalysisForm(**kwargs)
        if form.is_ph_measurement and form.ph_input_name and not form.is_bound:
            procedure_state = self._ph_procedure_state(parameter)
            if procedure_state["reading"]:
                form.initial[form.ph_input_name] = procedure_state["reading"]
        if getattr(form, "uses_chronological_assay_procedure", False) and not form.is_bound:
            assay_state = self._assay_procedure_state(parameter, form=form)
            if assay_state:
                inputs = assay_state["inputs"]
                if inputs.get("standardization") and str(inputs["standardization"]).isdigit():
                    form.initial["standardization"] = int(inputs["standardization"])
                for key, val in inputs.items():
                    if key in {"standardization", "standardization_label", "V_display"}:
                        continue
                    if key in form.fields and val not in (None, ""):
                        form.initial[key] = val
        standardization_field = form.fields.get("standardization")
        if standardization_field is not None:
            compatible_records = self._standardizations_for_parameter(parameter)
            standardization_field.queryset = compatible_records
            standardization_field.required = form.standardization_mandatory
            if form.standardization_mandatory:
                standardization_field.widget.attrs["required"] = "required"
            standardization_field.widget.attrs["data-std-normalities"] = json.dumps({
                str(record.pk): {
                    "actual_normality": str(record.actual_normality) if record.actual_normality is not None else "",
                    "standard_normality": str(record.standard_normality) if record.standard_normality is not None else "",
                }
                for record in compatible_records
            })
            selected_standardization = self.request.GET.get("standardization", "")
            if selected_standardization.isdigit():
                matched_record = compatible_records.filter(pk=int(selected_standardization)).first()
                if matched_record is not None:
                    form.initial["standardization"] = matched_record.pk
                    for norm_name, defn in getattr(form, "standardization_input_definitions", {}).items():
                        src = defn.get("standardization_value") or "actual_normality"
                        src_val = getattr(matched_record, src, None)
                        if src_val is not None and not form.initial.get(norm_name):
                            form.initial[norm_name] = str(src_val)
            if form.standardization_mandatory and not compatible_records.exists():
                standardization_field.help_text = (
                    "No compatible Standardization record exists yet. Click 'Standardize fresh reagent' to run one now."
                )
            elif compatible_records.query.where.children:
                is_pac = "polyaluminium chloride" in (
                    self.get_batch().chemical.name or ""
                ).casefold()
                method = getattr(parameter, "method", None)
                method_tags = getattr(method, "tags", None) or []
                if isinstance(method_tags, str):
                    method_tags = [method_tags]
                method_tags = {str(tag).strip().casefold() for tag in method_tags}
                if is_basicity_parameter(parameter):
                    standardization_field.help_text = (
                        "Mandatory: select the Sodium Hydroxide standardization supplying C₁ (mol/L)."
                    )
                elif method_tags & {"quicklime_iodine", "hydrated_lime_iodine", "calcium_hypochlorite_available_chlorine"}:
                    standardization_field.help_text = (
                        "Mandatory: select the sodium thiosulphate titrant standardization against iodine. "
                        "This record supplies the concentrations required by the method."
                    )
                elif method_tags & {"quicklime_sugar", "hydrated_lime_sugar"}:
                    standardization_field.help_text = (
                        "Mandatory: select the standardized sodium hydroxide titrant used for this sugar assay."
                    )
                elif is_pac:
                    standardization_field.help_text = (
                        "Mandatory: choose the Zinc Sulphate / EDTA standardization supplying C1 and C2."
                    )
                else:
                    standardization_field.help_text = (
                        "Mandatory: choose the Zinc Chloride / EDTA standardization supplying N1."
                    )
        return form

    def _resolve_target_parameter_for_standardization(self):
        """Resolve standardization to the next pending assay without skipping the sequence."""
        requested_id = (
            self.request.POST.get("parameter_id")
            or self.request.GET.get("parameter_id")
        )
        required = self._required_parameters()
        completed = set(self._completed_results())
        pending = [spec for spec in required if spec.pk not in completed]
        next_parameter = pending[0] if pending else None
        if requested_id and str(requested_id).isdigit():
            requested_parameter = next(
                (spec for spec in required if spec.pk == int(requested_id)),
                None,
            )
            if requested_parameter is None:
                raise ValidationError("The selected standardization target is not required for this analysis.")
            if requested_parameter.pk in completed:
                # A stale page can submit the parameter that was just
                # completed. Route its standardization to the current next
                # parameter instead of forcing the analyst to restart.
                requested_parameter = next_parameter
            if requested_parameter is None:
                raise ValidationError("There are no pending analysis parameters for standardization.")
            if requested_parameter.pk != next_parameter.pk:
                next_label = next_parameter.parameter_name if next_parameter else "the pending analysis"
                raise ValidationError(
                    f"Analysis must follow the required order. Complete {next_label} next."
                )
            return requested_parameter
        return next_parameter

    def post(self, request, *args, **kwargs):
        if request.POST.get("ph_procedure_action"):
            return self._handle_ph_procedure_action()
        if request.POST.get("assay_procedure_action") or request.POST.get("alumina_procedure_action"):
            return self._handle_assay_procedure_action()
        if request.POST.get("workflow_action") != "save_standardization":
            return super().post(request, *args, **kwargs)

        self.require_permission("ca.record_chemical_result")
        self.require_status(
            ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
            ChemicalAnalysisProcess.WorkflowStatus.RETEST,
        )
        # Reuse the workflow's analyst assignment check for reagent work too.
        self.get_form_kwargs()
        wants_json = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or request.POST.get("response_format") == "json"
        )
        standardization_form = WorkflowStandardizationForm(request.POST)
        if standardization_form.is_valid():
            try:
                with transaction.atomic():
                    record = standardization_form.save(user=request.user)
                    target_parameter = self._resolve_target_parameter_for_standardization()
                    auto_populated = False
                    if target_parameter is not None:
                        auto_populated = self._record_standardization_for_parameter(
                            target_parameter,
                            record,
                            auto_check_step=True,
                            fresh_standardization=True,
                        )
            except ValidationError as exc:
                standardization_form.add_error(None, exc)
            else:
                redirect_url = self._result_page_url(
                    tab="parameter",
                    parameter_id=target_parameter.pk if target_parameter is not None else None,
                    standardization_id=record.pk,
                    fresh_std=True,
                )
                if wants_json:
                    state = (
                        self._assay_procedure_state(target_parameter)
                        if target_parameter is not None
                        else None
                    )
                    return JsonResponse(
                        {
                            "success": True,
                            "message": (
                                f"Standardization saved ({record.titrant.rname}: {record.actual_normality:.4f} N). "
                                + (
                                    "Step 1 auto-populated — proceed to the next step."
                                    if auto_populated
                                    else "Proceed to the active analysis parameter."
                                )
                            ),
                            "auto_populated": auto_populated,
                            "record": {
                                "id": str(record.pk),
                                "label": str(record),
                                "n1": str(record.standard_normality or ""),
                                "c1": str(record.standard_normality or ""),
                                "c2": str(record.actual_normality or ""),
                                "standard_normality": str(record.standard_normality or ""),
                                "actual_normality": str(record.actual_normality or ""),
                            },
                            "state": state,
                            "redirect_url": redirect_url,
                        }
                    )
                messages.success(
                    request,
                    f"Standardization saved: {record.titrant.rname} is {record.actual_normality:.4f} N "
                    f"(reference {record.standard.rname}: {record.standard_normality:.4f} N). "
                    "Step 1 is auto-populated — proceed to the next step.",
                )
                return redirect(redirect_url)

        if wants_json:
            return JsonResponse(
                {
                    "success": False,
                    "message": "Please correct the highlighted reagent standardization fields.",
                    "errors": {
                        field: [str(err) for err in errs]
                        for field, errs in standardization_form.errors.items()
                    },
                },
                status=400,
            )

        result_form = self.get_form()
        return render(
            request,
            self.template_name,
            self.get_context_data(
                form=result_form,
                standardization_form=standardization_form,
                open_std_modal=True,
            ),
            status=400,
        )

    def save_form(self, form):
        self.require_permission("ca.record_chemical_result")
        process = self.get_process()
        process.refresh_assigned_analysts()
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied(assigned_analyst_consult_message(process))
        expected = self.get_next_parameter()
        if isinstance(form, FormulaDrivenChemicalAnalysisForm):
            if expected is None or form.parameter.pk != expected.pk:
                raise ValidationError("The calculated result does not match the required parameter.")
            if form.is_ph_measurement:
                self._validate_ph_procedure_completion(form, expected)
            if getattr(form, "uses_chronological_assay_procedure", False):
                self._validate_assay_procedure_completion(form, expected)
            return self._save_formula_result(form, process, expected)
        parameter = form.cleaned_data.get("parameter")
        if parameter is None or expected is None or parameter.pk != expected.pk:
            raise ValidationError("The selected parameter is not currently required.")
        result = form.save()
        if result.batch_id != process.batch_id or result.parameter_id != parameter.pk:
            raise ValidationError("The recorded result does not match this analysis.")
        if process.status == ChemicalAnalysisProcess.WorkflowStatus.RETEST:
            self._record_reassignment_result(process, result)
        self.set_task_data(
            result_id=result.pk,
            parameter_id=result.parameter_id,
            result_status=result.status,
            result_recorded_at=timezone.now().isoformat(),
        )
        return result

    def _save_formula_result(self, form, process, parameter):
        self._validate_formula_specification(parameter)
        if process.status not in {
            ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
            ChemicalAnalysisProcess.WorkflowStatus.RETEST,
        }:
            raise ValidationError("Formula results can only be recorded during analysis or an assigned retest.")

        is_retest = process.status == ChemicalAnalysisProcess.WorkflowStatus.RETEST
        if is_retest and process.retest_parameter_id != parameter.pk:
            raise ValidationError("The result does not match the parameter selected for retest.")

        existing = (
            BatchTestResult.objects
            .filter(batch=process.batch, parameter=parameter)
            .first()
        )
        if existing and existing.status and not is_retest:
            raise ValidationError("This parameter already has a finalized result. Use the QA retest workflow to change it.")

        inputs = form.as_input_dictionary()
        result = existing or BatchTestResult(batch=process.batch, parameter=parameter)
        result.batch = process.batch
        result.parameter = parameter
        result.analyst = self.request.user
        result.inventory_equipment = form.cleaned_data.get("inventory_equipment")
        result.standardization = form.cleaned_data.get("standardization")
        result.reference_standard_name = (form.cleaned_data.get("reference_standard_name") or "").strip()
        result.reference_standard_lot = (form.cleaned_data.get("reference_standard_lot") or "").strip()
        result.reagent_lot_numbers = (form.cleaned_data.get("reagent_lot_numbers") or "").strip()
        result.expanded_uncertainty = form.cleaned_data.get("expanded_uncertainty")
        result.uncertainty_coverage_factor = form.cleaned_data.get("uncertainty_coverage_factor")
        result.tested_at = timezone.now()
        result.textual_result = ""
        result.method_inputs = inputs
        if is_retest:
            reason = (process.retest_reason or "").strip()
            if not reason:
                raise ValidationError("A documented retest reason is required before recording this result.")
            result.revision_reason = reason[:500]
        elif existing:
            result.revision_reason = "Finalized pending formula result from method measurements."

        value = quantize_test_result_value(parameter.method.evaluate(inputs))
        minimum = parameter.min_limit
        maximum = parameter.max_limit
        method_tags = getattr(parameter.method, "tags", None) or []
        if isinstance(method_tags, str):
            method_tags = [method_tags]
        allows_unrated = "report_without_acceptance_limits" in {
            str(tag).strip().casefold() for tag in method_tags
        }
        no_acceptance_limits = minimum is None and maximum is None
        if no_acceptance_limits and allows_unrated:
            if value < 0:
                raise ValidationError("The calculated lime assay result is negative. Check the blank, sample titres, standardization, and sample masses.")
            result.status = BatchTestResult.Status.NOT_RATED
            result.quality_flags = sorted(set(result.quality_flags or []) | {"NO_ACCEPTANCE_LIMITS"})
        else:
            passed = (minimum is None or value >= minimum) and (maximum is None or value <= maximum)
            result.status = BatchTestResult.Status.PASS if passed else BatchTestResult.Status.FAIL
        result.value = value
        if not no_acceptance_limits:
            result.quality_flags = sorted(set(result.quality_flags or []) - {"NO_ACCEPTANCE_LIMITS"})
        result.save()

        titre_entry_times = {}
        if {"V1", "V2", "V3"}.issubset(set(form.input_names)):
            for name in ("V1", "V2", "V3"):
                raw_timestamp = str(self.request.POST.get(f"titre_time_{name}", "") or "").strip()
                if not raw_timestamp or len(raw_timestamp) > 40:
                    continue
                try:
                    entered_at = datetime.datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if entered_at.tzinfo is not None:
                    titre_entry_times[name] = entered_at.astimezone(datetime.timezone.utc).isoformat()

        if is_retest:
            self._record_reassignment_result(process, result)

        if quantize_test_result_value(parameter.method.evaluate(result.method_inputs)) != quantize_test_result_value(result.value):
            raise ValidationError("The saved method inputs do not reproduce the recorded analytical value.")
        formatted_value = format_test_result_value(result.value)
        transaction.on_commit(
            lambda: messages.success(
                self.request,
                f"{parameter.parameter_name}: {formatted_value} {parameter.unit} — "
                f"{result.get_status_display()}. {result.auto_remark}",
            )
        )

        self.set_task_data(
            result_id=result.pk,
            parameter_id=result.parameter_id,
            result_status=result.status,
            result_recorded_at=timezone.now().isoformat(),
            input_record_id=result.pk,
            input_recorded=True,
            calculated_value=formatted_value if result.value is not None else None,
            titre_entry_times=titre_entry_times,
        )
        return result

    def _record_reassignment_result(self, process, result):
        investigation = ChemicalOOSInvestigation.objects.filter(
            process=process,
            parameter_id=result.parameter_id,
            status=ChemicalOOSInvestigation.Status.OPEN,
        ).first()
        if investigation:
            investigation.append_repeat(result)

    def get_context_data(self, *, form, **extra):
        context = super().get_context_data(form=form, **extra)
        parameter = self.get_next_parameter()
        if (
            parameter is not None
            and isinstance(form, FormulaDrivenChemicalAnalysisForm)
            and getattr(form, "uses_chronological_assay_procedure", False)
        ):
            self._auto_record_selected_standardization(parameter, form)
        if parameter is not None and isinstance(form, FormulaDrivenChemicalAnalysisForm):
            method = parameter.method
            method_input_names = {
                item.get("name")
                for item in (method.get_input_definitions() if method is not None else [])
                if isinstance(item, dict) and item.get("name")
            }
            titre_average_fields = []
            titre_average_label = ""
            if (
                getattr(form, "uses_derived_zinc_chloride_average", False)
                or (
                    method is not None
                    and method.method == "Complexometric Titration (EDTA Method)"
                    and {"V1", "V2", "V3"}.issubset(method_input_names)
                )
            ):
                titre_average_fields = ["V1", "V2", "V3"]
                titre_average_label = "Volume of Zinc Chloride Solution (V)"
            elif (
                method is not None
                and method.method == "Complexometric Backtitration (EDTA Method) - PAC"
                and {"V2_1", "V2_2", "V2_3"}.issubset(method_input_names)
            ):
                titre_average_fields = ["V2_1", "V2_2", "V2_3"]
                titre_average_label = "Mean zinc sulphate titre"
            setup_error = ""
            try:
                self._validate_formula_specification(parameter)
            except ValidationError as exc:
                setup_error = " ".join(str(message) for message in exc.messages)
            except Exception:
                setup_error = "The configured analysis method inputs are invalid. Ask an administrator to review the formula setup."
            field_setup_errors = getattr(form, "setup_errors", [])
            if field_setup_errors:
                setup_error = " ".join(field_setup_errors)
            no_acceptance_limits = parameter.min_limit is None and parameter.max_limit is None
            method_tags = getattr(method, "tags", None) or []
            if isinstance(method_tags, str):
                method_tags = [method_tags]
            report_only_without_limits = "report_without_acceptance_limits" in {
                str(tag).strip().casefold() for tag in method_tags
            }
            result_prompt = (
                "Enter the measured values below. The method calculates the analytical result. "
                "No acceptance range is included in the supplied KS 03-221:1983 method, so the result will be reported as Not rated for chemist assessment."
                if no_acceptance_limits and report_only_without_limits
                else (
                    "Enter the measured volumes and reagent values below. The system will calculate "
                    "the analytical result, compare it with the approved limits, set pass or fail, "
                    "and apply the configured remark."
                )
            )
            context.update(
                formula_result=True,
                task_title=f"Enter measurements · {parameter.parameter_name}",
                task_prompt=result_prompt,
                result_parameter=parameter,
                result_method=method,
                result_unit=parameter.unit,
                result_minimum=parameter.min_limit,
                result_maximum=parameter.max_limit,
                result_has_minimum=parameter.min_limit is not None,
                result_has_maximum=parameter.max_limit is not None,
                result_is_report_only_without_limits=bool(no_acceptance_limits and report_only_without_limits),
                formula_setup_error=setup_error,
                analysis_titre_average_fields=titre_average_fields,
                analysis_titre_average_label=titre_average_label,
                analysis_titre_fields=[form[name] for name in titre_average_fields],
            )
        else:
            context["formula_result"] = False

        required = self._required_parameters()
        completed = self._completed_results()
        retest_parameter_id = self.get_retest_parameter_id()
        requested_tab = self.request.GET.get("tab")
        standardization_applicable = (
            self._parameter_requires_standardization(parameter)
            if parameter is not None
            else any(self._parameter_requires_standardization(spec) for spec in required)
        )
        standardization_selected = self._has_compatible_standardization(parameter, form=form)
        result_submission = (
            self.request.method in self.post_methods
            and self.request.POST.get("workflow_action") != "save_standardization"
        )
        if requested_tab == "standardization" and standardization_applicable:
            active_tab = "standardization"
        elif standardization_applicable and parameter is None:
            active_tab = "standardization"
        elif (
            standardization_applicable
            and retest_parameter_id is None
            and not standardization_selected
            and not result_submission
        ):
            active_tab = "standardization"
        else:
            active_tab = "parameter" if parameter is not None else ""
        ph_procedure = bool(
            active_tab == "parameter"
            and parameter is not None
            and isinstance(form, FormulaDrivenChemicalAnalysisForm)
            and form.is_ph_measurement
            and form.ph_input_name
        )
        ph_procedure_meta = self._ph_procedure_for_parameter(parameter) if ph_procedure else None
        ph_procedure_state = self._ph_procedure_state(parameter) if ph_procedure else None
        assay_procedure = bool(
            active_tab == "parameter"
            and parameter is not None
            and isinstance(form, FormulaDrivenChemicalAnalysisForm)
            and getattr(form, "uses_chronological_assay_procedure", False)
        )
        assay_procedure_meta = (
            self._assay_procedure_for_parameter(parameter, form=form)
            if assay_procedure else None
        )
        assay_procedure_state = (
            self._assay_procedure_state(parameter, form=form)
            if assay_procedure else None
        )
        assay_standardizations = (
            [
                {
                    "id": str(record.pk),
                    "label": str(record),
                    "n1": str(record.standard_normality or ""),
                    "c1": str(record.standard_normality or ""),
                    "c2": str(record.actual_normality or ""),
                    "standard_normality": str(record.standard_normality or ""),
                    "actual_normality": str(record.actual_normality or ""),
                }
                for record in self._standardizations_for_parameter(parameter)
            ]
            if assay_procedure and parameter is not None else []
        )
        assay_field_defs = {}
        if assay_procedure and assay_procedure_meta and isinstance(form, FormulaDrivenChemicalAnalysisForm):
            step_ranges = assay_procedure_meta.get("step_ranges", {})
            step_groups = assay_procedure_meta.get("step_field_groups", {})
            prompted_names = {
                fname
                for group in step_groups.values()
                for fname in group
            }
            for fname in sorted(prompted_names):
                if fname == "standardization" or fname not in form.fields:
                    continue
                field_obj = form.fields[fname]
                rng = step_ranges.get(fname, {})
                assay_field_defs[fname] = {
                    "name": fname,
                    "label": str(field_obj.label or fname),
                    "unit": str(rng.get("unit") or ""),
                    "min": str(rng.get("min") or (getattr(field_obj, "min_value", "") if getattr(field_obj, "min_value", None) is not None else "")),
                    "max": str(rng.get("max") or (getattr(field_obj, "max_value", "") if getattr(field_obj, "max_value", None) is not None else "")),
                    "default": str(rng.get("default") or (field_obj.initial if field_obj.initial not in (None, "") else "")),
                    "presets": list(rng.get("presets") or ()),
                    "prompt_kind": str(rng.get("prompt_kind") or "inputs"),
                    "required": bool(field_obj.required and fname != "silicon_percent"),
                    "readonly": bool(
                        fname == "al2o3_percent"
                        and getattr(form, "linked_al2o3_result", None) is not None
                    ),
                    "help_text": str(field_obj.help_text or ""),
                }
        uses_checklist_only_entry = bool(ph_procedure or assay_procedure)
        selected_parameter_id = parameter.pk if parameter is not None else None
        standardization_url = self._result_page_url(
            tab="standardization",
            parameter_id=selected_parameter_id,
            standardization_id=self.request.GET.get("standardization"),
        )
        batch = self.get_batch()
        is_pac = "polyaluminium chloride" in (batch.chemical.name or "").casefold()
        if is_basicity_parameter(parameter):
            standardization_detail = "NaOH titrant · KHP reference"
        else:
            standardization_detail = (
                "ZnSO₄ titrant · EDTA reference"
                if is_pac else "ZnCl₂ titrant · EDTA reference"
            )
        tabs = []
        if standardization_applicable:
            tabs.append({
                "kind": "standardization",
                "title": "Standardization",
                "detail": standardization_detail,
                "url": standardization_url,
                "active": active_tab == "standardization",
                "complete": False,
                "enabled": True,
            })
        for spec in required:
            result = completed.get(spec.pk)
            is_current = parameter is not None and spec.pk == parameter.pk
            is_complete = result is not None and spec.pk != retest_parameter_id
            enabled = bool(is_current and active_tab == "parameter")
            lock_reason = ""
            if not is_complete:
                lock_reason = (
                    "Select a compatible standardization first."
                    if is_current and standardization_applicable and active_tab == "standardization"
                    else "Complete earlier analysis tabs first."
                )
            tabs.append({
                "kind": "parameter",
                "parameter": spec,
                "title": spec.parameter_name,
                "detail": spec.unit or (spec.method.unit if spec.method else "Result"),
                "url": self._result_page_url(
                    tab="parameter",
                    parameter_id=spec.pk,
                    standardization_id=self.request.GET.get("standardization"),
                ) if enabled else "",
                "active": active_tab == "parameter" and is_current,
                "complete": is_complete,
                "enabled": enabled,
                "lock_reason": lock_reason,
                "result": result,
            })

        initial = self._standardization_initial()
        standardization_form = extra.get("standardization_form") or WorkflowStandardizationForm(initial=initial)
        compatible_ids = set()
        if parameter is not None:
            compatible_ids = set(
                self._standardizations_for_parameter(parameter).values_list("pk", flat=True)
            )
        standardization_records = list(
            Standardization.objects
            .select_related("titrant", "standard", "prepared_by")
            .order_by("-preparation_date", "-created_at", "-pk")[:5]
        )
        for record in standardization_records:
            record.result_entry_url = (
                self._result_page_url(
                    tab="parameter",
                    parameter_id=parameter.pk,
                    standardization_id=record.pk,
                )
                if parameter is not None and record.pk in compatible_ids else ""
            )
        basicity_procedure = bool(
            active_tab == "parameter"
            and parameter is not None
            and isinstance(form, FormulaDrivenChemicalAnalysisForm)
            and getattr(form, "is_basicity_measurement", False)
        )
        basicity_meta = basicity_procedure_for_chemical(
            chemical=batch.chemical,
            parameter=parameter,
        ) if basicity_procedure else None
        basicity_procedure = bool(basicity_procedure and basicity_meta)
        basicity_al2o3_spec = next((spec for spec in required if is_alumina_parameter(spec)), None)
        basicity_al2o3_tab_url = ""
        if (
            basicity_procedure
            and getattr(form, "linked_al2o3_result", None) is None
            and basicity_al2o3_spec is not None
            and basicity_al2o3_spec.pk not in completed
        ):
            basicity_al2o3_tab_url = self._result_page_url(
                tab="parameter",
                parameter_id=basicity_al2o3_spec.pk,
                standardization_id=self.request.GET.get("standardization"),
            )
        context.update(
            result_tabs=tabs,
            active_result_tab=active_tab,
            result_parameter_count=len(required),
            result_completed_count=sum(
                1 for spec in required
                if spec.pk in completed and spec.pk != retest_parameter_id
            ),
            standardization_form=standardization_form,
            standardization_records=standardization_records,
            standardization_dashboard_url=reverse("standardization:dashboard"),
            open_std_modal=bool(extra.get("open_std_modal") or self.request.GET.get("open_std") == "1"),
            fresh_std=bool(self.request.GET.get("fresh_std") == "1"),
            uses_checklist_only_entry=uses_checklist_only_entry,
            ph_procedure=ph_procedure,
            ph_procedure_meta=ph_procedure_meta,
            basicity_procedure=basicity_procedure,
            basicity_procedure_meta=basicity_meta,
            basicity_linked_al2o3=getattr(form, "linked_al2o3_result", None),
            basicity_al2o3_tab_url=basicity_al2o3_tab_url,
            basicity_steps=(
                [
                    {"number": number, "instruction": instruction}
                    for number, instruction in enumerate(basicity_meta["steps"], start=1)
                ]
                if basicity_procedure and basicity_meta else []
            ),
            ph_procedure_steps=(
                [
                    {"number": number, "instruction": instruction}
                    for number, instruction in enumerate(ph_procedure_meta["steps"], start=1)
                ]
                if ph_procedure and ph_procedure_meta else []
            ),
            ph_procedure_state=ph_procedure_state,
            ph_reading_input_name=(form.ph_input_name if ph_procedure else ""),
            assay_procedure=assay_procedure,
            assay_procedure_meta=assay_procedure_meta,
            assay_procedure_state=assay_procedure_state,
            assay_standardizations=assay_standardizations,
            assay_field_defs=assay_field_defs,
            assay_procedure_steps=(
                [
                    {
                        "number": number,
                        "instruction": instruction,
                        "field_name": assay_procedure_meta["step_fields"].get(number, ""),
                        "field_group": list((assay_procedure_meta.get("step_field_groups") or {}).get(number, ())),
                    }
                    for number, instruction in enumerate(assay_procedure_meta["steps"], start=1)
                ]
                if assay_procedure and assay_procedure_meta else []
            ),
            alumina_procedure=assay_procedure,
            alumina_procedure_meta=assay_procedure_meta,
            alumina_procedure_state=assay_procedure_state,
            alumina_standardizations=assay_standardizations,
            alumina_procedure_steps=(
                [
                    {
                        "number": number,
                        "instruction": instruction,
                        "field_name": assay_procedure_meta["step_fields"].get(number, ""),
                        "field_group": list((assay_procedure_meta.get("step_field_groups") or {}).get(number, ())),
                    }
                    for number, instruction in enumerate(assay_procedure_meta["steps"], start=1)
                ]
                if assay_procedure and assay_procedure_meta else []
            ),
        )
        if active_tab == "standardization":
            context.update(
                formula_result=False,
                task_title="Reagent standardization",
                task_prompt="Run a fresh titrant standardization in the popup form or pick an approved prior run.",
            )
        return context


class RecordDynamicAnalysisInputTaskView(ChemicalWorkflowTaskView):
    form_class = DynamicChemicalAnalysisInputForm

    def get_result_id(self):
        value = self.get_task_data().get("result_id")
        if value in (None, ""):
            raise ValidationError("No analytical result is attached to this task.")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError("The analytical result reference is invalid.") from exc

    def get_test_result(self):
        process = self.get_process()
        process.refresh_assigned_analysts()
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied(assigned_analyst_consult_message(process))
        result = (
            BatchTestResult.objects
            .select_related("parameter", "parameter__method")
            .filter(pk=self.get_result_id(), batch=process.batch)
            .first()
        )
        if result is None:
            raise ValidationError("The analytical test result could not be found.")
        if result.analyst_id != self.request.user.pk:
            originator = format_user_full_name(result.analyst) if result.analyst_id else "the originating analyst"
            raise PermissionDenied(f"Action restricted: Result modifications are limited to {originator}.")
        if result.parameter is None or result.parameter.method is None:
            raise ValidationError("The analytical result must have an analysis parameter and method.")
        fields = result.parameter.method.get_input_fields()
        if isinstance(fields, str):
            fields = [value.strip() for value in fields.split(",") if value.strip()]
        if not fields:
            raise ValidationError("This analytical method does not require method inputs.")
        return result

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(
            test_result=self.get_test_result(),
            user=self.request.user,
            process=self.get_process(),
            batch=self.get_batch(),
        )
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.record_chemical_result")
        test_result = self.get_test_result()
        inputs = form.as_input_dictionary()
        model_form = ChemicalAnalysisInputForm(
            data={"test_result": test_result.pk, "inputs": json.dumps(inputs, default=str)},
            test_result=test_result,
            process=self.get_process(),
            user=self.request.user,
        )
        if not model_form.is_valid():
            raise ValidationError(model_form.errors.as_json())
        result = model_form.save()
        self.set_task_data(input_record_id=result.pk, input_recorded=True, input_recorded_at=timezone.now().isoformat())
        return result


class CompleteAnalysisTaskView(ChemicalWorkflowTaskView):
    form_class = CompleteAnalysisForm

    def get(self, request, *args, **kwargs):
        process = self.get_process()
        return redirect("ca:batch-detail", pk=process.batch_id)

    def post(self, request, *args, **kwargs):
        return self.get(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.complete_chemical_analysis")
        process = self.get_process()
        process.refresh_assigned_analysts()
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied(assigned_analyst_consult_message(process))
        if process.has_pending_tests or not process.is_analysis_complete:
            raise ValidationError("All required analytical results must be finalized before completing the analysis.")
        process.mark_analysis_completed(performed_by=self.request.user)
        process.refresh_from_db()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.QA:
            raise ValidationError("Chemical analysis did not advance to QA.")
        return process


class RetestTaskView(ChemicalWorkflowTaskView):
    form_class = RetestForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(process=self.get_process(), batch=self.get_batch(), user=self.request.user)
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.perform_chemical_retest")
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.QA:
            raise ValidationError("Retesting can only be requested during chemist review.")
        process.refresh_assigned_analysts()
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied(assigned_analyst_consult_message(process))
        parameter = form.cleaned_data.get("parameter")
        reason = (form.cleaned_data.get("reason") or "").strip()
        if parameter is None or not reason:
            raise ValidationError("A retest parameter and reason are required.")
        if not process.required_specifications().filter(pk=parameter.pk).exists():
            raise ValidationError("The selected parameter is not required for this analysis.")
        original_result = process.failed_tests.filter(parameter_id=parameter.pk).first()
        if original_result is None:
            raise ValidationError("Only a currently failed parameter can be reassigned for a repeat analysis.")
        if original_result.analyst_id == self.request.user.pk:
            raise PermissionDenied("Segregation of duties: Independent analyst verification is required for repeat analysis.")
        process.request_retest(
            parameter=parameter,
            reason=reason,
            performed_by=self.request.user,
        )
        self.set_task_data(
            retest_parameter_id=parameter.pk,
            retest_reason=reason,
            retest_requested_by_id=self.request.user.pk,
            replacement_analyst_id=self.request.user.pk,
            retest_requested_at=timezone.now().isoformat(),
        )
        return parameter


class CompleteRetestTaskView(ChemicalWorkflowTaskView):
    form_class = ConfirmActionForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.perform_chemical_retest")
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.RETEST:
            raise ValidationError("The analysis is not currently in the retest stage.")
        parameter_id = self.get_task_data().get("retest_parameter_id")
        if not parameter_id:
            raise ValidationError("No retest parameter is attached to this retest.")
        try:
            parameter_id = int(parameter_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError("The retest parameter reference is invalid.") from exc
        if process.retest_parameter_id != parameter_id:
            raise ValidationError("The workflow retest parameter does not match the saved process record.")
        result = (
            BatchTestResult.objects
            .filter(batch=process.batch, parameter_id=parameter_id)
            .first()
        )
        if result is None or not result.status:
            raise ValidationError("The required retest result has not been finalized.")
        process.mark_retest_completed(performed_by=self.request.user, result=result)
        self.set_task_data(retest_completed=True, retest_result_id=result.pk, retest_completed_at=timezone.now().isoformat())
        return process


class QAReviewTaskView(ChemicalWorkflowTaskView):
    form_class = QAReviewForm

    def _validate_reviewer_access(self, request):
        process = self.get_process()
        return validate_chemist_cert_approver(request.user, process)

    def get(self, request, *args, **kwargs):
        self._validate_reviewer_access(request)
        if request.headers.get("X-Qad-Access-Check") == "1":
            return JsonResponse({"allowed": True})
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self._validate_reviewer_access(request)
        return super().post(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.review_chemical_analysis")
        process = self.get_process()
        batch = self.get_batch()
        approver = validate_chemist_cert_approver(self.request.user, process)
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.QA:
            raise ValidationError("The analysis must be awaiting chemist review before review can be recorded.")
        if process.has_pending_tests or not process.is_analysis_complete:
            raise ValidationError("All required analytical results must be finalized before chemist review.")

        decision = str(form.cleaned_data.get("decision", "")).upper()
        remarks = (form.cleaned_data.get("remarks") or "").strip()
        failed_results = process.failed_tests.exists()
        if decision == "REJECT" and failed_results and not remarks:
            failed_parameter_names = list(
                process.failed_tests.select_related("parameter")
                .values_list("parameter__parameter_name", flat=True)[:20]
            )
            failed_parameter_summary = ", ".join(name for name in failed_parameter_names if name)
            remarks = (
                f"Non-conforming analytical results were recorded for: {failed_parameter_summary}."
                if failed_parameter_summary
                else "The batch was rejected because one or more final analytical results are non-conforming."
            )[:3000]
        inspection_report_confirmed = bool(form.cleaned_data.get("confirm_inspection_report_read"))
        analyst_checklist_confirmed = bool(form.cleaned_data.get("confirm_analyst_checklist_read"))
        if not inspection_report_confirmed or not analyst_checklist_confirmed:
            raise ValidationError("Open, read, and confirm both the Inspection Committee Report and the Analyst Checklist Report before recording QA review.")
        if decision not in {"PASS", "REJECT"}:
            raise ValidationError("Only forward Chemist Review actions (PASS or REJECT) are permitted.")
        if decision == "PASS" and process.failed_tests.exists():
            raise ValidationError("Out-of-specification results cannot pass Chemist Review or trigger CoA generation.")

        for investigation in process.oos_investigations.filter(
            status=ChemicalOOSInvestigation.Status.OPEN
        ).select_related("parameter"):
            final_result = BatchTestResult.objects.filter(
                batch=process.batch,
                parameter=investigation.parameter,
            ).first()
            if final_result is not None:
                investigation.close(
                    actor=self.request.user,
                    disposition=f"Closed during Chemist Review ({decision.lower()}). Remarks: {remarks or 'none'}",
                    comparison={
                        "final_result": ChemicalOOSInvestigation.result_snapshot(final_result),
                        "chemist_decision": decision,
                        "remarks": remarks,
                    },
                )

        open_capa = list(
            ChemicalCorrectiveAction.objects.select_for_update()
            .filter(process=process, status=ChemicalCorrectiveAction.Status.OPEN)
        )
        for action in open_capa:
            action.review(
                actor=self.request.user,
                accepted=(decision == "PASS"),
                notes=remarks or "Closed upon unified Chemist Review.",
            )

        now = timezone.now()
        process.qa_officer = self.request.user
        process.qa_reviewed_at = now
        process.save(update_fields=["qa_officer", "qa_reviewed_at", "updated_at"])

        coa_id = None
        certificate_number = ""
        if decision == "PASS":
            process.mark_approved(approved_by=self.request.user)
            batch.refresh_from_db()
            try:
                with transaction.atomic():
                    coa, _ = ChemicalCoA.objects.select_for_update().get_or_create(batch=batch)
                    if not coa.is_approved:
                        coa.prepare_for_generation()
                        coa.save(generate_assets=False, regenerate_watermark=True)
                        coa.approve(approved_by=self.request.user)
                    else:
                        coa.prepare_for_generation()
                    _generate_coa_assets(coa, force=True)
                    coa.refresh_from_db()
                    if not coa.is_approved or not coa.pdf_file or not coa.qr_code:
                        raise ValidationError("The Certificate of Analysis could not be signed, stamped, and generated completely.")
                    batch.coa_generated = True
                    batch.save(update_fields=["coa_generated", "updated_at"])
                    coa_id = coa.pk
                    certificate_number = coa.certificate_number
            except DatabaseError as exc:
                logger.exception("Database error while automatically generating CoA for batch %s", batch.pk)
                raise ValidationError(
                    "The Certificate of Analysis could not be generated because a database write failed."
                ) from exc

            self.set_task_data(
                decision="PASS",
                remarks=remarks,
                reviewed_by_id=self.request.user.pk,
                reviewed_at=now.isoformat(),
                coa_id=coa_id,
                coa_generated=True,
                coa_approved=True,
                coa_approved_by_id=self.request.user.pk,
                cert_approver_id=approver.pk,
                inspection_report_confirmed=True,
                analyst_checklist_confirmed=True,
            )
            messages.success(
                self.request,
                f"Chemist Review accepted for batch {batch.batch_number}. Certificate of Analysis ({certificate_number}) has been signed, stamped, and issued automatically.",
            )
        else:
            process.mark_rejected(
                performed_by=self.request.user,
                reason=remarks,
                permission="ca.review_chemical_analysis",
            )
            coa = None
            report_generation_failed = False
            if failed_results:
                try:
                    from .services.coa_generation import generate_nonconforming_coa_report

                    coa = generate_nonconforming_coa_report(
                        process=process,
                        actor=self.request.user,
                    )
                    batch.refresh_from_db()
                    coa_id = coa.pk
                    certificate_number = coa.certificate_number
                except (DatabaseError, ValidationError):
                    logger.exception(
                        "Unable to generate a non-conforming Certificate of Analysis after rejecting batch %s",
                        batch.pk,
                    )
                    report_generation_failed = True
            self.set_task_data(
                decision="REJECT",
                remarks=remarks,
                reviewed_by_id=self.request.user.pk,
                reviewed_at=now.isoformat(),
                coa_id=coa_id,
                coa_generated=bool(coa),
                coa_approved=False,
                nonconforming_certificate=bool(coa),
                inspection_report_confirmed=True,
                analyst_checklist_confirmed=True,
            )
            if coa:
                messages.warning(
                    self.request,
                    f"Batch {batch.batch_number} rejected and routed to Supplier Return. Non-conforming Certificate of Analysis {certificate_number} was generated for record keeping; it is not approved and does not authorize use.",
                )
            elif report_generation_failed:
                messages.warning(
                    self.request,
                    f"Batch {batch.batch_number} rejected and routed to Supplier Return. The non-conforming Certificate of Analysis could not be generated; an authorized cert approver can retry from the batch quality panel.",
                )
            else:
                messages.warning(
                    self.request,
                    f"Batch {batch.batch_number} rejected during Chemist Review and routed to Supplier Return.",
                )

        from .services.workflow_enhancements import record_workflow_event

        record_workflow_event(
            process,
            event_type="qa_review_recorded",
            action=(
                f"Chemist review & CoA auto-issued ({certificate_number})"
                if decision == "PASS"
                else (
                    f"Chemist review rejected; non-conforming Certificate of Analysis generated ({certificate_number})"
                    if coa_id
                    else "Chemist review decision: rejected"
                )
            ),
            actor=self.request.user,
            from_status=ChemicalAnalysisProcess.WorkflowStatus.QA,
            to_status=process.status,
            details={
                "decision": decision,
                "remarks": remarks,
                "coa_id": coa_id,
                "certificate_number": certificate_number,
                "coa_auto_approved": decision == "PASS",
                "nonconforming_certificate": bool(decision == "REJECT" and coa_id),
                "coa_generation_failed": bool(decision == "REJECT" and report_generation_failed),
                "inspection_report_confirmed": True,
                "analyst_checklist_confirmed": True,
            },
        )
        return process


class CAPATaskView(ChemicalWorkflowTaskView):
    form_class = CAPAForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.review_chemical_analysis")
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.QA:
            raise ValidationError("CAPA can only be initiated during chemist review.")
        decision_data = self.get_task_data()
        action = ChemicalCorrectiveAction.submit(
            process=process,
            actor=self.request.user,
            qa_observation=decision_data.get("remarks"),
            corrective_action=form.cleaned_data.get("corrective_action"),
            preventive_action=form.cleaned_data.get("preventive_action"),
        )
        from .services.workflow_notifications import create_workflow_alert

        create_workflow_alert(
            batch=process.batch,
            request=process.analysis_request if process.analysis_request_id else None,
            alert_type="ca_capa_review",
            title="Corrective action awaits independent QA verification",
            message=f"CAPA for batch {process.batch.sample_id} was submitted and requires an independent chemist review.",
            url="/ca/tasks/",
            severity="high",
            dedupe_key=f"capa-review:{action.pk}",
            permissions=("ca.review_chemical_analysis",),
            exclude_user_ids=[
                *process.assigned_analysts.values_list("pk", flat=True),
                self.request.user.pk,
            ],
        )
        self.set_task_data(
            capa_submitted=True,
            corrective_action=(form.cleaned_data.get("corrective_action") or "").strip(),
            preventive_action=(form.cleaned_data.get("preventive_action") or "").strip(),
            corrective_action_id=action.pk,
            capa_submitted_by_id=self.request.user.pk,
            capa_submitted_at=timezone.now().isoformat(),
        )
        from .services.workflow_enhancements import record_workflow_event

        record_workflow_event(
            process,
            event_type="capa_submitted",
            action="corrective and preventive actions submitted",
            actor=self.request.user,
            from_status=process.status,
            to_status=process.status,
            details={"capa_id": action.pk, "qa_observation": action.qa_observation},
        )
        return process


class ApprovalTaskView(ChemicalWorkflowTaskView):
    form_class = ApprovalForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.approve_chemical_batch")
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.QA:
            raise ValidationError("Chemical analysis approval is only available after chemist review.")
        if process.has_pending_tests or process.failed_tests.exists() or not process.is_analysis_complete:
            raise ValidationError("The analysis must be complete with no failed results before approval.")
        if not process.is_independent_approver(self.request.user):
            raise PermissionDenied("Segregation of duties: Batch approval requires independence from analysis and QA review.")
        if str(form.cleaned_data.get("decision", "APPROVE")).upper() != "APPROVE":
            raise ValidationError("Only APPROVE is valid at this stage.")
        process.mark_approved(approved_by=self.request.user)
        process.refresh_from_db()
        return process


class GenerateChemicalCoATaskView(ChemicalWorkflowTaskView):
    form_class = CoAGenerationForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.approve_chemical_coa")
        process = self.get_process()
        batch = self.get_batch()
        has_failed_results = process.failed_tests.exists()
        if has_failed_results:
            from .services.coa_generation import generate_nonconforming_coa_report

            coa = generate_nonconforming_coa_report(
                process=process,
                actor=self.request.user,
            )
            self.set_task_data(
                coa_id=coa.pk,
                coa_generated=True,
                coa_approved=False,
                nonconforming_certificate=True,
            )
            return coa

        standard_generation = bool(
            process.status == ChemicalAnalysisProcess.WorkflowStatus.APPROVED
            and batch.status == ChemicalBatch.Status.APPROVED
        )
        if not standard_generation:
            raise ValidationError(
                "A standard CoA can only be generated for an approved batch. Failed analyses use the non-conforming reporting path after rejection."
            )
        try:
            # Isolate CoA and file metadata writes from Viewflow's wider task
            # transaction. A swallowed database error in a post_save signal
            # must not leave the whole workflow transaction unusable.
            with transaction.atomic():
                coa, _ = ChemicalCoA.objects.select_for_update().get_or_create(batch=batch)
                if not (coa.pdf_file and coa.qr_code):
                    coa.prepare_for_generation()
                    coa.save(generate_assets=True, regenerate_watermark=True)
                    # Generate QR code and PDF synchronously. Its post_save
                    # callback runs at commit, after this task needs the assets.
                    _generate_coa_assets(coa)
                    coa.refresh_from_db()
                if not coa.pdf_file or not coa.qr_code:
                    raise ValidationError("The CoA assets could not be generated completely.")
                batch.coa_generated = True
                batch.save(update_fields=["coa_generated", "updated_at"])
                self.set_task_data(
                    coa_id=coa.pk,
                    coa_generated=True,
                    coa_approved=coa.is_approved,
                    nonconforming_certificate=False,
                )
        except DatabaseError as exc:
            logger.exception("Database error while generating CoA for batch %s", batch.pk)
            raise ValidationError(
                "The certificate could not be generated because a database write failed. "
                "The error has been logged; correct it and retry certificate generation."
            ) from exc
        return coa


class ApproveChemicalCoATaskView(ChemicalWorkflowTaskView):
    form_class = CoAApprovalForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.approve_chemical_coa")
        process = self.get_process()
        batch = self.get_batch()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.APPROVED:
            raise ValidationError("CoA approval is only available after chemical analysis approval.")
        coa = ChemicalCoA.objects.select_for_update().filter(batch=batch).first()
        if coa is None:
            raise ValidationError("The Certificate of Analysis has not been generated.")
        if not coa.pdf_file or not coa.qr_code:
            raise ValidationError("The Certificate of Analysis is incomplete.")
        if not coa.is_approved:
            validate_chemist_cert_approver(self.request.user, process)
            coa.approve(approved_by=self.request.user)
            _generate_coa_assets(coa, force=True)
            coa.refresh_from_db()
        if not coa.is_approved:
            raise ValidationError("The Certificate of Analysis was not approved.")
        self.set_task_data(coa_id=coa.pk, coa_approved=True, coa_approved_by_id=coa.approved_by_id)
        return coa


class RejectAnalysisTaskView(ChemicalWorkflowTaskView):
    form_class = RejectAnalysisForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.reject_chemical_batch")
        process = self.get_process()
        if process.status not in {
            ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
            ChemicalAnalysisProcess.WorkflowStatus.RETEST,
            ChemicalAnalysisProcess.WorkflowStatus.QA,
        }:
            raise ValidationError("The analysis cannot be rejected at this workflow stage.")
        reason = (form.cleaned_data.get("reason") or form.cleaned_data.get("remarks") or "").strip()
        if not reason:
            raise ValidationError("A rejection reason is required.")
        prior_status = process.status
        process.mark_rejected(performed_by=self.request.user, reason=reason)
        self.set_task_data(decision="REJECT", rejection_reason=reason, rejected_by_id=self.request.user.pk, rejected_at=timezone.now().isoformat())
        from .services.workflow_enhancements import record_workflow_event

        record_workflow_event(
            process,
            event_type="batch_rejected",
            action="chemical batch rejected",
            actor=self.request.user,
            from_status=prior_status,
            to_status=ChemicalAnalysisProcess.WorkflowStatus.REJECTED,
            details={"reason": reason},
        )
        return process


class ConfirmWorkflowActionTaskView(ChemicalWorkflowTaskView):
    form_class = ConfirmActionForm

    def disposition_return_allowed(self):
        coa = ChemicalCoA.objects.filter(batch=self.get_batch()).first()
        return bool(coa and coa.has_failed_results)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(
            user=self.request.user,
            batch=self.get_batch(),
            process=self.get_process(),
            allow_return=self.disposition_return_allowed(),
        )
        return kwargs

    def get_context_data(self, *, form, **extra):
        context = super().get_context_data(form=form, **extra)
        context["disposition_return_allowed"] = self.disposition_return_allowed()
        return context

    def save_form(self, form):
        process = self.get_process()
        batch = self.get_batch()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.APPROVED:
            raise ValidationError("Batch disposition requires an approved analysis.")
        coa = ChemicalCoA.objects.filter(batch=batch).first()
        if coa is None or not coa.is_approved:
            raise ValidationError("An approved Certificate of Analysis is required before disposition.")
        action = str(form.cleaned_data.get("action", "")).upper()
        if action not in {"UTILIZE", "RETURN"}:
            raise ValidationError("Invalid batch disposition.")
        if action == "RETURN" and not coa.has_failed_results:
            raise ValidationError("Supplier return is disabled because this batch meets its chemical specifications.")
        self.require_permission({"UTILIZE": "ca.utilize_chemical_batch", "RETURN": "ca.return_chemical_batch"}[action])
        self.set_task_data(
            action=action,
            disposition_notes=(form.cleaned_data.get("remarks") or "").strip(),
            disposition_selected_by_id=self.request.user.pk,
            disposition_selected_at=timezone.now().isoformat(),
        )
        return action


class UtilizeChemicalBatchTaskView(ChemicalWorkflowTaskView):
    form_class = UtilizationForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(batch=self.get_batch(), process=self.get_process(), user=self.request.user)
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.utilize_chemical_batch")
        process = self.get_process()
        batch = self.get_batch()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.APPROVED or batch.status != ChemicalBatch.Status.APPROVED:
            raise ValidationError("Only an approved chemical batch can be utilized.")
        coa = ChemicalCoA.objects.filter(batch=batch).first()
        if coa is None or not coa.is_approved:
            raise ValidationError("An approved Certificate of Analysis is required.")
        quantity = form.cleaned_data.get("quantity_used")
        batch.quantity_utilized = quantity if quantity is not None else batch.quantity_received
        batch.utilization_remarks = (form.cleaned_data.get("remarks") or "").strip()
        batch.utilized_by = self.request.user
        batch.utilized_at = timezone.now()
        from .services.workflow_enhancements import record_inventory_movement

        quantity = batch.quantity_utilized
        record_inventory_movement(
            batch,
            movement_type="UTILIZATION",
            quantity=quantity,
            actor=self.request.user,
            idempotency_key=f"batch:{batch.pk}:utilization",
            notes=batch.utilization_remarks,
        )
        batch.transition_to(ChemicalBatch.Status.UTILIZED, performed_by=self.request.user)
        batch.save(update_fields=[
            "quantity_utilized", "utilization_remarks", "utilized_by",
            "utilized_at", "updated_at",
        ])
        process.mark_disposition_completed(ChemicalAnalysisProcess.WorkflowStatus.UTILIZED, performed_by=self.request.user)
        process.mark_completed(performed_by=self.request.user)
        self.set_task_data(disposition="UTILIZED", completed_by_id=self.request.user.pk, completed_at=timezone.now().isoformat())
        return batch


class ReturnChemicalBatchTaskView(ChemicalWorkflowTaskView):
    form_class = ReturnToSupplierForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(batch=self.get_batch(), process=self.get_process(), user=self.request.user)
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.return_chemical_batch")
        process = self.get_process()
        batch = self.get_batch()
        if batch.status not in {ChemicalBatch.Status.APPROVED, ChemicalBatch.Status.REJECTED}:
            raise ValidationError("The chemical batch cannot currently be returned.")
        coa = ChemicalCoA.objects.filter(batch=batch).first()
        if (
            process.status == ChemicalAnalysisProcess.WorkflowStatus.APPROVED
            and (coa is None or not coa.has_failed_results)
        ):
            raise ValidationError("Supplier return is disabled because this batch meets its chemical specifications.")
        quantity = form.cleaned_data.get("quantity_returned")
        batch.quantity_returned = quantity if quantity is not None else batch.quantity_received
        batch.return_reason = (form.cleaned_data.get("reason") or "").strip()
        batch.returned_by = self.request.user
        batch.returned_at = timezone.now()
        from .services.workflow_enhancements import record_inventory_movement

        quantity = batch.quantity_returned
        record_inventory_movement(
            batch,
            movement_type="RETURN",
            quantity=quantity,
            actor=self.request.user,
            idempotency_key=f"batch:{batch.pk}:return",
            notes=batch.return_reason,
        )
        if batch.supplier_collection_due_at:
            batch.record_supplier_collection(recorded_by=self.request.user, collected_at=batch.returned_at)
        batch.transition_to(ChemicalBatch.Status.RETURNED, performed_by=self.request.user)
        batch.save(update_fields=[
            "quantity_returned", "return_reason", "returned_by",
            "returned_at", "supplier_collected_at",
            "supplier_collection_recorded_by", "updated_at",
        ])
        process.mark_disposition_completed(ChemicalAnalysisProcess.WorkflowStatus.RETURNED, performed_by=self.request.user)
        process.mark_completed(performed_by=self.request.user)
        self.set_task_data(
            disposition="RETURNED",
            supplier_collection=bool(batch.supplier_collection_due_at),
            supplier_collected_at=(batch.supplier_collected_at.isoformat() if batch.supplier_collected_at else None),
            supplier_collection_overdue=bool(
                batch.supplier_collection_due_at
                and batch.supplier_collected_at
                and batch.supplier_collected_at > batch.supplier_collection_due_at
            ),
            completed_by_id=self.request.user.pk,
            completed_at=timezone.now().isoformat(),
        )
        return batch


class CommitteeInspectionFlowTask(flow.View):
    """Expose the inspection task only to its currently authorized secretary."""

    @staticmethod
    def _user_may_open(user, task):
        from ca.services.inspection_committee import (
            batch_for_inspection_task,
            can_access_committee_inspection_form,
        )

        batch = batch_for_inspection_task(task)
        if batch is None:
            return False
        return can_access_committee_inspection_form(user, batch)

    def can_assign(self, user, task):
        return bool(self._user_may_open(user, task) and super().can_assign(user, task))

    def can_execute(self, user, task):
        # Viewflow's default check restricts execution to task.owner. This step
        # belongs to the currently appointed secretary, so authorization is
        # determined by the plant committee appointment, quorum, and attendance
        # checks in _user_may_open instead of the task's previous owner.
        return bool(self._user_may_open(user, task))


class ChemicalAnalysisFlow(flow.Flow):
    process_class = ChemicalAnalysisProcess
    # Viewflow's default SELECT FOR UPDATE lock retries NOWAIT failures inside
    # the same atomic block. PostgreSQL marks that transaction as failed, so
    # releasing the savepoint raises a 500 Service Notice when two browser
    # requests open the same workflow together. A blocking process-row lock
    # safely serializes those requests instead.
    lock_impl = lock.SelectForUpdateLock(nowait=False, attempts=1)

    start = (
        flow.Start(StartChemicalBatchView.as_view())
        .Annotation(title="Register Chemical Batch")
        .Permission("ca.receive_chemical_batch")
        .Next(this.receive)
    )

    receive = (
        flow.View(ReceiveChemicalBatchTaskView.as_view())
        .Annotation(title="Confirm Chemical Receipt")
        .Permission("ca.receive_chemical_batch")
        .Next(this.inspection_committee)
    )

    inspection_committee = (
        CommitteeInspectionFlowTask(ChemicalBatchInspectionTaskView.as_view())
        .Annotation(title="Inspection Committee Consignment Inspection")
        .Next(this.inspection_decision)
    )

    inspection_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.inspection_passed(activation))
        .Annotation(title="Route consignment inspection outcome")
        .Then(this.committee_report_gate)
        .Else(this.supply_chain_review)
    )

    committee_report_gate = (
        flow.View(ChemicalInspectionReportGateTaskView.as_view())
        .Annotation(title="Committee Inspection Report Approval")
        .Next(this.committee_report_approval_decision)
    )

    committee_report_approval_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.committee_report_approved(activation))
        .Then(this.request_check)
        .Else(this.committee_report_rejection_decision)
    )

    committee_report_rejection_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.committee_report_rejected(activation))
        .Then(this.supply_chain_review)
        .Else(this.committee_report_gate)
    )

    supply_chain_review = (
        flow.View(SupplyChainInspectionReviewTaskView.as_view())
        .Annotation(title="Supply Chain Review of Failed Inspection")
        .Permission("ca.reject_chemical_batch")
        .Next(this.supply_chain_decision)
    )

    supply_chain_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.supply_chain_authorized_reinspection(activation))
        .Annotation(title="Route Supply Chain inspection decision")
        .Then(this.inspection_committee)
        .Else(this.supplier_collection)
    )

    request_check = (
        flow.If(lambda activation: ChemicalAnalysisFlow.has_analysis_request(activation))
        .Then(this.request_assignment_check)
        .Else(this.create_request)
    )

    create_request = (
        flow.View(CreateChemicalAnalysisRequestTaskView.as_view())
        .Annotation(title="Create Chemical Analysis Request")
        .Permission("ca.create_analysis_request")
        .Next(this.request_assignment_check)
    )

    request_assignment_check = (
        flow.If(lambda activation: ChemicalAnalysisFlow.has_assigned_analysts(activation))
        .Then(this.checklist)
        .Else(this.assign_analysts)
    )

    assign_analysts = (
        flow.View(AnalystAssignmentTaskView.as_view())
        .Annotation(title="Assign Chemical Analysis Analysts")
        .Permission("ca.create_analysis_request")
        .Next(this.checklist)
    )

    checklist = (
        flow.View(ChecklistTaskView.as_view())
        .Annotation(title="Receiving Checklist")
        .Permission("ca.complete_receiving_checklist")
        .Next(this.checklist_decision)
    )

    checklist_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.checklist_starts_analysis(activation))
        .Then(this.record_result)
        .Else(this.start_analysis)
    )

    complete_checklist = (
        flow.View(CompleteChecklistTaskView.as_view())
        .Annotation(title="Complete Receiving Checklist")
        .Permission("ca.complete_receiving_checklist")
        .Next(this.assignment_check)
    )

    assignment_check = (
        flow.If(lambda activation: ChemicalAnalysisFlow.has_assigned_analysts(activation))
        .Then(this.start_analysis)
        .Else(this.assign_analysts)
    )

    start_analysis = (
        flow.View(StartAnalysisTaskView.as_view())
        .Annotation(title="Start Chemical Analysis")
        .Permission("ca.start_chemical_analysis")
        .Next(this.record_result)
    )

    record_result = (
        flow.View(RecordTestResultTaskView.as_view())
        .Annotation(title="Record Chemical Test Result")
        .Permission("ca.record_chemical_result")
        .Next(this.check_result_input, task_data=lambda activation: ChemicalAnalysisFlow.result_task_data(activation))
    )

    check_result_input = (
        flow.If(lambda activation: ChemicalAnalysisFlow.result_requires_input(activation))
        .Then(this.record_input)
        .Else(this.check_analysis_progress)
    )

    record_input = (
        flow.View(RecordDynamicAnalysisInputTaskView.as_view())
        .Annotation(title="Record Analytical Method Inputs")
        .Permission("ca.record_chemical_result")
        .Next(this.check_analysis_progress)
    )

    check_analysis_progress = (
        flow.If(lambda activation: ChemicalAnalysisFlow.analysis_complete(activation))
        .Then(this.complete_analysis)
        .Else(this.record_result)
    )

    complete_analysis = (
        flow.Function(
            this._auto_complete_analysis
        )
        .Annotation(title="Complete Chemical Analysis")
        .Next(this.qa_review)
    )

    qa_review = (
        flow.View(QAReviewTaskView.as_view())
        .Annotation(title="Chemist Review & Certificate of Analysis")
        .Permission("ca.review_chemical_analysis")
        .Next(this.qa_decision, task_data=lambda activation: ChemicalAnalysisFlow.qa_task_data(activation))
    )

    qa_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.qa_is_rejected(activation))
        .Annotation(title="Chemist routing: CoA release or supplier return")
        .Then(this.return_rejected)
        .Else(this.batch_disposition)
    )

    # Legacy non-routed compatibility nodes preserved for existing Viewflow Task rows
    qa_capa_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.qa_is_rejected(activation))
        .Annotation(title="Archived compatibility routing")
        .Then(this.return_rejected)
        .Else(this.batch_disposition)
    )

    qa_reject_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.qa_is_rejected(activation))
        .Annotation(title="Archived compatibility routing")
        .Then(this.return_rejected)
        .Else(this.batch_disposition)
    )

    retest = (
        flow.View(RetestTaskView.as_view())
        .Annotation(title="Request Chemical Retest")
        .Permission("ca.perform_chemical_retest")
        .Next(this.retest_result)
    )

    retest_result = (
        flow.View(RecordTestResultTaskView.as_view())
        .Annotation(title="Record Retest Result")
        .Permission("ca.record_chemical_result")
        .Next(this.check_retest_input, task_data=lambda activation: ChemicalAnalysisFlow.result_task_data(activation))
    )

    check_retest_input = (
        flow.If(lambda activation: ChemicalAnalysisFlow.result_requires_input(activation))
        .Then(this.retest_input)
        .Else(this.complete_retest)
    )

    retest_input = (
        flow.View(RecordDynamicAnalysisInputTaskView.as_view())
        .Annotation(title="Record Retest Method Inputs")
        .Permission("ca.record_chemical_result")
        .Next(this.complete_retest)
    )

    complete_retest = (
        flow.View(CompleteRetestTaskView.as_view())
        .Annotation(title="Complete Chemical Retest")
        .Permission("ca.perform_chemical_retest")
        .Next(this.qa_review)
    )

    capa = (
        flow.View(CAPATaskView.as_view())
        .Annotation(title="Corrective and Preventive Action")
        .Permission("ca.review_chemical_analysis")
        .Next(this.qa_review)
    )

    approval = (
        flow.View(ApprovalTaskView.as_view())
        .Annotation(title="Archived Workflow Compatibility")
        .Permission("ca.approve_chemical_batch")
        .Next(this.generate_coa)
    )

    generate_coa = (
        flow.View(GenerateChemicalCoATaskView.as_view())
        .Annotation(title="Generate Chemical CoA")
        .Permission("ca.approve_chemical_coa")
        .Next(this.coa_generation_decision, task_data=lambda activation: {"nonconforming_certificate": ChemicalAnalysisFlow.task_value(activation, "nonconforming_certificate", False)})
    )

    coa_generation_decision = (
        flow.If(lambda activation: bool(ChemicalAnalysisFlow.task_value(activation, "nonconforming_certificate")))
        .Then(this.return_rejected)
        .Else(this.approve_coa)
    )

    approve_coa = (
        flow.View(ApproveChemicalCoATaskView.as_view())
        .Annotation(title="Approve Chemical CoA")
        .Permission("ca.approve_chemical_coa")
        .Next(this.batch_disposition)
    )

    batch_disposition = (
        flow.View(ConfirmWorkflowActionTaskView.as_view())
        .Annotation(title="Select Chemical Batch Disposition")
        .Next(this.disposition_decision, task_data=lambda activation: {"action": ChemicalAnalysisFlow.task_value(activation, "action")})
    )

    disposition_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.disposition_is_utilize(activation))
        .Then(this.utilize)
        .Else(this.return_to_supplier)
    )

    utilize = (
        flow.View(UtilizeChemicalBatchTaskView.as_view())
        .Annotation(title="Utilize Chemical Batch")
        .Permission("ca.utilize_chemical_batch")
        .Next(this.completed)
    )

    return_to_supplier = (
        flow.View(ReturnChemicalBatchTaskView.as_view())
        .Annotation(title="Return Chemical Batch")
        .Permission("ca.return_chemical_batch")
        .Next(this.completed)
    )

    reject = (
        flow.View(RejectAnalysisTaskView.as_view())
        .Annotation(title="Reject Chemical Batch")
        .Permission("ca.reject_chemical_batch")
        .Next(this.return_rejected)
    )

    return_rejected = (
        flow.View(ReturnChemicalBatchTaskView.as_view())
        .Annotation(title="Return Rejected Chemical Batch")
        .Permission("ca.return_chemical_batch")
        .Next(this.completed)
    )

    supplier_collection = (
        flow.View(ReturnChemicalBatchTaskView.as_view())
        .Annotation(title="Record Supplier Collection within 24 Hours")
        .Permission("ca.return_chemical_batch")
        .Next(this.completed)
    )

    completed = flow.End().Annotation(title="Chemical Analysis Completed")

    @staticmethod
    def task_value(activation, key, default=None):
        data = activation.task.data
        return data.get(key, default) if isinstance(data, dict) else default

    @staticmethod
    def has_assigned_analysts(activation):
        process = activation.process
        process.refresh_from_db()
        return process.has_assigned_analysts

    @staticmethod
    def has_analysis_request(activation):
        process = activation.process
        process.refresh_from_db()
        return bool(process.analysis_request_id)

    @staticmethod
    def inspection_passed(activation):
        latest = (
            activation.process.batch.inspections
            .order_by("-attempt")
            .first()
        )
        return bool(latest and latest.status == ChemicalBatchInspection.Status.PASS)

    @staticmethod
    def committee_report_approved(activation):
        latest = activation.process.batch.inspections.order_by("-attempt").first()
        return bool(
            latest
            and latest.report_approval_status in {
                ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
                ChemicalBatchInspection.ReportApprovalStatus.NOT_REQUIRED,
            }
        )

    @staticmethod
    def committee_report_rejected(activation):
        latest = activation.process.batch.inspections.order_by("-attempt").first()
        return bool(
            latest
            and latest.report_approval_status == ChemicalBatchInspection.ReportApprovalStatus.REJECTED
        )

    @staticmethod
    def supply_chain_authorized_reinspection(activation):
        return (
            ChemicalAnalysisFlow.task_value(activation, "decision", "")
            == ChemicalBatchInspection.SupplyChainDecision.REINSPECT
        )

    @staticmethod
    def checklist_starts_analysis(activation):
        return ChemicalAnalysisProcess.objects.filter(
            pk=activation.process.pk,
            status=ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
        ).exists()

    @staticmethod
    def result_task_data(activation):
        data = activation.task.data
        if not isinstance(data, dict):
            return {}
        return {
            "result_id": data.get("result_id"),
            "parameter_id": data.get("parameter_id"),
            "result_status": data.get("result_status"),
            "input_recorded": data.get("input_recorded", False),
            "retest_parameter_id": data.get("retest_parameter_id"),
        }

    @staticmethod
    def qa_task_data(activation):
        data = activation.task.data
        if not isinstance(data, dict):
            return {}
        return {
            "decision": data.get("decision"),
            "remarks": data.get("remarks"),
            "reviewed_by_id": data.get("reviewed_by_id"),
            "reviewed_at": data.get("reviewed_at"),
            "coa_id": data.get("coa_id"),
            "coa_generated": data.get("coa_generated", False),
            "coa_approved": data.get("coa_approved", False),
            "nonconforming_certificate": data.get("nonconforming_certificate", False),
        }

    @staticmethod
    def result_requires_input(activation):
        if ChemicalAnalysisFlow.task_value(activation, "input_recorded"):
            return False
        result_id = ChemicalAnalysisFlow.task_value(activation, "result_id")
        if result_id in (None, ""):
            return False
        try:
            result_id = int(result_id)
        except (TypeError, ValueError):
            return False
        result = (
            BatchTestResult.objects
            .select_related("parameter", "parameter__method")
            .filter(pk=result_id, batch=activation.process.batch)
            .first()
        )
        if result is None or result.parameter is None or result.parameter.method is None:
            return False
        fields = result.parameter.method.get_input_fields()
        if isinstance(fields, str):
            fields = [value.strip() for value in fields.split(",") if value.strip()]
        return bool(fields)

    @staticmethod
    def analysis_complete(activation):
        process = activation.process
        process.refresh_from_db()
        return bool(process.is_analysis_complete and not process.has_pending_tests)

    @staticmethod
    def _auto_complete_analysis(activation):
        process = activation.process
        process.refresh_from_db()
        batch = process.batch
        analyst = process.assigned_analyst
        if analyst is None and process.analysis_request_id:
            analyst = process.analysis_request.assigned_analysts.first()
        if analyst is None and batch is not None:
            last_res = batch.test_results.filter(analyst__isnull=False).order_by("-tested_at").first()
            if last_res is not None:
                analyst = last_res.analyst
        if analyst is None and getattr(activation, "user", None):
            analyst = activation.user

        if process.status == ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS:
            process.mark_analysis_completed(performed_by=analyst)

        process.refresh_from_db()

        if batch is not None:
            from .services.workflow_enhancements import record_workflow_event
            record_workflow_event(
                process,
                event_type="analysis_completed",
                action="complete_analysis",
                actor=analyst,
                from_status=ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
                to_status=process.status,
                details={"automated": True},
            )

    @staticmethod
    def qa_is_retest(activation):
        return str(ChemicalAnalysisFlow.task_value(activation, "decision", "")).upper() in {"RETEST", "REWORK", "REASSIGN"}

    @staticmethod
    def qa_is_capa(activation):
        return str(ChemicalAnalysisFlow.task_value(activation, "decision", "")).upper() == "CAPA"

    @staticmethod
    def qa_is_rejected(activation):
        return str(ChemicalAnalysisFlow.task_value(activation, "decision", "")).upper() == "REJECT"

    @staticmethod
    def disposition_is_utilize(activation):
        return str(ChemicalAnalysisFlow.task_value(activation, "action", "")).upper() == "UTILIZE"
