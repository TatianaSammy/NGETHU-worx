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
from .assay_procedures import PH_PROCEDURE_STEPS, is_ph_parameter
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
    ChecklistForWaterTreatmentChemicalAnalysis,
)
from .workflow_ui import next_stage_key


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

    def get_activation(self):
        activation = getattr(self.request, "activation", None)
        if activation is None:
            raise PermissionDenied("This view must be executed by Viewflow.")
        return activation

    def get_process(self):
        process = self.get_activation().process
        if process is None:
            raise PermissionDenied("No workflow process is attached to this task.")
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
            "checklist": "Confirm the batch records are complete and accurate.",
            "complete_checklist": "Review the saved checklist and confirm it is complete before laboratory work begins.",
            "start_analysis": "Only an assigned analyst can start. The system will present each required specification in turn.",
            "record_result": "Enter the measured analytical values. The system calculates the result, checks the specification and records the appropriate pass/fail remark.",
            "record_input": "Enter the method-specific measurements and instrument inputs requested for this result.",
            "complete_analysis": "Finalize analysis after every required parameter has a result and all method inputs are recorded.",
            "qa_review": "Review all results against the approved specifications. A failed parameter may be repeated by another qualified analyst or rejected.",
            "retest": "The chemist assigned this failed parameter to a different originating-plant analyst. Confirm the parameter and document the repeat-analysis reason before it is recorded.",
            "retest_result": "Record the requested retest result and any method inputs, then submit it for another chemist review.",
            "complete_retest": "Confirm the retest is complete. The process will return for a fresh chemist decision.",
            "capa": "Record corrective and preventive actions and evidence before resubmitting the process for chemist review.",
            "approval": "Archived workflow compatibility task for batches started before approval moved into chemist review.",
            "generate_coa": "Generate the Certificate of Analysis from the final approved results.",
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
            context["form_groups"] = [
                {
                    "title": "Record verification",
                    "description": "Confirm the submitted batch documents and inspection records.",
                    "icon": "fa-clipboard-check",
                    "fields": [form["records_verified"]],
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
        context.update(extra)
        return context

    def get(self, request, *args, **kwargs):
        try:
            form = self.get_form()
        except ValidationError as exc:
            messages.warning(
                request,
                " ".join(str(m) for m in getattr(exc, "messages", [exc])),
            )
            return redirect(self.get_success_url())
        return render(request, self.template_name, self.get_context_data(form=form))

    def post(self, request, *args, **kwargs):
        form = self.get_form()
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
                    self.get_activation().execute()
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
        return redirect(self.get_success_url())

    def get_success_url(self):
        """Return to the batch workbench focused on the next active stage."""
        process = self.get_process()
        process.refresh_from_db()
        stage = next_stage_key(process)
        return f"{reverse('ca:batch-detail', kwargs={'pk': process.batch_id})}?stage={stage}"

    def assert_process_scope(self, process):
        user = self.request.user
        if user.is_superuser:
            return
        plant_id = getattr(user, "assigned_treatment_plant_id", None)
        if plant_id is None:
            raise PermissionDenied("Your account is not assigned to a treatment plant.")
        if process.batch is None or process.batch.treatment_plant_id != plant_id:
            raise PermissionDenied("This workflow belongs to another treatment plant.")

    def require_permission(self, permission):
        if self.request.user.is_superuser:
            return
        if not self.request.user.has_perm(permission):
            raise PermissionDenied("You do not have permission to perform this action.")

    def require_active_user(self):
        if not self.request.user.is_active:
            raise PermissionDenied("Your account is inactive.")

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
            raise PermissionDenied("This view must be executed by Viewflow.")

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
                raise PermissionDenied("The chemical batch belongs to another treatment plant.")

            process.batch = batch
            process.initiated_by = self.request.user
            process.status = ChemicalAnalysisProcess.WorkflowStatus.CREATED
            process.artifact = batch
            activation.execute()

        return redirect(self.get_success_url())

    def get_success_url(self):
        if getattr(self, "object", None) is not None:
            return f"{reverse('ca:batch-detail', kwargs={'pk': self.object.pk})}?stage=receipt"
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
            raise PermissionDenied("Only the appointed Inspection Committee secretary may submit the checklist.")
        attendance = committee_attendance_status(batch)
        if not attendance["quorum_possible"]:
            raise PermissionDenied("Appoint at least one active committee member in addition to the secretary before opening this inspection.")
        if not attendance["network_configured"]:
            raise PermissionDenied("Configure the treatment plant committee attendance policy before opening this inspection.")
        if not attendance["quorum_met"]:
            raise PermissionDenied(
                f"The inspection form is locked until at least two-thirds of active committee members, "
                f"excluding the secretary, acknowledge their receipt alerts "
                f"({attendance['quorum_present_count']} of {attendance['quorum_member_count']} present; "
                f"{attendance['required_count']} required)."
            )
        if not can_access_committee_inspection_form(self.request.user, batch, attendance=attendance):
            raise PermissionDenied("The appointed secretary must acknowledge the inspection receipt alert before opening the checklist.")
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
            raise ValidationError("No eligible analyst is available at this plant for automatic assignment.")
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
            raise PermissionDenied("Only an analyst assigned to this batch may complete its receiving checklist.")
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
            raise ValidationError("Choose whether to start analysis now or save the completed checklist for later.")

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
            next_action=action,
        )

        if action == "start_analysis":
            # Keep checklist completion durable even when a later analysis
            # prerequisite (for example, the batch storage location) prevents
            # analysis from starting in this same submission. Roll back only
            # the attempted analysis transition, then let Viewflow route the
            # analyst to its explicit Start Analysis task.
            try:
                with transaction.atomic():
                    process.move_to_analysis(performed_by=self.request.user)
                    process.mark_analysis_started(performed_by=self.request.user)
                    process.refresh_from_db()
            except ValidationError as exc:
                process.refresh_from_db()
                messages.warning(
                    self.request,
                    f"The receiving checklist was completed and saved. Analysis could not start yet: {exc}",
                )
                self.set_task_data(
                    next_action="start_analysis_pending",
                    analysis_start_blocked_reason=str(exc),
                )

        return checklist

    def get_success_url(self):
        process = self.get_process()
        process.refresh_from_db()
        stage = next_stage_key(process)
        return f"{reverse('ca:batch-detail', kwargs={'pk': process.batch_id})}?stage={stage}"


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
            raise ValidationError("No eligible analyst could be assigned automatically. Assign an analyst before starting the analysis.")
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied("You are not assigned to perform this chemical analysis.")
        process.move_to_analysis(performed_by=self.request.user)
        process.mark_analysis_started(performed_by=self.request.user)
        process.refresh_from_db()
        return process


class RecordTestResultTaskView(ChemicalWorkflowTaskView):
    form_class = BatchTestResultForm

    def _required_parameters(self):
        return list(
            self.get_process()
            .required_specifications()
            .select_related("method")
            .order_by("pk")
        )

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

    def _result_page_url(self, *, tab, parameter_id=None, standardization_id=None):
        params = {"tab": tab}
        if parameter_id:
            params["parameter_id"] = parameter_id
        if standardization_id:
            params["standardization"] = standardization_id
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

    def _ph_procedure_state(self, parameter):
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
        complete = len(checked_steps) == len(PH_PROCEDURE_STEPS)
        next_step = None if complete else len(checked_steps) + 1
        last_event = checked_events.get(len(checked_steps)) if checked_steps else None
        next_available_at = (
            last_event.occurred_at + datetime.timedelta(seconds=60)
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
            "can_check": bool(next_step and remaining == 0 and (next_step != 11 or reading is not None)),
            "reading": str(reading) if reading is not None else "",
            "reading_recorded": reading is not None,
            "reading_prompt_due": 10 in checked_steps and not complete and reading is None,
            "can_edit_reading": 10 in checked_steps and not complete,
            "complete": complete,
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

        action = self.request.POST.get("ph_procedure_action")
        state = self._ph_procedure_state(parameter)
        details = {
            "task_id": self.get_activation().task.pk,
            "parameter_id": parameter.pk,
            "procedure": "pac_ph_dilution_v1",
        }
        if action == "save_reading":
            if not state["can_edit_reading"]:
                return self._ph_procedure_json(parameter, success=False, message="Complete procedure step 10 before recording the stabilized reading.", status=409)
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
                details={**details, "step_number": 10, "reading": str(value), "unit": parameter.unit or "pH"},
            )
            return self._ph_procedure_json(parameter, message="Stabilized pH reading recorded.")

        if action != "check_step":
            return JsonResponse({"success": False, "message": "Unknown pH procedure action."}, status=400)
        try:
            step_number = int(self.request.POST.get("step_number", ""))
        except (TypeError, ValueError):
            return JsonResponse({"success": False, "message": "Select a valid procedure step."}, status=400)
        if step_number < 1 or step_number > len(PH_PROCEDURE_STEPS):
            return JsonResponse({"success": False, "message": "Select a valid procedure step."}, status=400)
        if step_number in state["checked_steps"]:
            return self._ph_procedure_json(parameter, message="This procedure step is already recorded.")
        if step_number != state["next_step"]:
            return self._ph_procedure_json(parameter, success=False, message="Check each procedure step in order.", status=409)
        if state["remaining_seconds"] > 0:
            return self._ph_procedure_json(parameter, success=False, message="Wait at least one minute after the previous check.", status=429)

        step_details = {**details, "step_number": step_number, "instruction": PH_PROCEDURE_STEPS[step_number - 1]}
        if step_number == 11:
            reading = state["reading"]
            if not reading:
                return self._ph_procedure_json(parameter, success=False, message="Record the stabilized pH reading in the prompt before the final rinse check.", status=400)
            try:
                submitted_reading = form.fields[input_name].clean(self.request.POST.get(input_name))
            except ValidationError as exc:
                return self._ph_procedure_json(parameter, success=False, message=" ".join(str(item) for item in exc.messages), status=400)
            if submitted_reading != Decimal(str(reading)):
                return self._ph_procedure_json(parameter, success=False, message="The pH value must match the reading saved at step 10.", status=400)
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
        state = self._ph_procedure_state(parameter)
        if not state["complete"]:
            raise ValidationError("Complete all 11 pH procedure checks in order, waiting at least one minute between checks.")
        input_name = getattr(form, "ph_input_name", None)
        if not input_name or not state["reading"]:
            raise ValidationError("Record the stabilized pH meter reading at procedure step 10.")
        try:
            recorded = Decimal(str(state["reading"]))
            submitted = form.cleaned_data[input_name]
        except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
            raise ValidationError("The stabilized pH reading could not be verified.") from exc
        if submitted != recorded:
            raise ValidationError("The submitted pH value must match the reading recorded at procedure step 10.")

    @staticmethod
    def _reagent_named(fragment):
        return LaboratoryReagent.objects.filter(rname__icontains=fragment).order_by("rname", "pk").first()

    def _standardization_initial(self):
        """Preselect the configured method pair without inventing concentrations."""
        initial = {}
        batch = self.get_batch()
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
        if "edta" in description and ("zinc chloride" in description or "zncl2" in description):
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
        if parameter.min_limit is None and parameter.max_limit is None:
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

    def get_retest_parameter_id(self):
        value = self.get_task_data().get("retest_parameter_id")
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError("The retest parameter reference is invalid.") from exc

    def get_next_parameter(self):
        process = self.get_process()
        retest_parameter_id = self.get_retest_parameter_id()
        required = process.required_specifications().order_by("pk")
        if retest_parameter_id is not None:
            parameter = required.filter(pk=retest_parameter_id).first()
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
            parameter = required.filter(pk=selected_id).first()
            if parameter is None:
                raise ValidationError("The selected analysis parameter is not required for this batch.")
            if parameter.pk in completed_ids:
                raise ValidationError("This analysis parameter is already complete.")
            return parameter
        return required.exclude(pk__in=completed_ids).first()

    def get_form_kwargs(self):
        process = self.get_process()
        process.refresh_assigned_analysts()
        if not process.has_assigned_analysts:
            raise ValidationError("No active analyst is assigned to this analysis.")
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied("You are not assigned to perform this chemical analysis.")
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
            if selected_standardization.isdigit() and compatible_records.filter(pk=int(selected_standardization)).exists():
                form.initial["standardization"] = int(selected_standardization)
            if form.standardization_mandatory and not compatible_records.exists():
                standardization_field.help_text = (
                    "No compatible Standardization record exists yet. Save one in the Reagent standardization tab first."
                )
            elif compatible_records.query.where.children:
                is_pac = "polyaluminium chloride" in (
                    self.get_batch().chemical.name or ""
                ).casefold()
                if is_pac:
                    standardization_field.help_text = (
                        "Mandatory: choose the Zinc Sulphate / EDTA standardization supplying C1 and C2."
                    )
                else:
                    standardization_field.help_text = (
                        "Mandatory: choose the Zinc Chloride / EDTA standardization supplying N1."
                    )
        return form

    def post(self, request, *args, **kwargs):
        if request.POST.get("ph_procedure_action"):
            return self._handle_ph_procedure_action()
        if request.POST.get("workflow_action") != "save_standardization":
            return super().post(request, *args, **kwargs)

        self.require_permission("ca.record_chemical_result")
        self.require_status(
            ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
            ChemicalAnalysisProcess.WorkflowStatus.RETEST,
        )
        # Reuse the workflow's analyst assignment check for reagent work too.
        self.get_form_kwargs()
        standardization_form = WorkflowStandardizationForm(request.POST)
        if standardization_form.is_valid():
            try:
                with transaction.atomic():
                    record = standardization_form.save(user=request.user)
            except ValidationError as exc:
                standardization_form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    f"Standardization saved: {record.titrant.rname} is {record.actual_normality:.4f} N, "
                    f"using {record.standard.rname} as the {record.standard_normality:.4f} N reference. "
                    "Compatible records are available in the analysis parameter tab.",
                )
                parameter_id = request.GET.get("parameter_id")
                return redirect(self._result_page_url(
                    tab="standardization",
                    parameter_id=parameter_id if parameter_id and parameter_id.isdigit() else None,
                    standardization_id=record.pk,
                ))

        result_form = self.get_form()
        return render(
            request,
            self.template_name,
            self.get_context_data(
                form=result_form,
                standardization_form=standardization_form,
            ),
            status=400,
        )

    def save_form(self, form):
        self.require_permission("ca.record_chemical_result")
        process = self.get_process()
        process.refresh_assigned_analysts()
        if not process.is_authorized_analyst(self.request.user):
            raise PermissionDenied("You are not assigned to perform this chemical analysis.")
        expected = self.get_next_parameter()
        if isinstance(form, FormulaDrivenChemicalAnalysisForm):
            if expected is None or form.parameter.pk != expected.pk:
                raise ValidationError("The calculated result does not match the required parameter.")
            if form.is_ph_measurement:
                self._validate_ph_procedure_completion(form, expected)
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

        value = parameter.method.evaluate(inputs)
        minimum = parameter.min_limit
        maximum = parameter.max_limit
        passed = (minimum is None or value >= minimum) and (maximum is None or value <= maximum)
        result.value = value
        result.status = BatchTestResult.Status.PASS if passed else BatchTestResult.Status.FAIL
        result.save()

        if is_retest:
            self._record_reassignment_result(process, result)

        if parameter.method.evaluate(result.method_inputs) != result.value:
            raise ValidationError("The saved method inputs do not reproduce the recorded analytical value.")
        transaction.on_commit(
            lambda: messages.success(
                self.request,
                f"{parameter.parameter_name}: {result.value:g} {parameter.unit} — "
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
            calculated_value=str(result.value) if result.value is not None else None,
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
        if parameter is not None and isinstance(form, FormulaDrivenChemicalAnalysisForm):
            method = parameter.method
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
            context.update(
                formula_result=True,
                task_title=f"Enter measurements · {parameter.parameter_name}",
                task_prompt=(
                    "Enter the measured volumes and reagent values below. The system will calculate "
                    "the analytical result, compare it with the approved limits, set pass or fail, "
                    "and apply the configured remark."
                ),
                result_parameter=parameter,
                result_method=method,
                result_unit=parameter.unit,
                result_minimum=parameter.min_limit,
                result_maximum=parameter.max_limit,
                result_has_minimum=parameter.min_limit is not None,
                result_has_maximum=parameter.max_limit is not None,
                formula_setup_error=setup_error,
            )
        else:
            context["formula_result"] = False

        required = self._required_parameters()
        completed = self._completed_results()
        retest_parameter_id = self.get_retest_parameter_id()
        active_tab = (
            "parameter"
            if self.request.GET.get("tab") == "parameter" and parameter is not None
            else "standardization"
        )
        ph_procedure = bool(
            active_tab == "parameter"
            and parameter is not None
            and isinstance(form, FormulaDrivenChemicalAnalysisForm)
            and form.is_ph_measurement
            and form.ph_input_name
        )
        ph_procedure_state = self._ph_procedure_state(parameter) if ph_procedure else None
        selected_parameter_id = parameter.pk if parameter is not None else None
        standardization_url = self._result_page_url(
            tab="standardization",
            parameter_id=selected_parameter_id,
            standardization_id=self.request.GET.get("standardization"),
        )
        batch = self.get_batch()
        is_pac = "polyaluminium chloride" in (batch.chemical.name or "").casefold()
        standardization_detail = (
            "ZnSO₄ titrant · EDTA reference"
            if is_pac else "ZnCl₂ titrant · EDTA reference"
        )
        tabs = [{
            "kind": "standardization",
            "title": "Reagent standardization",
            "detail": standardization_detail,
            "url": standardization_url,
            "active": active_tab == "standardization",
            "complete": False,
            "enabled": True,
        }]
        for spec in required:
            result = completed.get(spec.pk)
            enabled = result is None or spec.pk == retest_parameter_id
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
                "active": active_tab == "parameter" and selected_parameter_id == spec.pk,
                "complete": result is not None and spec.pk != retest_parameter_id,
                "enabled": enabled,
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
            ph_procedure=ph_procedure,
            ph_procedure_steps=(
                [
                    {"number": number, "instruction": instruction}
                    for number, instruction in enumerate(PH_PROCEDURE_STEPS, start=1)
                ]
                if ph_procedure else []
            ),
            ph_procedure_state=ph_procedure_state,
            ph_reading_input_name=(form.ph_input_name if ph_procedure else ""),
        )
        if active_tab == "standardization":
            context.update(
                formula_result=False,
                task_title="Reagent standardization",
                task_prompt="Standardize titrant against reference standard.",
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
            raise PermissionDenied("You are not assigned to perform this chemical analysis.")
        result = (
            BatchTestResult.objects
            .select_related("parameter", "parameter__method")
            .filter(pk=self.get_result_id(), batch=process.batch)
            .first()
        )
        if result is None:
            raise ValidationError("The analytical test result could not be found.")
        if result.analyst_id != self.request.user.pk:
            raise PermissionDenied("You did not create this analytical result.")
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
        process.refresh_from_db()
        stage = next_stage_key(process)
        return redirect(f"{reverse('ca:batch-detail', kwargs={'pk': process.batch_id})}?stage={stage}")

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
            raise PermissionDenied("You are not assigned to perform this chemical analysis.")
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
            raise PermissionDenied("You are not assigned to this chemical analysis.")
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
            raise PermissionDenied("The analyst who recorded this failed result cannot perform its independent repeat.")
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

    def _redirect_analysis_performer(self, request):
        process = self.get_process()
        if not process.is_analysis_performer(request.user):
            return None
        messages.info(request, "Chemist review for this batch must be completed by an independent reviewer.")
        return redirect(
            f"{reverse('ca:batch-detail', kwargs={'pk': process.batch_id})}?stage=quality"
        )

    def get(self, request, *args, **kwargs):
        response = self._redirect_analysis_performer(request)
        return response or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        response = self._redirect_analysis_performer(request)
        return response or super().post(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, process=self.get_process(), batch=self.get_batch())
        return kwargs

    def save_form(self, form):
        self.require_permission("ca.review_chemical_analysis")
        process = self.get_process()
        if process.status != ChemicalAnalysisProcess.WorkflowStatus.QA:
            raise ValidationError("The analysis must be awaiting chemist review before review can be recorded.")
        if process.has_pending_tests or not process.is_analysis_complete:
            raise ValidationError("All required analytical results must be finalized before chemist review.")
        if process.is_analysis_performer(self.request.user):
            raise PermissionDenied("The analyst who performed this analysis cannot independently review it.")
        decision = str(form.cleaned_data.get("decision", "")).upper()
        remarks = (form.cleaned_data.get("remarks") or "").strip()
        if decision not in {"PASS", "REWORK", "CAPA", "REJECT", "REASSIGN"}:
            raise ValidationError("Invalid chemist review decision.")
        if decision == "PASS" and process.failed_tests.exists():
            raise ValidationError("A failed analysis cannot pass QA.")
        if decision == "REASSIGN" and not process.failed_tests.exists():
            raise ValidationError("A failed result is required for analyst reassignment.")
        if process.failed_tests.exists():
            assignable_cause = (form.cleaned_data.get("assignable_cause") or "").strip()
            corrective_action = (form.cleaned_data.get("corrective_action") or "").strip()
            for failed_result in process.failed_tests.exclude(parameter__isnull=True).select_related("parameter"):
                ChemicalOOSInvestigation.record_decision(
                    process=process,
                    result=failed_result,
                    actor=self.request.user,
                    cause=assignable_cause,
                    decision=decision,
                    remarks=remarks,
                    corrective_action=corrective_action,
                )
        elif decision in {"PASS", "REJECT"}:
            for investigation in process.oos_investigations.filter(
                status=ChemicalOOSInvestigation.Status.OPEN
            ).select_related("parameter"):
                final_result = BatchTestResult.objects.filter(
                    batch=process.batch,
                    parameter=investigation.parameter,
                ).first()
                if (
                    final_result is None
                    or final_result.status != BatchTestResult.Status.PASS
                    or any(
                        flag in {"INSTRUMENT_UNCALIBRATED", "INSTRUMENT_UNAVAILABLE"}
                        for flag in (final_result.quality_flags or [])
                    )
                ):
                    continue
                final_snapshot = ChemicalOOSInvestigation.result_snapshot(final_result)
                investigation.close(
                    actor=self.request.user,
                    disposition=(
                        f"Chemist finalized the investigation with a {decision.lower()} decision after reviewing "
                        f"the passing final result. Review remarks: {remarks or 'none'}"
                    ),
                    comparison={
                        "final_result": final_snapshot,
                        "chemist_decision": decision,
                        "remarks": remarks,
                        "corrective_action": investigation.corrective_action,
                    },
                )
        if decision == "REASSIGN":
            replacement = form.cleaned_data.get("replacement_analyst")
            if replacement is None:
                raise ValidationError("Select a qualified replacement analyst before routing the repeat test.")
            request = process.analysis_request
            request._ca_assignment_actor = self.request.user
            try:
                request.assigned_analysts.set([replacement.pk])
            finally:
                request.__dict__.pop("_ca_assignment_actor", None)
            process.assigned_analyst = replacement
            process.save(update_fields=["assigned_analyst", "updated_at"])
        open_capa = list(
            ChemicalCorrectiveAction.objects.select_for_update()
            .filter(process=process, status=ChemicalCorrectiveAction.Status.OPEN)
        )
        if not self.request.user.is_superuser and any(item.submitted_by_id == self.request.user.pk for item in open_capa):
            raise PermissionDenied("The CAPA submitter cannot independently verify their own corrective action.")
        if open_capa and decision in {"PASS", "REJECT"} and not remarks:
            raise ValidationError("QA remarks are required to verify or reject the submitted corrective actions.")

        process.qa_officer = self.request.user
        process.qa_reviewed_at = timezone.now()
        process.save(update_fields=["qa_officer", "qa_reviewed_at", "updated_at"])

        if decision in {"PASS", "REJECT"}:
            for action in open_capa:
                action.review(
                    actor=self.request.user,
                    accepted=(decision == "PASS"),
                    notes=remarks,
                )
                from .models import ChemicalWorkflowAlert

                ChemicalWorkflowAlert.objects.filter(
                    alert_type="ca_capa_review",
                    dedupe_key=f"capa-review:{action.pk}",
                    acknowledged_at__isnull=True,
                ).update(acknowledged_at=timezone.now(), acknowledged_by=self.request.user)

        self.set_task_data(
            decision=decision,
            remarks=remarks,
            reviewed_by_id=self.request.user.pk,
            reviewed_at=timezone.now().isoformat(),
        )
        from .services.workflow_enhancements import record_workflow_event

        if decision == "PASS":
            # The chemist review is the batch release decision. The flow goes
            # straight to CoA generation after this transition.
            process.mark_approved(approved_by=self.request.user)
        record_workflow_event(
            process,
            event_type="qa_review_recorded",
            action=f"Chemist decision: {decision.lower()}",
            actor=self.request.user,
            from_status=ChemicalAnalysisProcess.WorkflowStatus.QA,
            to_status=process.status,
            details={
                "decision": decision,
                "remarks": remarks,
                "assignable_cause": (form.cleaned_data.get("assignable_cause") or "").strip(),
                "corrective_action": (form.cleaned_data.get("corrective_action") or "").strip(),
                "replacement_analyst_id": (
                    form.cleaned_data.get("replacement_analyst").pk
                    if decision == "REASSIGN" and form.cleaned_data.get("replacement_analyst")
                    else None
                ),
                "reviewed_capa_ids": [item.pk for item in open_capa] if decision in {"PASS", "REJECT"} else [],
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
            raise PermissionDenied("Batch approval must be performed by someone independent of analysis and chemist review.")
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
        standard_generation = bool(
            not has_failed_results
            and process.status == ChemicalAnalysisProcess.WorkflowStatus.APPROVED
            and batch.status == ChemicalBatch.Status.APPROVED
        )
        if not standard_generation or has_failed_results:
            raise ValidationError(
                "A certificate can only be generated for an approved batch with passing analytical results."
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
            performing_ids = process.performing_analyst_ids
            if (
                self.request.user.pk in performing_ids
                or process.qa_officer_id == self.request.user.pk
                or process.approver_id == self.request.user.pk
            ):
                raise PermissionDenied("CoA approval must be independent of analysis, chemist review, and batch approval.")
            coa.approve(approved_by=self.request.user)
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

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, batch=self.get_batch(), process=self.get_process())
        return kwargs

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
        self.require_permission({"UTILIZE": "ca.utilize_chemical_batch", "RETURN": "ca.return_chemical_batch"}[action])
        self.set_task_data(action=action, disposition_selected_by_id=self.request.user.pk, disposition_selected_at=timezone.now().isoformat())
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


class ChemicalAnalysisFlow(flow.Flow):
    process_class = ChemicalAnalysisProcess
    lock_impl = lock.select_for_update_lock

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
        flow.View(ChemicalBatchInspectionTaskView.as_view())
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
        .Annotation(title="Chemist Review")
        .Permission("ca.review_chemical_analysis")
        .Next(this.qa_decision, task_data=lambda activation: ChemicalAnalysisFlow.qa_task_data(activation))
    )

    qa_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.qa_is_retest(activation))
        .Annotation(title="Chemist routing: retest")
        .Then(this.retest)
        .Else(this.qa_capa_decision)
    )

    qa_capa_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.qa_is_capa(activation))
        .Annotation(title="Chemist routing: corrective action")
        .Then(this.capa)
        .Else(this.qa_reject_decision)
    )

    qa_reject_decision = (
        flow.If(lambda activation: ChemicalAnalysisFlow.qa_is_rejected(activation))
        .Annotation(title="Chemist routing: rejection")
        .Then(this.reject)
        .Else(this.generate_coa)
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
        .Next(this.approve_coa)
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
