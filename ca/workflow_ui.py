"""Shared stage mapping for the chemical batch workflow workbench."""

from __future__ import annotations


WORKFLOW_STAGES = (
    {"key": "receipt", "title": "Batch receipt", "short_title": "Receipt"},
    {"key": "inspection", "title": "Inspection Committee", "short_title": "Inspection"},
    {"key": "assignment", "title": "Analyst assignment", "short_title": "Analysts"},
    {"key": "checklist", "title": "Receiving checklist", "short_title": "Checklist"},
    {"key": "analysis", "title": "Laboratory analysis", "short_title": "Analysis"},
    {"key": "quality", "title": "Chemist review & Certificate of Analysis", "short_title": "Review & CoA"},
    {"key": "disposition", "title": "Batch disposition", "short_title": "Disposition"},
    {"key": "complete", "title": "Workflow complete", "short_title": "Complete"},
)

TASK_STAGE_MAP = {
    "receive": "receipt",
    "inspection_committee": "inspection",
    "committee_report_gate": "inspection",
    "committee_report_approval_decision": "inspection",
    "committee_report_rejection_decision": "inspection",
    "supply_chain_review": "inspection",
    "create_request": "assignment",
    "assign_analysts": "assignment",
    "checklist": "checklist",
    "complete_checklist": "checklist",
    "start_analysis": "analysis",
    "record_result": "analysis",
    "record_input": "analysis",
    "complete_analysis": "analysis",
    "qa_review": "quality",
    "qa_decision": "quality",
    "retest": "quality",
    "retest_result": "quality",
    "retest_input": "quality",
    "complete_retest": "quality",
    "capa": "quality",
    # Display compatibility for batches at historical compatibility tasks.
    "approval": "quality",
    "reject": "quality",
    "generate_coa": "quality",
    "approve_coa": "quality",
    "batch_disposition": "disposition",
    "utilize": "disposition",
    "return_to_supplier": "disposition",
    "return_rejected": "disposition",
    "supplier_collection": "disposition",
}

STAGE_PROCEED_LABELS = {
    "receipt": "Now proceed to batch receipt",
    "inspection": "Now proceed to committee inspection",
    "assignment": "Now proceed to analyst assignment",
    "checklist": "Now proceed to receiving checklist",
    "analysis": "Now proceed to laboratory analysis",
    "quality": "Now proceed to Chemist Review & CoA",
    "disposition": "Now proceed to batch disposition",
}

TASK_PROCEED_LABELS = {
    "committee_report_gate": "Review committee report",
    "committee_report_approval_decision": "Review committee report",
    "committee_report_rejection_decision": "Review committee report decision",
    "supply_chain_review": "Now proceed to Supply Chain review",
}


def stage_for_task_name(task_name: str | None) -> str | None:
    return TASK_STAGE_MAP.get(task_name or "")


def _analysis_label_for_spec(spec) -> str:
    """Format a concise parameter analysis phrase for dynamic action buttons."""
    from .assay_procedures import (
        is_alumina_parameter,
        is_basicity_parameter,
        is_calcium_hypochlorite_available_chlorine_parameter,
        is_lime_available_parameter,
        is_lime_silica_parameter,
        is_lime_volatile_parameter,
        is_ph_parameter,
    )

    if spec is None:
        return "laboratory analysis"
    # Basicity is the intended assay when a legacy method/parameter label also
    # trips the pH detector. Match the execution-order decision below.
    if is_basicity_parameter(spec):
        return "Basicity analysis"
    if is_ph_parameter(spec):
        return "pH analysis"
    raw_name = str(getattr(spec, "parameter_name", "") or "").strip()
    if is_alumina_parameter(spec):
        return "Aluminium Oxide (Al₂O₃) analysis"
    if is_calcium_hypochlorite_available_chlorine_parameter(spec):
        return "available chlorine analysis"
    if not raw_name:
        return "laboratory analysis"
    lowered = raw_name.casefold()
    if lowered.endswith("determination"):
        trimmed = raw_name[: -len("determination")].strip()
        return f"{trimmed} analysis" if trimmed else "laboratory analysis"
    if "analysis" in lowered:
        return raw_name
    return f"{raw_name} analysis"


_determination_label_for_spec = _analysis_label_for_spec


def analysis_parameter_order_key(spec):
    """Canonical order shared by action labels and the result-entry view."""
    from .assay_procedures import (
        is_alumina_parameter,
        is_basicity_parameter,
        is_calcium_hypochlorite_available_chlorine_parameter,
        is_lime_available_parameter,
        is_lime_silica_parameter,
        is_lime_volatile_parameter,
        is_ph_parameter,
    )

    if is_alumina_parameter(spec):
        priority = 0
    elif is_basicity_parameter(spec):
        priority = 1
    elif is_ph_parameter(spec):
        priority = 2
    elif is_calcium_hypochlorite_available_chlorine_parameter(spec):
        priority = 3
    elif is_lime_available_parameter(spec):
        priority = 4
    elif is_lime_volatile_parameter(spec):
        priority = 5
    elif is_lime_silica_parameter(spec):
        priority = 6
    else:
        priority = 10
    return priority, getattr(spec, "pk", 0) or 0


def _resolve_next_analysis_spec(process, task=None):
    """Return (completed_count, next_pending_spec, retest_spec) for a process."""
    if process is None or not getattr(process, "batch_id", None):
        return 0, None, None

    from django.db.models import Q
    from .models import BatchTestResult

    required = list(process.required_specifications().order_by("pk"))
    if task is not None:
        task_data = getattr(task, "data", None)
        retest_param_id = task_data.get("parameter_id") if isinstance(task_data, dict) else None
        if retest_param_id is not None:
            match = next((s for s in required if s.pk == retest_param_id), None)
            if match is not None:
                return 0, None, match

    completed_ids = set(
        BatchTestResult.objects
        .filter(batch_id=process.batch_id)
        .exclude(Q(status__isnull=True) | Q(status=""))
        .values_list("parameter_id", flat=True)
    )
    pending = [spec for spec in required if spec.pk not in completed_ids]
    pending.sort(key=analysis_parameter_order_key)
    return len(completed_ids), (pending[0] if pending else None), None


def _analysis_standardization_required(spec) -> bool:
    """Use the result-entry rule to decide whether standardization is a handoff."""
    if spec is None:
        return False
    # Lazy import avoids a module cycle: chemical_flow imports the ordering
    # helpers in this module while the workflow classes are being defined.
    from .chemical_flow import RecordTestResultTaskView

    return RecordTestResultTaskView._parameter_requires_standardization(spec)


def _analysis_standardization_recorded(process, spec) -> bool:
    if process is None or spec is None:
        return False
    from .models import ChemicalWorkflowEvent

    return ChemicalWorkflowEvent.objects.filter(
        process=process,
        event_type__in=("alumina_input_recorded", "assay_input_recorded"),
        details__parameter_id=spec.pk,
        details__field_name="standardization",
    ).exists()


def proceed_label_for_task(
    task_name: str | None,
    stage_key: str | None = None,
    *,
    process=None,
    chemical=None,
    task=None,
) -> str:
    """Return a precise, context-aware action label derived from the process step & parameter."""
    if task_name in TASK_PROCEED_LABELS:
        base_label = TASK_PROCEED_LABELS[task_name]
    else:
        base_label = None

    chem_obj = chemical
    if chem_obj is None and process is not None and getattr(process, "batch_id", None):
        chem_obj = getattr(process.batch, "chemical", None)
    chemical_name = str(getattr(chem_obj, "name", "") or "").strip()

    stage = stage_key or stage_for_task_name(task_name)

    if base_label:
        if task_name == "supply_chain_review" and chemical_name:
            return f"Now proceed to {chemical_name} Supply Chain review"
        return base_label

    if stage == "analysis" or task_name in {"start_analysis", "record_result", "record_input"}:
        if process is not None and task_name in {"record_result", "record_input"}:
            _, next_spec, _ = _resolve_next_analysis_spec(process, task=task)
            if next_spec is not None:
                if (
                    _analysis_standardization_required(next_spec)
                    and not _analysis_standardization_recorded(process, next_spec)
                ):
                    parameter_label = _analysis_label_for_spec(next_spec)
                    parameter_name = parameter_label.removesuffix(" analysis")
                    return f"Now proceed to {parameter_name} reagent standardization"
                return f"Now proceed to {_analysis_label_for_spec(next_spec)}"
        if chemical_name:
            return f"Now proceed to {chemical_name} laboratory analysis"
        return STAGE_PROCEED_LABELS["analysis"]

    if task_name in {"retest", "retest_result", "retest_input"}:
        if process is not None:
            _, next_spec, retest_spec = _resolve_next_analysis_spec(process, task=task)
            target_spec = retest_spec or next_spec
            if target_spec is not None:
                return f"Now proceed to {_analysis_label_for_spec(target_spec)}"
        if chemical_name:
            return f"Now proceed to {chemical_name} laboratory retest"
        return "Now proceed to laboratory retest"

    if chemical_name:
        stage_suffix = {
            "receipt": f"{chemical_name} batch receipt",
            "inspection": f"{chemical_name} committee inspection",
            "assignment": f"{chemical_name} analyst assignment",
            "checklist": f"{chemical_name} receiving checklist",
            "quality": f"{chemical_name} Chemist Review & CoA",
            "disposition": f"{chemical_name} batch disposition",
        }.get(stage)
        if stage_suffix:
            return f"Now proceed to {stage_suffix}"

    return STAGE_PROCEED_LABELS.get(stage, "Proceed to current workflow step")


def next_stage_key(process) -> str:
    """Return the stage represented by the next unfinished Viewflow task."""
    if process is None:
        return "receipt"

    status = getattr(process, "status", "")
    if status == "CREATED":
        return "receipt"
    if status == "REJECTED":
        return "disposition"
    if status in {"UTILIZED", "RETURNED", "COMPLETED"}:
        return "complete"

    if process.batch_id:
        latest_inspection = process.batch.inspections.order_by("-attempt").first()
        if latest_inspection is None or latest_inspection.status != "PASS":
            return "inspection"

    active_tasks = list(
        process.task_set.filter(status__in=("NEW", "ASSIGNED", "STARTED"))
    )
    active_tasks.sort(key=lambda task: (task.created, task.pk))
    for task in active_tasks:
        node = task.flow_task
        stage = stage_for_task_name(getattr(node, "name", None))
        if stage:
            return stage

    request = getattr(process, "analysis_request", None)
    if status in {"CREATED"}:
        return "receipt"
    if status in {"RECEIVED", "REQUESTED"}:
        if request is None or not request.has_assigned_analysts:
            return "assignment"
        return "checklist"
    if status == "ASSIGNED":
        return "analysis" if process.analysis_ready else "checklist"
    if status == "CHECKLIST":
        return "analysis"
    if status == "ANALYSIS":
        return "quality" if process.is_analysis_complete else "analysis"
    if status in {"RETEST", "QA"}:
        return "quality"
    if status == "APPROVED":
        coa = getattr(process.batch, "coa", None) if process.batch_id else None
        if coa and getattr(coa, "is_approved", False):
            return "disposition"
        return "quality"
    return "receipt"
