from __future__ import annotations

import json
import math
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import F, Q
from django.utils import timezone

from t.models import TreatmentPlant
from weeklytasks.models import DailyTaskAssignment

from .models import (
    BatchTestResult,
    Chemical,
    ChemicalAnalysisInput,
    ChemicalAnalysisProcess,
    ChemicalAnalysisRequest,
    ChemicalBatch,
    ChemicalBatchInspection,
    ChemicalInspectionCommitteeMember,
    CHEMICAL_INSPECTION_AUTOMATIC_CHECKLIST,
    CHEMICAL_INSPECTION_CHECKLIST,
    CHEMICAL_INSPECTION_OPTIONAL_CHECKLIST,
    ChemicalOOSInvestigation,
    ChemicalCertApprover,
    ChemicalCoA,
    ChemicalLocation,
    ChemicalSpecification,
    ChemicalSpecificationRemark,
    PackagingStatus,
    CHEMICAL_RECEIVING_CHECKLIST,
    ChecklistForWaterTreatmentChemicalAnalysis,
    Supplier,
    format_test_result_value,
    quantize_test_result_value,
)
from .assay_procedures import (
    alumina_edta_input_definitions,
    is_alumina_edta_method,
)


User = get_user_model()

FORM_CONTROL_CLASS = (
    "block w-full rounded-lg border border-gray-300 bg-white "
    "px-3 py-2 text-sm text-gray-900 shadow-sm "
    "focus:border-primary-500 focus:ring-primary-500"
)

CHECKBOX_CLASS = (
    "h-4 w-4 rounded border-gray-300 text-primary-600 "
    "focus:ring-primary-500"
)

CHEMICAL_ANALYSIS_TASK_NAME = "Water Treatment Chemical Analysis"


class InventoryEquipmentChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, equipment):
        from .inventory_instruments import equipment_calibration_info

        category = getattr(getattr(equipment, "category", None), "name", "Equipment")
        calibration = equipment_calibration_info(equipment)
        serial = equipment.serial_number or "No serial"
        due = calibration["due_date"].isoformat() if calibration["due_date"] else "no due date"
        return f"{equipment.name} · {serial} · {category} · calibration {calibration['status']} ({due})"


def apply_field_classes(form: forms.BaseForm) -> None:
    for name, field in form.fields.items():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs.setdefault("class", "ca-compact-checkbox")
        elif isinstance(widget, forms.CheckboxSelectMultiple):
            widget.attrs.setdefault("class", "analyst-option")
        elif isinstance(widget, (forms.DateInput, forms.DateTimeInput)) or "date" in name.lower():
            if isinstance(widget, forms.DateInput):
                widget.input_type = "date"
            elif isinstance(widget, forms.DateTimeInput):
                widget.input_type = "datetime-local"
            widget.attrs["class"] = (widget.attrs.get("class", "") + " ca-compact-input ca-date-picker").strip()
            widget.attrs.setdefault("autocomplete", "off")
        elif isinstance(widget, forms.Select):
            widget.attrs["class"] = (widget.attrs.get("class", "") + " ca-compact-select").strip()
        elif isinstance(widget, forms.Textarea):
            widget.attrs["class"] = (widget.attrs.get("class", "") + " ca-compact-textarea").strip()
            if "rows" not in widget.attrs:
                widget.attrs["rows"] = 2
        else:
            widget.attrs["class"] = (widget.attrs.get("class", "") + " ca-compact-input").strip()


def _pk(value):
    return getattr(value, "pk", value)


def _plant_id(value):
    return _pk(value)


def _user_plant(user):
    return getattr(user, "assigned_treatment_plant", None)


def _user_plant_id(user):
    return getattr(user, "assigned_treatment_plant_id", None)


def _user_is_superuser(user) -> bool:
    return bool(user and getattr(user, "is_superuser", False))


def _user_active(user) -> bool:
    return bool(user and getattr(user, "is_active", False))


def _has_perm(user, permission: str) -> bool:
    return bool(
        user
        and _user_active(user)
        and (
            _user_is_superuser(user)
            or user.has_perm(permission)
        )
    )


def _require_active_user(
    user,
    message="An authenticated active user is required.",
):
    if user is None:
        raise ValidationError(message)

    if not user.is_active:
        raise ValidationError(
            "The selected user is inactive."
        )


def _require_permission(
    user,
    permission: str,
    message=None,
):
    if not _has_perm(user, permission):
        raise ValidationError(
            message
            or f"You do not have permission to perform this action."
        )


def _effective_plant(user=None, treatment_plant=None):
    if user is not None and not _user_is_superuser(user):
        return _user_plant(user)

    return treatment_plant


def _validate_plant_access(
    user,
    treatment_plant,
    field="treatment_plant",
):
    if (
        user is not None
        and not _user_is_superuser(user)
    ):
        assigned_id = _user_plant_id(user)

        if assigned_id is None:
            raise ValidationError(
                "Your account is not assigned to a treatment plant."
            )

        if (
            treatment_plant is None
            or _plant_id(treatment_plant) != assigned_id
        ):
            raise ValidationError(
                f"You cannot select another treatment plant."
            )


def _scope_plant_queryset(
    queryset,
    user=None,
    treatment_plant=None,
    field="treatment_plant",
):
    if user is not None and not _user_is_superuser(user):
        plant_id = _user_plant_id(user)

        if plant_id is None:
            return queryset.none()

        return queryset.filter(
            **{f"{field}_id": plant_id}
        )

    if treatment_plant is not None:
        return queryset.filter(
            **{
                f"{field}_id": _plant_id(
                    treatment_plant
                )
            }
        )

    return queryset


def scoped_user_queryset(
    treatment_plant=None,
    *,
    section=None,
    user=None,
):
    queryset = User.objects.filter(
        is_active=True
    )

    if user is not None and not _user_is_superuser(user):
        plant_id = _user_plant_id(user)

        if plant_id is None:
            return queryset.none()

        queryset = queryset.filter(
            assigned_treatment_plant_id=plant_id
        )
    elif treatment_plant is not None:
        queryset = queryset.filter(
            assigned_treatment_plant_id=_plant_id(
                treatment_plant
            )
        )

    if section is not None:
        queryset = queryset.filter(
            section_id=_pk(section)
        )

    return queryset.distinct().order_by(
        "first_name",
        "last_name",
        "username",
    )


def chemical_analysis_task_queryset(
    *,
    treatment_plant=None,
    section=None,
    assignment_date=None,
    current_time=None,
):
    assignment_date = (
        assignment_date
        or timezone.localdate()
    )

    current_time = (
        current_time
        or timezone.localtime().time()
    )

    queryset = DailyTaskAssignment.objects.filter(
        task__task_template__name__iexact=CHEMICAL_ANALYSIS_TASK_NAME,
        task__task_template__is_active=True,
        task__week__start_date__lte=assignment_date,
        task__week__end_date__gte=assignment_date,
        date__gte=F("task__week__start_date"),
        date__lte=F("task__week__end_date"),
        user__is_active=True,
        shift__is_deleted=False,
    )

    shift_match = (
        Q(
            shift__start_time__lte=current_time,
            shift__end_time__gt=current_time,
        )
        |
        Q(
            shift__start_time__gt=F("shift__end_time"),
        )
        & (
            Q(shift__start_time__lte=current_time)
            | Q(shift__end_time__gt=current_time)
        )
    )

    queryset = queryset.filter(shift_match)

    if treatment_plant is not None:
        plant_id = _plant_id(treatment_plant)

        queryset = queryset.filter(
            task__treatment_plant_id=plant_id,
            user__assigned_treatment_plant_id=plant_id,
        )

    if section is not None:
        section_id = _pk(section)

        queryset = queryset.filter(
            task__section_id=section_id,
            user__section_id=section_id,
        )

    return queryset.distinct()


def chemical_analysis_analyst_queryset(
    *,
    treatment_plant=None,
    batch=None,
    analysis_request=None,
    assignment_date=None,
    current_time=None,
):
    analysis_request = analysis_request or getattr(batch, "analysis_request", None)
    queryset = User.objects.filter(is_active=True)
    treatment_plant = (
        treatment_plant
        or getattr(batch, "treatment_plant", None)
        or getattr(analysis_request, "treatment_plant", None)
    )
    if treatment_plant is None:
        return queryset.none()

    from ca.analyst_eligibility import laboratory_section_for_plant

    plant_id = _plant_id(treatment_plant)
    laboratory_section = laboratory_section_for_plant(plant_id)
    if laboratory_section is None:
        return queryset.none()
    queryset = queryset.filter(
        assigned_treatment_plant_id=plant_id,
        section_id=laboratory_section.pk,
    )

    # Request-backed and standalone forms use the same Laboratory section and
    # plant scope; the request query also applies the complete permission set.
    if analysis_request is not None:
        queryset = analysis_request.eligible_analysts(queryset)
    else:
        # Keep the standalone form case aligned with assign_analysts(). Each
        # permission query is independent so a grant may come from any group.
        for permission in (
            "ca.start_chemical_analysis",
            "ca.record_chemical_result",
            "ca.complete_receiving_checklist",
            "ca.complete_chemical_analysis",
        ):
            permitted = permission_user_queryset(
                permission,
                treatment_plant=treatment_plant,
            )
            queryset = queryset.filter(pk__in=permitted.values("pk"))

    from ca.analyst_eligibility import currently_rostered_chemical_analysts

    queryset = currently_rostered_chemical_analysts(
        queryset,
        treatment_plant_id=plant_id,
        now=current_time if isinstance(current_time, datetime) else None,
    )

    return queryset.distinct().order_by(
        "first_name",
        "last_name",
        "username",
    )


def permission_user_queryset(
    permission,
    treatment_plant=None,
):
    app_label, codename = permission.split(
        ".",
        1,
    )

    queryset = (
        User.objects.filter(
            is_active=True,
        )
        .filter(
            Q(is_superuser=True)
            | Q(
                groups__permissions__content_type__app_label=app_label,
                groups__permissions__codename=codename,
            )
            | Q(
                user_permissions__content_type__app_label=app_label,
                user_permissions__codename=codename,
            )
        )
    )

    if treatment_plant is not None:
        queryset = queryset.filter(
            Q(is_superuser=True)
            | Q(
                assigned_treatment_plant_id=_plant_id(
                    treatment_plant
                )
            )
        )

    return queryset.distinct().order_by(
        "first_name",
        "last_name",
        "username",
    )


def qa_user_queryset(treatment_plant=None):
    return permission_user_queryset(
        "ca.review_chemical_analysis",
        treatment_plant,
    )


def approver_queryset(treatment_plant=None):
    return permission_user_queryset(
        "ca.approve_chemical_coa",
        treatment_plant,
    )


def _input_definition_name(
    definition: Any,
) -> str:
    if isinstance(definition, str):
        return definition.strip()

    if isinstance(definition, dict):
        return str(
            definition.get("name")
            or definition.get("key")
            or definition.get("field")
            or ""
        ).strip()

    return str(
        getattr(
            definition,
            "name",
            getattr(
                definition,
                "key",
                getattr(
                    definition,
                    "field",
                    "",
                ),
            ),
        )
        or ""
    ).strip()


def _input_definition_value(
    definition: Any,
    key: str,
    default=None,
):
    if isinstance(definition, dict):
        return definition.get(
            key,
            default,
        )

    return getattr(
        definition,
        key,
        default,
    )


def _normalise_input_definitions(
    definitions: Any,
) -> list[dict[str, Any]]:
    if not definitions:
        return []

    if isinstance(definitions, str):
        definitions = [
            item.strip()
            for item in definitions.split(",")
            if item.strip()
        ]

    if isinstance(definitions, dict):
        definitions = [
            {
                "name": key,
                **(
                    value
                    if isinstance(value, dict)
                    else {"label": value}
                ),
            }
            for key, value in definitions.items()
        ]

    if not isinstance(definitions, (list, tuple)):
        return []

    result = []

    for definition in definitions:
        name = _input_definition_name(
            definition
        )

        if not name:
            continue

        choices = _input_definition_value(
            definition,
            "choices",
            (),
        )

        if choices is None:
            choices = ()

        result.append(
            {
                "name": name,
                "label": (
                    _input_definition_value(
                        definition,
                        "label",
                        name.replace(
                            "_",
                            " ",
                        ).title(),
                    )
                    or name.replace(
                        "_",
                        " ",
                    ).title()
                ),
                "required": bool(
                    _input_definition_value(
                        definition,
                        "required",
                        True,
                    )
                ),
                "type": str(
                    _input_definition_value(
                        definition,
                        "type",
                        "number",
                    )
                    or "number"
                ).lower(),
                "min_value": _input_definition_value(
                    definition,
                    "min_value",
                ),
                "max_value": _input_definition_value(
                    definition,
                    "max_value",
                ),
                "unit": str(
                    _input_definition_value(definition, "unit", "") or ""
                ).strip(),
                "help_text": str(
                    _input_definition_value(definition, "help_text", "") or ""
                ).strip(),
                "choices": choices,
                "uses_standardization": bool(
                    _input_definition_value(definition, "uses_standardization", False)
                ),
                "standardization_value": str(
                    _input_definition_value(definition, "standardization_value", "") or ""
                ).strip(),
            }
        )

    return result


def _decimal(value):
    if value in (None, ""):
        return None

    try:
        return Decimal(str(value))
    except (
        InvalidOperation,
        TypeError,
        ValueError,
    ) as exc:
        raise ValidationError(
            "The value must be numeric."
        ) from exc


def _process_sampling(process):
    if process is None or not process.batch_id:
        return None

    return getattr(
        process.batch,
        "systematic_random_sampling",
        None,
    )


def _validate_sampling_ready(
    process,
    user,
):
    _require_active_user(
        user,
        "An active analyst is required.",
    )

    if process is None:
        raise ValidationError(
            "The chemical analysis process is required."
        )

    _require_permission(
        user,
        "ca.perform_systematic_random_sampling",
        "You do not have permission to perform systematic random sampling.",
    )

    process.refresh_assigned_analysts()

    if not process.is_authorized_analyst(user):
        raise ValidationError(
            "You are not assigned to this chemical analysis."
        )

    batch = process.batch

    if batch.package_count is None:
        raise ValidationError(
            "The batch package count has not been recorded."
        )

    if batch.package_count < 1:
        raise ValidationError(
            "The batch package count must be at least one."
        )

    if not process.analysis_request_id:
        raise ValidationError(
            "An analysis request is required before sampling."
        )


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = (
            "name",
            "contract_number",
            "contract_document",
            "contact_info",
        )
        widgets = {
            "name": forms.TextInput(),
            "contract_number": forms.TextInput(),
            "contact_info": forms.Textarea(
                attrs={"rows": 3}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean_name(self):
        value = (
            self.cleaned_data.get("name")
            or ""
        ).strip()

        if not value:
            raise ValidationError(
                "Supplier name is required."
            )

        queryset = Supplier.objects.filter(
            name__iexact=value
        )

        if self.instance.pk:
            queryset = queryset.exclude(
                pk=self.instance.pk
            )

        if queryset.exists():
            raise ValidationError(
                "A supplier with this name already exists."
            )

        return value

    def clean_contract_number(self):
        value = (
            self.cleaned_data.get(
                "contract_number"
            )
            or ""
        ).strip()

        if not value:
            raise ValidationError(
                "Contract number is required."
            )

        queryset = Supplier.objects.filter(
            contract_number__iexact=value
        )

        if self.instance.pk:
            queryset = queryset.exclude(
                pk=self.instance.pk
            )

        if queryset.exists():
            raise ValidationError(
                "This contract number is already registered."
            )

        return value


class ChemicalForm(forms.ModelForm):
    class Meta:
        model = Chemical
        fields = ("name", "code", "description", "grade", "weight_tolerance", "hydrometer_formula")
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "off"}),
            "code": forms.TextInput(attrs={"autocomplete": "off", "style": "text-transform: uppercase;"}),
            "description": forms.Textarea(attrs={"rows": 3}),
            "grade": forms.TextInput(),
            "weight_tolerance": forms.NumberInput(attrs={"min": "0", "step": "0.001"}),
            "hydrometer_formula": forms.Textarea(attrs={"rows": 3, "placeholder": "Example: (reading * 1.05 + 2)"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean_name(self):
        value = (self.cleaned_data.get("name") or "").strip()
        if not value:
            raise ValidationError("Chemical name is required.")
        queryset = Chemical.objects.filter(name__iexact=value)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise ValidationError("A chemical with this name already exists.")
        return value

    def clean_code(self):
        value = (self.cleaned_data.get("code") or "").strip().upper()
        if not value:
            raise ValidationError("Chemical code is required.")
        queryset = Chemical.objects.filter(code__iexact=value)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise ValidationError("A chemical with this code already exists.")
        return value

    def clean_hydrometer_formula(self):
        value = (self.cleaned_data.get("hydrometer_formula") or "").strip()
        if value:
            candidate = Chemical(hydrometer_formula=value)
            candidate.clean()
        return value


class HydrometerCalculationForm(forms.Form):
    reading = forms.FloatField(required=True, min_value=0, widget=forms.NumberInput(attrs={"step": "any", "min": "0"}))
    calculated_value = forms.FloatField(required=False, disabled=True, widget=forms.NumberInput(attrs={"step": "any", "readonly": True}))

    def __init__(self, *args, chemical=None, **kwargs):
        self.chemical = chemical
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()
        if self.chemical is None:
            raise ValidationError("A chemical is required for hydrometer calculation.")
        reading = cleaned.get("reading")
        if reading is not None:
            result = self.chemical.calculate_hydrometer_value(reading)
            cleaned["calculated_value"] = result
            self.fields["calculated_value"].initial = result
        return cleaned

    @property
    def result(self):
        return self.cleaned_data.get("calculated_value") if self.is_bound and self.is_valid() else None

class ChemicalLocationForm(forms.ModelForm):
    class Meta:
        model = ChemicalLocation
        fields = (
            "name",
            "treatment_plant",
        )

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        **kwargs,
    ):
        self.user = user
        self.treatment_plant = (
            _effective_plant(
                user,
                treatment_plant,
            )
        )

        super().__init__(
            *args,
            **kwargs,
        )

        plants = TreatmentPlant.objects.order_by(
            "name"
        )

        if self.treatment_plant is not None:
            plants = plants.filter(
                pk=_plant_id(
                    self.treatment_plant
                )
            )

        self.fields[
            "treatment_plant"
        ].queryset = plants

        if self.treatment_plant is not None:
            self.fields[
                "treatment_plant"
            ].initial = self.treatment_plant

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        plant = cleaned.get(
            "treatment_plant"
        )

        if plant:
            _validate_plant_access(
                self.user,
                plant,
            )

        name = (
            cleaned.get("name")
            or ""
        ).strip()

        if not name:
            self.add_error(
                "name",
                "Location name is required.",
            )

        if plant and name:
            queryset = ChemicalLocation.objects.filter(
                name__iexact=name,
                treatment_plant=plant,
            )

            if self.instance.pk:
                queryset = queryset.exclude(
                    pk=self.instance.pk
                )

            if queryset.exists():
                self.add_error(
                    "name",
                    "This location already exists for the selected treatment plant.",
                )

        return cleaned


class ChemicalSpecificationForm(forms.ModelForm):
    # Keep the instrument requirement explicit in the controlled specification.
    class Meta:
        model = ChemicalSpecification
        fields = (
            "chemical",
            "parameter_name",
            "version",
            "min_limit",
            "max_limit",
            "unit",
            "is_required",
            "requires_instrument",
            "method",
        )
        widgets = {
            "version": forms.NumberInput(
                attrs={"min": 1}
            ),
            "min_limit": forms.NumberInput(
                attrs={"step": "any"}
            ),
            "max_limit": forms.NumberInput(
                attrs={"step": "any"}
            ),
        }

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        **kwargs,
    ):
        self.user = user
        self.treatment_plant = _effective_plant(
            user,
            treatment_plant,
        )

        super().__init__(
            *args,
            **kwargs,
        )

        self.fields[
            "chemical"
        ].queryset = Chemical.objects.order_by(
            "name"
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        minimum = cleaned.get(
            "min_limit"
        )
        maximum = cleaned.get(
            "max_limit"
        )

        if (
            minimum is not None
            and maximum is not None
            and minimum > maximum
        ):
            self.add_error(
                "max_limit",
                "Maximum limit cannot be lower than minimum limit.",
            )

        parameter = (
            cleaned.get(
                "parameter_name"
            )
            or ""
        ).strip()

        if not parameter:
            self.add_error(
                "parameter_name",
                "Parameter name is required.",
            )

        chemical = cleaned.get(
            "chemical"
        )
        method = cleaned.get(
            "method"
        )
        if chemical is not None and method is not None and parameter:
            from .assay_procedures import (
                _tokens,
                basicity_method_matches_chemical,
                ph_method_matches_chemical,
            )

            searchable_tokens = _tokens(f"{parameter} {method.method}")
            if "ph" in searchable_tokens:
                matches, reason = ph_method_matches_chemical(method, chemical)
                if not matches:
                    self.add_error("method", reason)
            if "basicity" in searchable_tokens or "basicity" in str(parameter).casefold():
                matches, reason = basicity_method_matches_chemical(method, chemical)
                if not matches:
                    self.add_error("method", reason)

        return cleaned


class ChemicalSpecificationRemarkForm(forms.ModelForm):
    class Meta:
        model = ChemicalSpecificationRemark
        fields = (
            "specification",
            "on_pass",
            "on_fail",
        )
        widgets = {
            "on_pass": forms.Textarea(attrs={"rows": 3}),
            "on_fail": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, user=None, treatment_plant=None, **kwargs):
        self.user = user
        self.treatment_plant = _effective_plant(user, treatment_plant)
        super().__init__(*args, **kwargs)
        queryset = ChemicalSpecification.objects.select_related(
            "chemical",
        ).order_by(
            "chemical__name",
            "parameter_name",
            "-version",
        )
        self.fields["specification"].queryset = queryset
        apply_field_classes(self)

    def clean(self):
        return super().clean()


class PackagingStatusForm(forms.ModelForm):
    class Meta:
        model = PackagingStatus
        fields = (
            "name",
            "description",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean_name(self):
        value = (self.cleaned_data.get("name") or "").strip()
        if not value:
            raise ValidationError("Packaging status name is required.")
        queryset = PackagingStatus.objects.filter(name__iexact=value)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise ValidationError("A packaging status with this name already exists.")
        return value


class ChemicalCertApproverModelForm(forms.ModelForm):
    class Meta:
        model = ChemicalCertApprover
        fields = (
            "user",
            "signature",
            "rubber_stamp",
        )

    def __init__(self, *args, user=None, treatment_plant=None, **kwargs):
        self.user = user
        self.treatment_plant = _effective_plant(user, treatment_plant)
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = approver_queryset(self.treatment_plant)
        apply_field_classes(self)

    def clean_user(self):
        value = self.cleaned_data.get("user")
        if value is None:
            raise ValidationError("A certificate approver is required.")
        _require_active_user(value)
        if not _has_perm(value, "ca.approve_chemical_coa"):
            raise ValidationError(
                "The selected user does not have the required CoA approval permission."
            )
        if self.treatment_plant is not None and not _user_is_superuser(value):
            if _user_plant_id(value) != _plant_id(self.treatment_plant):
                raise ValidationError(
                    "The selected approver is assigned to another treatment plant."
                )
        return value






class ChemicalAnalysisProcessForm(forms.ModelForm):
    class Meta:
        model = ChemicalAnalysisProcess
        fields = (
            "batch",
            "analysis_request",
            "initiated_by",
            "assigned_analyst",
            "qa_officer",
            "approver",
        )

    def __init__(self, *args, user=None, treatment_plant=None, **kwargs):
        self.user = user
        self.treatment_plant = _effective_plant(user, treatment_plant)
        super().__init__(*args, **kwargs)
        batches = ChemicalBatch.objects.select_related(
            "chemical",
            "treatment_plant",
        ).order_by("-created_at")
        batches = _scope_plant_queryset(
            batches,
            user=user,
            treatment_plant=treatment_plant,
        )
        self.fields["batch"].queryset = batches
        self.fields["analysis_request"].queryset = ChemicalAnalysisRequest.objects.filter(
            batch__in=batches
        ).select_related("batch", "batch__chemical")
        users = scoped_user_queryset(
            treatment_plant=treatment_plant,
            user=user,
        )
        self.fields["initiated_by"].queryset = users
        self.fields["assigned_analyst"].queryset = users
        self.fields["qa_officer"].queryset = qa_user_queryset(self.treatment_plant)
        self.fields["approver"].queryset = permission_user_queryset(
            "ca.approve_chemical_batch",
            self.treatment_plant,
        )
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()
        batch = cleaned.get("batch")
        request = cleaned.get("analysis_request")
        if batch is not None:
            _validate_plant_access(self.user, batch.treatment_plant)
        if request is not None and batch is not None and request.batch_id != batch.pk:
            self.add_error(
                "analysis_request",
                "The analysis request must belong to the selected batch.",
            )
        return cleaned

class ChemicalCoAForm(forms.ModelForm):
    class Meta:
        model = ChemicalCoA
        fields = (
            "batch",
            "title",
            "coa_header",
            "coa_footer",
            "footer_image",
            "packaging_status",
            "remarks",
        )
        widgets = {
            "coa_header": forms.Textarea(
                attrs={
                    "rows": 3,
                    "class": "form-control",
                }
            ),
            "coa_footer": forms.Textarea(
                attrs={
                    "rows": 3,
                    "class": "form-control",
                }
            ),
            "remarks": forms.Textarea(
                attrs={
                    "rows": 4,
                    "class": "form-control",
                }
            ),
        }

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        **kwargs,
    ):
        self.user = user
        self.treatment_plant = _effective_plant(
            user,
            treatment_plant,
        )

        super().__init__(*args, **kwargs)

        batches = (
            ChemicalBatch.objects
            .select_related(
                "chemical",
                "supplier",
                "treatment_plant",
            )
            .order_by("-created_at")
        )

        batches = _scope_plant_queryset(
            batches,
            user=user,
            treatment_plant=treatment_plant,
        )

        self.fields["batch"].queryset = batches
        self.fields["batch"].empty_label = "Select chemical batch"

        self.fields["packaging_status"].queryset = (
            PackagingStatus.objects
            .order_by("name")
        )
        self.fields["packaging_status"].empty_label = "Select packaging status"

        apply_field_classes(self)

    def clean_batch(self):
        batch = self.cleaned_data.get("batch")

        if batch is None:
            return batch

        _validate_plant_access(
            self.user,
            batch.treatment_plant,
        )

        return batch

    def clean(self):
        cleaned = super().clean()

        batch = cleaned.get("batch")

        if batch is not None:
            _validate_plant_access(
                self.user,
                batch.treatment_plant,
            )

        return cleaned

class ChemicalRemarkForm(forms.Form):
    remark = forms.CharField(
        min_length=2,
        widget=forms.Textarea(
            attrs={"rows": 4}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean_remark(self):
        value = (
            self.cleaned_data.get(
                "remark"
            )
            or ""
        ).strip()

        if not value:
            raise ValidationError(
                "A remark is required."
            )

        return value


class PackagingForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm packaging completion",
    )
    remarks = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_field_classes(self)


class PlantScopedLocationSelect(forms.Select):
    """Expose each location's plant so batch intake can filter options live."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        location = getattr(value, "instance", None)
        if location is not None:
            option["attrs"]["data-plant-id"] = str(
                location.treatment_plant_id or ""
            )
        return option


class ChemicalBatchReceiptForm(forms.ModelForm):
    MAX_RECEIPT_DOCUMENT_SIZE = 20 * 1024 * 1024
    RECEIPT_DOCUMENT_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}

    PACKAGE_WEIGHT_UNITS = (
        ("KG", "KG"),
        ("g", "G"),
        ("tonnes", "T"),
        ("L", "L"),
        ("mL", "ML"),
        ("m3", "M³"),
    )
    PACKAGE_TYPES = ChemicalBatch.PackageType.choices

    location = forms.ModelChoiceField(
        queryset=ChemicalLocation.objects.none(),
        required=True,
        label="Chemical Storage Location",
        widget=PlantScopedLocationSelect(),
    )
    delivery_datetime = forms.DateTimeField(
        required=False,
        label="Delivery date and time",
        initial=timezone.localtime,
        disabled=True,
        widget=forms.DateTimeInput(
            attrs={
                "type": "datetime-local",
                "class": "ca-compact-input ca-date-picker",
            }
        ),
    )
    package_weight = forms.DecimalField(
        required=True,
        min_value=Decimal("0.1"),
        max_digits=18,
        decimal_places=1,
        label="Package weight",
        widget=forms.NumberInput(
            attrs={"min": "0.1", "step": "0.1", "placeholder": "e.g. 50.0"}
        ),
    )
    unit = forms.ChoiceField(
        choices=PACKAGE_WEIGHT_UNITS,
        required=True,
        label="Unit of measure",
        initial="KG",
    )
    package_type = forms.ChoiceField(
        choices=PACKAGE_TYPES,
        required=True,
        label="Package type",
        widget=forms.Select(),
    )
    delivery_note_attachment = forms.FileField(
        required=False,
        label="Delivery Note",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}),
    )
    manufacturer_certificate_of_analysis = forms.FileField(
        required=False,
        label="Manufacturer Certificate of Analysis",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}),
    )

    class Meta:
        model = ChemicalBatch
        fields = (
            "delivery_note_number",
            "chemical",
            "supplier",
            "treatment_plant",
            "location",
            "package_count",
            "package_weight",
            "unit",
            "package_type",
            "delivery_note_attachment",
            "manufacturer_certificate_of_analysis",
        )
        widgets = {
            "package_count": forms.NumberInput(
                attrs={
                    "min": "1",
                    "step": "1",
                    "placeholder": "Number of packages",
                }
            ),
            "package_weight": forms.NumberInput(
                attrs={
                    "min": "0.1",
                    "step": "0.1",
                    "placeholder": "e.g. 50.0",
                }
            ),
            "delivery_note_number": forms.TextInput(
                attrs={"placeholder": "e.g. DN-2026-9842"}
            ),
        }

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        is_superuser=None,
        **kwargs,
    ):
        self.user = user
        self.is_superuser = (
            _user_is_superuser(user)
            if is_superuser is None
            else bool(is_superuser)
        )
        assigned = getattr(user, "assigned_treatment_plant", None) if user else None
        self.treatment_plant = treatment_plant or assigned or _effective_plant(
            user,
            treatment_plant,
        )

        super().__init__(
            *args,
            **kwargs,
        )

        self.fields[
            "chemical"
        ].queryset = Chemical.objects.order_by(
            "name"
        )

        self.fields[
            "supplier"
        ].queryset = Supplier.objects.order_by(
            "name"
        )

        plants = TreatmentPlant.objects.order_by(
            "name"
        )

        if self.treatment_plant is not None:
            if user and not self.is_superuser:
                plants = plants.filter(
                    pk=_plant_id(
                        self.treatment_plant
                    )
                )
                self.fields["treatment_plant"].empty_label = None
            self.fields[
                "treatment_plant"
            ].initial = self.treatment_plant
        elif assigned is not None:
            self.fields["treatment_plant"].initial = assigned

        self.fields[
            "treatment_plant"
        ].queryset = plants

        locations = ChemicalLocation.objects.select_related(
            "treatment_plant"
        ).order_by("treatment_plant__name", "name")
        if user and not self.is_superuser:
            assigned_id = _user_plant_id(user)
            if assigned_id:
                locations = locations.filter(treatment_plant_id=assigned_id)
            else:
                locations = locations.none()
        self.fields["location"].queryset = locations

        if not self.is_bound and self.instance and self.instance.pk and self.instance.received_at:
            self.initial.setdefault(
                "delivery_datetime",
                timezone.localtime(self.instance.received_at).strftime("%Y-%m-%dT%H:%M"),
            )

        apply_field_classes(self)

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance._state.adding and "quantity_received" not in self.cleaned_data:
            # Do not post stock until the committee verifies package weights.
            instance.quantity_received = None
        if self.user and not instance.received_by_id:
            instance.received_by = self.user

        if self.user and not self.is_superuser:
            assigned_id = getattr(self.user, "assigned_treatment_plant_id", None)
            if assigned_id:
                instance.treatment_plant_id = assigned_id
        elif not instance.treatment_plant_id and self.treatment_plant:
            instance.treatment_plant_id = _plant_id(self.treatment_plant)

        if instance._state.adding:
            instance.received_at = timezone.now()
            instance.received_date = timezone.localdate(instance.received_at)

        if commit:
            instance.save()
            # ``save_m2m`` is only installed by ModelForm.save(commit=False).
            # On the normal commit=True path, use Django's m2m persistence
            # hook directly (the current batch form has no m2m fields, but
            # retaining this keeps the override correct if one is added).
            self._save_m2m()
        return instance

    def clean_delivery_note_number(self):
        value = (
            self.cleaned_data.get(
                "delivery_note_number"
            )
            or ""
        ).strip()

        if not value:
            raise ValidationError(
                "Delivery note number is required."
            )

        queryset = ChemicalBatch.objects.filter(
            delivery_note_number__iexact=value
        )

        if self.instance.pk:
            queryset = queryset.exclude(
                pk=self.instance.pk
            )

        if queryset.exists():
            raise ValidationError(
                "This delivery note number is already registered."
            )

        return value

    def _clean_receipt_document(self, field_name):
        upload = self.cleaned_data.get(field_name)
        if not upload:
            return upload
        extension = Path(upload.name).suffix.lower()
        if extension not in self.RECEIPT_DOCUMENT_EXTENSIONS:
            raise ValidationError("Upload a PDF, PNG or JPEG document.")
        if upload.size > self.MAX_RECEIPT_DOCUMENT_SIZE:
            raise ValidationError("Each receipt document must be 20 MB or smaller.")
        return upload

    def clean_delivery_note_attachment(self):
        return self._clean_receipt_document("delivery_note_attachment")

    def clean_manufacturer_certificate_of_analysis(self):
        return self._clean_receipt_document("manufacturer_certificate_of_analysis")

    def clean_package_count(self):
        value = self.cleaned_data.get(
            "package_count"
        )

        if value is None or value < 1:
            raise ValidationError(
                "Package count must be at least one."
            )

        return value

    def clean(self):
        cleaned = super().clean()

        if self.instance._state.adding:
            for field_name, label in (
                ("delivery_note_attachment", "Delivery Note"),
                ("manufacturer_certificate_of_analysis", "Manufacturer Certificate of Analysis"),
            ):
                if not cleaned.get(field_name):
                    self.add_error(field_name, f"Attach the {label} before confirming receipt.")

        plant = cleaned.get(
            "treatment_plant"
        )
        location = cleaned.get("location")

        if plant:
            _validate_plant_access(
                self.user,
                plant,
            )

        if location and plant and location.treatment_plant_id != plant.pk:
            self.add_error(
                "location",
                "The storage location must belong to the selected treatment plant.",
            )

        chemical = cleaned.get(
            "chemical"
        )

        if (
            chemical
            and not ChemicalSpecification.current_for(ChemicalSpecification.objects.filter(
                chemical=chemical,
                is_required=True,
            )).exists()
        ):
            self._form_warnings = [
                "No required analytical specifications are configured "
                "for this chemical."
            ]

        return cleaned


class ChemicalBatchForm(ChemicalBatchReceiptForm):
    """Full record form retained for the standalone edit and legacy workflow routes."""

    delivery_date = forms.DateField(
        required=True,
        label="Date Received",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date", "class": "ca-compact-input ca-date-picker"}),
    )
    quantity_received = forms.DecimalField(
        required=True,
        min_value=Decimal("0.0001"),
        max_digits=18,
        decimal_places=6,
        label="Quantity received",
        widget=forms.NumberInput(attrs={"min": "0.0001", "step": "any", "placeholder": "e.g. 5000"}),
    )
    unit = forms.ChoiceField(
        choices=ChemicalBatchReceiptForm.PACKAGE_WEIGHT_UNITS,
        initial="KG",
    )
    remarks = forms.CharField(
        required=False,
        label="Intake remarks",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta(ChemicalBatchReceiptForm.Meta):
        fields = (
            "delivery_note_number",
            "chemical",
            "supplier",
            "treatment_plant",
            "location",
            "delivery_date",
            "quantity_received",
            "unit",
            "package_count",
            "package_weight",
            "package_type",
            "delivery_note_attachment",
            "manufacturer_certificate_of_analysis",
            "remarks",
        )
        widgets = {
            **ChemicalBatchReceiptForm.Meta.widgets,
            "unit": forms.Select(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["delivery_datetime"].required = False
        if self.instance.pk and self.instance.unit == "kg":
            self.fields["unit"].choices = [
                ("kg" if value == "KG" else value, label)
                for value, label in self.fields["unit"].choices
            ]
        self.fields["unit"].initial = self.initial.get("unit") or (
            self.instance.unit if self.instance.pk else "KG"
        )
        if self.instance and self.instance.pk:
            self.initial.setdefault("delivery_date", self.instance.received_date)
            for field_name in (
                "delivery_note_number",
                "chemical",
                "supplier",
                "treatment_plant",
                "location",
                "delivery_date",
                "quantity_received",
                "unit",
                "package_count",
                "package_weight",
                "package_type",
                "delivery_note_attachment",
                "manufacturer_certificate_of_analysis",
                "remarks",
            ):
                self.fields[field_name].disabled = True
            self.fields["delivery_datetime"].disabled = True

class ReceiveChemicalBatchForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm receipt of chemical batch",
    )
    remarks = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )

    def __init__(
        self,
        *args,
        batch=None,
        process=None,
        user=None,
        **kwargs,
    ):
        self.batch = batch
        self.user = user
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated user is required to receive the batch.",
        )

        _require_permission(
            self.user,
            "ca.receive_chemical_batch",
            "You do not have permission to receive chemical batches.",
        )

        if self.batch is None:
            raise ValidationError(
                "A chemical batch is required."
            )

        _validate_plant_access(
            self.user,
            self.batch.treatment_plant,
        )

        if (
            self.batch.status
            != ChemicalBatch.Status.RECEIVED
        ):
            raise ValidationError(
                "This batch is not in a receivable state."
            )

        return cleaned


class ChemicalAnalysisRequestForm(forms.ModelForm):
    class Meta:
        model = ChemicalAnalysisRequest
        fields = (
            "delivery_date",
        )
        widgets = {
            "delivery_date": forms.DateInput(
                attrs={"type": "date"}
            )
        }

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        batch=None,
        received_by=None,
        **kwargs,
    ):
        self.user = user
        self.received_by = received_by
        self.treatment_plant = _effective_plant(
            user,
            treatment_plant,
        )
        self.selected_batch = batch

        super().__init__(
            *args,
            **kwargs,
        )

        locked_batch = batch or (self.instance.batch if self.instance.pk else None)
        if locked_batch is not None:
            self.selected_batch = locked_batch
            self.instance.batch = locked_batch
            self.fields["delivery_date"].initial = locked_batch.received_date
            self.fields["delivery_date"].disabled = True
        elif not self.instance.pk:
            self.fields[
                "delivery_date"
            ].initial = timezone.localdate()

        apply_field_classes(self)

    def clean_delivery_date(self):
        value = self.cleaned_data.get(
            "delivery_date"
        )

        if (
            value
            and value > timezone.localdate()
        ):
            raise ValidationError(
                "Delivery date cannot be in the future."
            )

        return value

    def clean(self):
        cleaned = super().clean()

        batch = cleaned.get("batch") or self.selected_batch

        if batch is None:
            self.add_error(None, "A confirmed chemical batch is required to create an analysis request.")
            return cleaned

        _validate_plant_access(
            self.user,
            batch.treatment_plant,
        )

        if (
            batch.status
            != ChemicalBatch.Status.RECEIVED
        ):
            self.add_error(
                None,
                "Only received chemical batches can be submitted for analysis.",
            )

        if (
            batch.package_count is None
            or batch.package_count < 1
        ):
            self.add_error(
                None,
                "The batch must have a valid package count before analysis is requested.",
            )

        existing = ChemicalAnalysisRequest.objects.filter(
            batch=batch
        )

        if self.instance.pk:
            existing = existing.exclude(
                pk=self.instance.pk
            )

        if existing.exists():
            self.add_error(
                None,
                "An analysis request already exists for this batch.",
            )

        return cleaned

    def save(self, commit=True):
        instance = super().save(
            commit=False
        )

        if self.user is not None:
            if not instance.requested_by_id:
                instance.requested_by = self.user

        if self.received_by is not None:
            instance.received_by = self.received_by

        if commit:
            instance.save()

        return instance


class ChecklistForm(forms.ModelForm):
    class Meta:
        model = ChecklistForWaterTreatmentChemicalAnalysis
        fields = ()

    def __init__(
        self,
        *args,
        request=None,
        user=None,
        process=None,
        batch=None,
        **kwargs,
    ):
        self.analysis_request = request
        self.user = user
        self.process = process
        self.batch = batch or getattr(request, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        if request is not None:
            self.instance.chemical_analysis_request = request
        if self.batch is not None:
            self.instance.chemical = self.batch.chemical

        existing_checks = (
            dict(self.instance.receiving_checks)
            if isinstance(getattr(self.instance, "receiving_checks", None), dict)
            else {}
        )
        for index, (key, label) in enumerate(CHEMICAL_RECEIVING_CHECKLIST, start=1):
            self.fields[key] = forms.ChoiceField(
                required=True,
                label=label,
                choices=(("PASS", "Pass"), ("FAIL", "Fail")),
                initial=existing_checks.get(key) or None,
                error_messages={"required": "Select Pass or Fail."},
                widget=forms.RadioSelect(
                    attrs={
                        "class": "ca-checklist-choice-input",
                        "data-check-number": str(index),
                        "data-check-key": key,
                    }
                ),
            )
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()
        checks = {}
        failed_labels = []
        for index, (key, label) in enumerate(CHEMICAL_RECEIVING_CHECKLIST, start=1):
            value = cleaned.get(key)
            if value not in {"PASS", "FAIL"}:
                if key not in self.errors:
                    self.add_error(key, "Select Pass or Fail.")
                continue
            checks[key] = value
            if value == "FAIL":
                failed_labels.append(f"{index}. {label}")
                self.add_error(
                    key,
                    "Marked Fail — resolve this nonconformance before confirming the receiving checklist.",
                )
        if failed_labels:
            raise ValidationError(
                f"Receiving checklist failed on: {'; '.join(failed_labels)}. "
                "Resolve or quarantine the consignment before proceeding to analysis."
            )
        cleaned["receiving_checks"] = checks
        return cleaned

    def save(self, commit=True):
        instance = super().save(
            commit=False
        )
        checks = {
            key: self.cleaned_data[key]
            for key, _label in CHEMICAL_RECEIVING_CHECKLIST
            if self.cleaned_data.get(key) in {"PASS", "FAIL"}
        }
        instance.receiving_checks = checks
        instance.records_verified = bool(
            len(checks) == len(CHEMICAL_RECEIVING_CHECKLIST)
            and all(value == "PASS" for value in checks.values())
        )

        if self.analysis_request is not None:
            instance.chemical_analysis_request = (
                self.analysis_request
            )

        if self.user is not None:
            if not instance.sampled_by_id:
                instance.sampled_by = self.user

            if not instance.requested_by_id:
                instance.requested_by = (
                    self.analysis_request.requested_by
                    if (
                        self.analysis_request
                        and self.analysis_request.requested_by_id
                    )
                    else self.user
                )

        if commit:
            instance.save()

        return instance


class CompleteChecklistForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm that the receiving checklist is complete",
    )

    def __init__(
        self,
        *args,
        process=None,
        batch=None,
        user=None,
        **kwargs,
    ):
        self.process = process
        self.batch = batch
        self.user = user
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated user is required to complete the checklist.",
        )

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        _validate_plant_access(
            self.user,
            self.process.batch.treatment_plant,
        )

        if self.process.status not in {
            ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST,
            ChemicalAnalysisProcess.WorkflowStatus.RECEIVED,
            ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
        }:
            raise ValidationError(
                "The receiving checklist cannot be completed in the current workflow state."
            )

        return cleaned
















class BatchTestResultForm(forms.ModelForm):
    class Meta:
        model = BatchTestResult
        fields = (
            "parameter",
            "value",
            "textual_result",
            "status",
            "inventory_equipment",
            "reference_standard_name",
            "reference_standard_lot",
            "reagent_lot_numbers",
            "expanded_uncertainty",
            "uncertainty_coverage_factor",
            "revision_reason",
        )
        widgets = {
            "value": forms.NumberInput(
                attrs={"step": "0.01"}
            ),
            "textual_result": forms.TextInput(),
        }

    def __init__(
        self,
        *args,
        process=None,
        batch=None,
        analyst=None,
        parameter=None,
        **kwargs,
    ):
        self.process = process
        self.batch = batch or getattr(
            process,
            "batch",
            None,
        )
        self.analyst = analyst
        self.selected_parameter = parameter

        super().__init__(
            *args,
            **kwargs,
        )

        if self.batch is not None and self.process is not None:
            queryset = self.process.required_specifications()
        elif self.batch is not None:
            analysis_request = getattr(self.batch, "analysis_request", None)
            if analysis_request is not None:
                queryset = analysis_request.get_required_specifications()
            else:
                queryset = ChemicalSpecification.current_for(
                    ChemicalSpecification.objects.filter(
                        chemical_id=self.batch.chemical_id,
                        is_required=True,
                    ).select_related("chemical", "method")
                )
        else:
            queryset = ChemicalSpecification.objects.none()

        from .inventory_instruments import inventory_equipment_queryset

        self.fields["inventory_equipment"] = InventoryEquipmentChoiceField(
            queryset=inventory_equipment_queryset(
                self.batch.treatment_plant_id if self.batch is not None else None
            ),
            required=bool(parameter is not None and parameter.requires_instrument),
            label="Inventory laboratory equipment",
            help_text=(
                "Equipment is plant scoped. Calibration state and serial number are checked and saved with the result."
            ),
        )

        self.fields[
            "parameter"
        ].queryset = queryset

        if parameter is not None:
            self.fields[
                "parameter"
            ].initial = parameter

        if self.instance and self.instance.pk and self.instance.value is not None:
            self.initial["value"] = format_test_result_value(self.instance.value)

        apply_field_classes(self)

    def clean_parameter(self):
        parameter = self.cleaned_data.get(
            "parameter"
        )

        if parameter is None:
            raise ValidationError(
                "An analytical parameter is required."
            )

        if self.batch is not None:
            if parameter.chemical_id != self.batch.chemical_id:
                raise ValidationError(
                    "The parameter does not belong to this chemical."
                )

        return parameter

    def clean(self):
        cleaned = super().clean()

        parameter = cleaned.get(
            "parameter"
        )
        value = cleaned.get(
            "value"
        )
        if value is not None:
            value = quantize_test_result_value(value)
            cleaned["value"] = value
        textual = (
            cleaned.get(
                "textual_result"
            )
            or ""
        ).strip()
        status = cleaned.get(
            "status"
        )

        _require_active_user(
            self.analyst,
            "An active analyst is required to record results.",
        )

        _require_permission(
            self.analyst,
            "ca.record_chemical_result",
            "You do not have permission to record chemical analysis results.",
        )

        if self.process is not None:
            if (
                self.process.status
                != ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS
            ):
                raise ValidationError(
                    "Results can only be recorded while analysis is active."
                )

            self.process.refresh_assigned_analysts()

            if not self.process.is_authorized_analyst(
                self.analyst
            ):
                raise ValidationError(
                    "The analyst is not assigned to this chemical analysis."
                )

        if (
            status in {
                BatchTestResult.Status.PASS,
                BatchTestResult.Status.FAIL,
            }
            and value is None
            and not textual
        ):
            raise ValidationError(
                "A numerical or textual analytical result is required."
            )

        if (
            status == BatchTestResult.Status.NA
            and value is not None
        ):
            raise ValidationError(
                "A Not Applicable result cannot contain a numerical value."
            )

        if parameter and value is not None:
            minimum = parameter.min_limit
            maximum = parameter.max_limit

            if (
                minimum is not None
                and value < minimum
                and status == BatchTestResult.Status.PASS
            ):
                cleaned["status"] = BatchTestResult.Status.FAIL

        if parameter and parameter.requires_instrument and not cleaned.get("inventory_equipment"):
            self.add_error("inventory_equipment", "Select the laboratory equipment used for this parameter.")

            if (
                maximum is not None
                and value > maximum
                and status == BatchTestResult.Status.PASS
            ):
                cleaned["status"] = BatchTestResult.Status.FAIL

            changed = self.instance.pk and any(
                self.has_changed() and field in self.changed_data
                for field in ("value", "textual_result", "status", "instrument")
            )
            if changed and not (cleaned.get("revision_reason") or "").strip():
                self.add_error("revision_reason", "Explain why this result is being amended or retested.")

            duplicates = BatchTestResult.objects.filter(
                batch=self.batch,
                parameter=parameter,
            )

            if self.instance.pk:
                duplicates = duplicates.exclude(
                    pk=self.instance.pk
                )

            if duplicates.exists():
                self.add_error(
                    "parameter",
                    "A result already exists for this parameter.",
                )

        return cleaned

    def save(self, commit=True):
        instance = super().save(
            commit=False
        )

        if self.batch is not None:
            instance.batch = self.batch

        if self.analyst is not None:
            instance.analyst = self.analyst

        instance.tested_at = timezone.now()

        if commit:
            instance.save()

        return instance


class ChemicalAnalysisInputForm(forms.Form):
    test_result = forms.ModelChoiceField(queryset=BatchTestResult.objects.none())
    inputs = forms.JSONField(widget=forms.Textarea(attrs={"rows": 7}))

    def __init__(
        self,
        *args,
        test_result=None,
        process=None,
        user=None,
        **kwargs,
    ):
        self.selected_test_result = test_result
        self.process = process
        self.user = user
        kwargs.pop("instance", None)

        super().__init__(
            *args,
            **kwargs,
        )

        queryset = BatchTestResult.objects.all()

        if process is not None:
            queryset = queryset.filter(
                batch=process.batch
            )
            queryset = queryset.filter(
                parameter__in=process.required_specifications()
            )

        if test_result is not None:
            queryset = queryset.filter(
                pk=test_result.pk
            )
            self.initial[
                "test_result"
            ] = test_result.pk

        self.fields[
            "test_result"
        ].queryset = queryset

        apply_field_classes(self)

    def save(self, commit=True):
        if not hasattr(self, "cleaned_data"):
            raise ValueError("Call is_valid() before saving chemical analysis inputs.")
        self.instance = self.cleaned_data["test_result"]
        previous_inputs = self.instance.method_inputs or {}
        new_inputs = self.cleaned_data["inputs"]
        if self.instance.pk and previous_inputs != new_inputs:
            is_retest = bool(
                self.process
                and self.process.status == ChemicalAnalysisProcess.WorkflowStatus.RETEST
                and self.process.retest_parameter_id == self.instance.parameter_id
            )
            if (previous_inputs or self.instance.status) and not is_retest:
                raise ValidationError("Recorded method inputs can only be changed through the retest workflow.")
            if is_retest:
                self.instance.revision_reason = (self.process.retest_reason or "").strip()
            elif not self.instance.revision_reason:
                self.instance.revision_reason = "Initial method measurements recorded."
        self.instance.method_inputs = new_inputs
        if commit:
            self.instance.save(update_fields={"method_inputs", "revision_reason"})
        return self.instance

    def clean_inputs(self):
        value = self.cleaned_data.get(
            "inputs"
        )

        if isinstance(value, dict):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = json.loads(
                    value
                )
            except (
                TypeError,
                ValueError,
                json.JSONDecodeError,
            ) as exc:
                raise ValidationError(
                    "Enter valid JSON containing the analytical inputs."
                ) from exc
        else:
            raise ValidationError(
                "Analytical inputs must be supplied as a JSON object."
            )

        if not isinstance(parsed, dict):
            raise ValidationError(
                "Analytical inputs must be a JSON object."
            )

        if not parsed:
            raise ValidationError(
                "At least one analytical input is required."
            )

        return parsed

    def clean(self):
        cleaned = super().clean()

        result = cleaned.get(
            "test_result"
        )
        inputs = cleaned.get(
            "inputs"
        ) or {}

        if result is None:
            return cleaned

        if self.process is not None:
            if result.batch_id != self.process.batch_id:
                raise ValidationError(
                    "The analytical result does not belong to this process."
                )

        method = getattr(
            result.parameter,
            "method",
            None,
        )

        if method is None:
            return cleaned

        try:
            ChemicalAnalysisInput.validate_values(method, inputs)
            if method.formula and result.value is not None:
                calculated = quantize_test_result_value(method.evaluate(inputs))
                if calculated != quantize_test_result_value(result.value):
                    raise ValidationError(
                        "The method inputs do not reproduce the recorded test result."
                    )
        except ValidationError as exc:
            raise ValidationError(exc.messages) from exc

        return cleaned


class DynamicChemicalAnalysisInputForm(forms.Form):
    def __init__(
        self,
        *args,
        test_result=None,
        **kwargs,
    ):
        self.test_result = test_result

        super().__init__(
            *args,
            **kwargs,
        )

        method = getattr(
            getattr(
                test_result,
                "parameter",
                None,
            ),
            "method",
            None,
        )

        if method is not None:
            definitions = _normalise_input_definitions(
                method.get_input_definitions()
            )

            for definition in definitions:
                name = definition["name"]
                unit = definition["unit"]
                label = definition["label"] + (f" ({unit})" if unit else "")
                required = definition["required"]
                field_type = definition["type"]
                help_text = definition["help_text"]

                minimum = definition[
                    "min_value"
                ]
                maximum = definition[
                    "max_value"
                ]

                if field_type in {
                    "text",
                    "string",
                }:
                    field = forms.CharField(
                        required=required,
                        label=label,
                        help_text=help_text,
                    )
                elif field_type in {
                    "integer",
                    "int",
                }:
                    field = forms.IntegerField(
                        required=required,
                        label=label,
                        help_text=help_text,
                    )
                elif field_type in {
                    "boolean",
                    "bool",
                }:
                    field = forms.BooleanField(
                        required=required,
                        label=label,
                        help_text=help_text,
                    )
                elif field_type in {
                    "choice",
                    "select",
                }:
                    field = forms.ChoiceField(
                        required=required,
                        label=label,
                        choices=definition[
                            "choices"
                        ],
                        help_text=help_text,
                    )
                else:
                    field = forms.DecimalField(
                        required=required,
                        label=label,
                        max_digits=16,
                        decimal_places=6,
                        min_value=(
                            Decimal(
                                str(minimum)
                            )
                            if minimum is not None
                            else None
                        ),
                        max_value=(
                            Decimal(
                                str(maximum)
                            )
                            if maximum is not None
                            else None
                        ),
                        help_text=help_text,
                    )

                self.fields[name] = field

        apply_field_classes(self)

    def clean(self):
        return super().clean()

    def as_input_dictionary(self):
        return {
            key: value
            for key, value in self.cleaned_data.items()
            if value not in (
                None,
                "",
            )
        }


class StandardizationChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        if hasattr(obj, "dropdown_label"):
            return obj.dropdown_label
        preparer = getattr(obj, "prepared_by", None)
        preparer_name = (
            (f"{preparer.first_name} {preparer.last_name}".strip() or preparer.get_username())
            if preparer else "Unassigned"
        )
        return (
            f"{obj.titrant.rname} ({obj.actual_normality} N) · "
            f"Ref {obj.standard.rname} ({obj.standard_normality} N) · "
            f"Prepared by {preparer_name} · {obj.preparation_date:%d %b %Y}"
        )


class FormulaDrivenChemicalAnalysisForm(forms.Form):
    """Collect method measurements and leave result/status calculation to the system."""

    def __init__(
        self,
        *args,
        parameter=None,
        batch=None,
        process=None,
        analyst=None,
        **kwargs,
    ):
        self.parameter = parameter
        self.batch = batch
        self.process = process
        self.analyst = analyst
        super().__init__(*args, **kwargs)

        method = getattr(parameter, "method", None)
        self.setup_errors = []
        if method is None:
            self.setup_errors.append(
                "No analytical method is assigned to this specification. Configure its method before recording results."
            )
        from .assay_procedures import (
            alumina_edta_input_definitions,
            basicity_procedure_for_chemical,
            build_assay_procedure_for_parameter,
            is_alumina_edta_method,
            is_alumina_parameter,
            is_basicity_parameter,
            is_ph_parameter,
            ph_procedure_for_chemical,
            ph_reading_definition,
        )

        self.is_ph_measurement = is_ph_parameter(parameter)
        self.is_alumina_measurement = is_alumina_parameter(parameter)
        self.is_basicity_measurement = is_basicity_parameter(parameter)
        self.ph_procedure = (
            ph_procedure_for_chemical(
                chemical=getattr(batch, "chemical", None),
                parameter=parameter,
            )
            if self.is_ph_measurement
            else None
        )
        self.basicity_procedure = (
            basicity_procedure_for_chemical(
                chemical=getattr(batch, "chemical", None),
                parameter=parameter,
            )
            if self.is_basicity_measurement
            else None
        )
        self.linked_al2o3_result = None
        if self.basicity_procedure and batch is not None:
            for existing_res in (
                BatchTestResult.objects
                .select_related("parameter")
                .filter(batch=batch, value__isnull=False)
                .order_by("-tested_at", "-pk")
            ):
                if is_alumina_parameter(existing_res.parameter):
                    self.linked_al2o3_result = existing_res
                    break
        definitions = _normalise_input_definitions(
            method.get_input_definitions() if method is not None else None
        )
        self.uses_chronological_alumina_procedure = bool(
            self.is_alumina_measurement and is_alumina_edta_method(method)
        )
        if self.uses_chronological_alumina_procedure:
            definitions = alumina_edta_input_definitions(definitions)
        self.assay_procedure = (
            None
            if self.is_ph_measurement
            else build_assay_procedure_for_parameter(
                chemical=getattr(batch, "chemical", None),
                parameter=parameter,
                method=method,
                definitions=definitions,
                has_standardization=any(
                    isinstance(d, dict) and d.get("uses_standardization")
                    for d in definitions
                ),
            )
        )
        self.uses_chronological_assay_procedure = bool(self.assay_procedure)
        self.uses_checklist_only_entry = bool(self.is_ph_measurement or self.assay_procedure)
        definition_names = {definition.get("name") for definition in definitions}
        self.uses_derived_zinc_chloride_average = bool(
            self.uses_chronological_alumina_procedure
            and {"V1", "V2", "V3", "V"}.issubset(definition_names)
        )
        self.ph_input_name = None
        if self.is_ph_measurement:
            ph_definition = ph_reading_definition(definitions)
            if ph_definition is None:
                self.setup_errors.append(
                    "The pH method must define one stabilized pH meter reading input."
                )
                definitions = []
            else:
                definitions = [ph_definition]
                self.ph_input_name = ph_definition["name"]
        self.input_names = []
        self.standardization_input_names = [
            d["name"] for d in definitions
            if d.get("uses_standardization") and not self.is_ph_measurement
        ]
        self.standardization_input_definitions = {
            d["name"]: d for d in definitions
            if d.get("uses_standardization") and not self.is_ph_measurement
        }
        self.standardization_mandatory = bool(
            self.standardization_input_names
        )

        if self.standardization_input_names and not self.is_ph_measurement:
            try:
                from standardization.models import Standardization

                std_qs = Standardization.objects.select_related("titrant", "standard").order_by(
                    "-preparation_date", "-created_at", "-pk"
                )
                std_map = {
                    str(item.pk): {
                        "actual_normality": str(item.actual_normality) if item.actual_normality is not None else "",
                        "standard_normality": str(item.standard_normality) if item.standard_normality is not None else "",
                    }
                    for item in std_qs
                }
                select_attrs = {"data-std-normalities": json.dumps(std_map)}
                if self.standardization_mandatory:
                    select_attrs["required"] = "required"
                self.fields["standardization"] = StandardizationChoiceField(
                    queryset=std_qs,
                    required=self.standardization_mandatory,
                    empty_label=(
                        "Select a Standardization record"
                        if self.standardization_mandatory
                        else "Manual normality entry (or select a Standardization)"
                    ),
                    label="Reagent standardization (Standardization app)",
                    help_text=(
                        "Select a saved Standardization record (required)."
                        if self.standardization_mandatory
                        else "Select a Standardization record to auto-fill normality, or enter the normality manually below."
                    ),
                    widget=forms.Select(attrs=select_attrs),
                )
            except Exception:
                pass

        for definition in definitions:
            name = definition["name"]
            if not name.isidentifier() or name in {"math", "__builtins__"}:
                self.setup_errors.append(
                    f"The analysis method has an invalid input name: {name}."
                )
                continue
            unit = definition["unit"]
            label = definition["label"] + (f" ({unit})" if unit else "")
            help_text = definition["help_text"]
            minimum = definition["min_value"]
            maximum = definition["max_value"]
            uses_std = bool(definition.get("uses_standardization"))
            attrs = {"step": "any"}
            if self.uses_derived_zinc_chloride_average and name == "V":
                # V is auto-populated as (V1 + V2 + V3) / 3 and never entered manually.
                v_widget = forms.NumberInput(
                    attrs={
                        "step": "any",
                        "readonly": "readonly",
                        "tabindex": "-1",
                        "placeholder": "Auto: (v₁ + v₂ + v₃) / 3",
                        "data-derived-titre-average": "true",
                        "data-alumina-auto-v": "true",
                        "data-formula-input": "V",
                        "class": "ca-alumina-compact-input ca-alumina-readonly-input",
                    }
                )
                # Validation boundaries are enforced in clean() on V1..V3 and derived V.
                self.fields[name] = forms.DecimalField(
                    required=False,
                    label=label,
                    help_text=help_text,
                    max_digits=20,
                    decimal_places=8,
                    widget=v_widget,
                )
                self.input_names.append(name)
                continue
            if uses_std:
                attrs["data-standardization-target"] = (
                    definition.get("standardization_value") or "actual_normality"
                )
                if self.standardization_mandatory:
                    attrs["readonly"] = "readonly"
            if self.is_ph_measurement and name == self.ph_input_name:
                attrs.update(
                    {
                        "data-ph-reading": "true",
                        "min": "0",
                        "max": "14",
                        "placeholder": "7.00",
                        "inputmode": "decimal",
                        "autocomplete": "off",
                        "class": "ca-ph-compact-input",
                    }
                )
            initial_value = None
            field_help = help_text
            if self.basicity_procedure:
                attrs["data-basicity-input"] = name
                if name == "m":
                    initial_value = "2.00"
                elif name == "V2":
                    initial_value = "20.00"
                elif name == "C2":
                    initial_value = "0.25"
                elif name == "silicon_percent":
                    initial_value = "0.00"
                elif name == "al2o3_percent" and self.linked_al2o3_result is not None:
                    linked_str = format_test_result_value(self.linked_al2o3_result.value)
                    initial_value = linked_str
                    attrs["readonly"] = "readonly"
                    field_help = (
                        f"Auto-linked from recorded batch Al₂O₃ assay ({linked_str} % m/m)."
                    )
            self.fields[name] = forms.DecimalField(
                required=True if self.is_ph_measurement else not uses_std,
                label=("Stabilized pH meter reading (pH)" if self.is_ph_measurement else label),
                help_text=field_help,
                initial=initial_value,
                max_digits=20,
                decimal_places=8,
                min_value=(Decimal("0") if self.is_ph_measurement else Decimal(str(minimum)) if minimum is not None else None),
                max_value=(Decimal("14") if self.is_ph_measurement else Decimal(str(maximum)) if maximum is not None else None),
                widget=forms.NumberInput(attrs=attrs),
            )
            self.input_names.append(name)

        if not self.is_ph_measurement and not self.is_alumina_measurement and not self.is_basicity_measurement:
            self.fields["reference_standard_name"] = forms.CharField(required=False, max_length=180, label="Reference standard")
            self.fields["reference_standard_lot"] = forms.CharField(required=False, max_length=120, label="Reference standard lot")
            self.fields["reagent_lot_numbers"] = forms.CharField(required=False, max_length=500, label="Reagent lot numbers")
            self.fields["expanded_uncertainty"] = forms.DecimalField(required=False, min_value=0, max_digits=24, decimal_places=12, label="Expanded measurement uncertainty")
            self.fields["uncertainty_coverage_factor"] = forms.DecimalField(required=False, min_value=Decimal("0.0001"), max_digits=8, decimal_places=4, initial=Decimal("2"), label="Uncertainty coverage factor (k)")

        if parameter is not None and not self.is_alumina_measurement and (parameter.requires_instrument or self.is_ph_measurement):
            try:
                from .inventory_instruments import inventory_equipment_queryset

                equipment = inventory_equipment_queryset(
                    batch.treatment_plant_id if batch is not None else None
                )
                self.fields["inventory_equipment"] = InventoryEquipmentChoiceField(
                    queryset=equipment,
                    empty_label="Select Inventory equipment",
                    required=True,
                    label="Inventory laboratory equipment",
                    help_text="Select the equipment used. Calibration and availability are checked against Inventory and recorded with the result.",
                )
            except Exception:
                self.setup_errors.append(
                    "The Inventory equipment register is unavailable, so required laboratory equipment cannot be selected."
                )

        if not self.input_names:
            self.setup_errors.append(
                "This formula based method has no input measurements configured. "
                "Configure its input fields before recording results."
            )
        self.ph_reading_field = self[self.ph_input_name] if self.ph_input_name in self.fields else None
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()
        if self.setup_errors:
            raise ValidationError(self.setup_errors)
        if self.uses_derived_zinc_chloride_average:
            titres = [cleaned.get(name) for name in ("V1", "V2", "V3")]
            if all(value is not None for value in titres):
                derived_v = (sum(titres, Decimal("0")) / Decimal("3")).quantize(
                    Decimal("0.00000001"), rounding=ROUND_HALF_UP
                )
                if derived_v < Decimal("0") or derived_v > Decimal("20"):
                    self.add_error("V", "Computed average volume V must remain between 0 and 20 mL.")
                else:
                    cleaned["V"] = derived_v
        standardization = cleaned.get("standardization")
        if self.standardization_mandatory and standardization is None:
            self.add_error(
                "standardization",
                "Select a saved Standardization record before submitting.",
            )
            return cleaned
        for name in getattr(self, "standardization_input_names", []):
            definition = self.standardization_input_definitions.get(name, {})
            source = definition.get("standardization_value") or "actual_normality"
            if standardization is not None:
                value = getattr(standardization, source, None)
                if value is not None:
                    # Once a record is selected, persist the exact value from
                    # that record so the linked standardization and method
                    # inputs cannot silently disagree.
                    cleaned[name] = value
                    continue
                self.add_error(
                    name,
                    f"The selected Standardization record has no {source.replace('_', ' ')} value.",
                )
                continue
            if cleaned.get(name) is None:
                self.add_error(name, "Enter this value or select a Standardization record.")

        if self.basicity_procedure:
            if self.linked_al2o3_result is not None and "al2o3_percent" in self.fields:
                cleaned["al2o3_percent"] = quantize_test_result_value(self.linked_al2o3_result.value)
            required_keys = ("m", "V2", "C2", "V1", "C1", "al2o3_percent")
            if all(cleaned.get(k) is not None for k in required_keys):
                from .assay_procedures import compute_kemira_basicity_metrics

                try:
                    metrics = compute_kemira_basicity_metrics(
                        m=cleaned["m"],
                        v2=cleaned["V2"],
                        c2=cleaned["C2"],
                        v1=cleaned["V1"],
                        c1=cleaned["C1"],
                        al2o3_percent=cleaned["al2o3_percent"],
                        silicon_percent=cleaned.get("silicon_percent") or 0,
                    )
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc
                if metrics["naoh_titrated_mmol"] > metrics["h_added_mmol"]:
                    self.add_error(
                        "V1",
                        "NaOH back-titration (V₁ × C₁) exceeds total H₂SO₄ dosed (2 × V₂ × C₂), yielding negative hydroxyl basicity. Verify volumes and reagent molarities.",
                    )
                elif metrics["basicity_percent"] > Decimal("100.00"):
                    raise ValidationError(
                        f"Computed basicity ({metrics['basicity_percent']:.2f}%) exceeds 100.00% (OH/Al > 3.00). "
                        "Verify % Al₂O₃, sample mass (m), and titrant readings."
                    )

        method_tags = getattr(getattr(self.parameter, "method", None), "tags", None) or []
        if isinstance(method_tags, str):
            method_tags = [method_tags]
        method_tags = {str(tag).strip().casefold() for tag in method_tags}
        if method_tags & {"quicklime_iodine", "quicklime_sugar", "quicklime_silica_insoluble"}:
            initial_loi_mass = cleaned.get("m_loi")
            loss_mass = cleaned.get("m_loss")
            if initial_loi_mass is not None and loss_mass is not None and loss_mass >= initial_loi_mass:
                self.add_error("m_loss", "Loss on ignition must be less than the initial quicklime test mass.")
            if method_tags & {"quicklime_iodine"}:
                blank_titre, sample_titre = cleaned.get("V1"), cleaned.get("V2")
                if blank_titre is not None and sample_titre is not None and sample_titre >= blank_titre:
                    self.add_error("V2", "The sample titre must be below the matching blank titre for the available-lime calculation.")
            elif method_tags & {"quicklime_sugar"}:
                blank_titre, sample_titre = cleaned.get("A"), cleaned.get("B")
                if blank_titre is not None and sample_titre is not None and sample_titre >= blank_titre:
                    self.add_error("B", "The sample titre must be below the matching blank titre for the available-lime calculation.")
            elif "quicklime_silica_insoluble" in method_tags:
                residue_mass, sample_mass = cleaned.get("m1"), cleaned.get("m2")
                if residue_mass is not None and sample_mass is not None and residue_mass > sample_mass:
                    self.add_error("m1", "The ignited insoluble residue cannot exceed the original sample mass.")
        elif "hydrated_lime_iodine" in method_tags:
            iodine_normality = cleaned.get("N1")
            thiosulphate_normality = cleaned.get("N2")
            sample_titre = cleaned.get("V")
            if all(value is not None for value in (iodine_normality, thiosulphate_normality, sample_titre)):
                if sample_titre * thiosulphate_normality >= Decimal("75") * iodine_normality:
                    self.add_error("V", "The thiosulphate titre must be below the iodine equivalent (75 × N₁) for the available-lime calculation.")
        elif "hydrated_lime_sugar" in method_tags:
            blank_titre, sample_titre = cleaned.get("A"), cleaned.get("B")
            if blank_titre is not None and sample_titre is not None and sample_titre >= blank_titre:
                self.add_error("B", "The sample titre must be below the matching blank titre for the available-lime calculation.")
        elif "hydrated_lime_volatile" in method_tags:
            initial_mass, dried_mass = cleaned.get("m1"), cleaned.get("m2")
            if initial_mass is not None and dried_mass is not None and dried_mass > initial_mass:
                self.add_error("m2", "Mass after drying cannot exceed the initial sample mass; verify constant-mass weighing.")
        elif "lime_silica_insoluble" in method_tags:
            residue_mass, sample_mass = cleaned.get("m1"), cleaned.get("m2")
            if residue_mass is not None and sample_mass is not None and residue_mass > sample_mass:
                self.add_error("m1", "The ignited insoluble residue cannot exceed the original sample mass.")
        elif "calcium_hypochlorite_available_chlorine" in method_tags:
            sample_mass = cleaned.get("sample_mass_g")
            dilution_volume = cleaned.get("dilution_volume_ml")
            aliquot_volume = cleaned.get("aliquot_volume_ml")
            titre = cleaned.get("V")
            normality = cleaned.get("N")
            acid_volume = cleaned.get("acid_volume_ml")
            if sample_mass is not None and sample_mass <= 0:
                self.add_error("sample_mass_g", "Sample mass must be greater than zero.")
            if dilution_volume is not None and dilution_volume <= 0:
                self.add_error("dilution_volume_ml", "Dilution volume must be greater than zero.")
            if aliquot_volume is not None and dilution_volume is not None and aliquot_volume > dilution_volume:
                self.add_error("aliquot_volume_ml", "The aliquot cannot exceed the prepared dilution volume.")
            if normality is not None and normality <= 0:
                self.add_error("N", "Standardized sodium thiosulphate normality must be greater than zero.")
            if acid_volume is not None and acid_volume <= 0:
                self.add_error("acid_volume_ml", "Record the positive acetic-acid volume specified by the approved local procedure.")
            if titre is not None and titre <= 0:
                self.add_error("V", "Record a positive cumulative sodium thiosulphate titre.")
        return cleaned

    def as_input_dictionary(self):
        return {
            name: float(self.cleaned_data[name])
            for name in self.input_names
        }


class StartAnalysisForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="I confirm that this batch is ready and I am starting laboratory analysis",
    )

    def __init__(
        self,
        *args,
        process=None,
        user=None,
        batch=None,
        **kwargs,
    ):
        self.process = process
        self.user = user
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated analyst is required to start analysis.",
        )

        _require_permission(
            self.user,
            "ca.start_chemical_analysis",
            "You do not have permission to start chemical analysis.",
        )

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        _validate_plant_access(
            self.user,
            self.process.batch.treatment_plant,
        )

        self.process.refresh_assigned_analysts()

        if not self.process.is_authorized_analyst(
            self.user
        ):
            raise ValidationError(
                "You are not assigned to this chemical analysis."
            )

        if not self.process.analysis_ready:
            raise ValidationError(
                "The analysis is not ready to start."
            )

        return cleaned


class CompleteAnalysisForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm that all required analytical tests are complete",
    )
    remarks = forms.CharField(
        required=False,
        max_length=1000,
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )

    def __init__(
        self,
        *args,
        process=None,
        user=None,
        batch=None,
        **kwargs,
    ):
        self.process = process
        self.user = user
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated analyst is required.",
        )

        _require_permission(
            self.user,
            "ca.complete_chemical_analysis",
            "You do not have permission to complete chemical analysis.",
        )

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        self.process.refresh_assigned_analysts()

        if not self.process.is_authorized_analyst(
            self.user
        ):
            raise ValidationError(
                "You are not assigned to this chemical analysis."
            )

        if not self.process.is_analysis_complete:
            raise ValidationError(
                "All required analytical tests must be completed first."
            )

        return cleaned


class QAReviewForm(forms.Form):
    confirm_inspection_report_read = forms.BooleanField(
        required=True,
        label="I confirm that I have opened, read, and understood the complete Inspection Committee Report for this chemical batch",
    )
    confirm_analyst_checklist_read = forms.BooleanField(
        required=True,
        label="I confirm that I have opened, read, and understood the complete Analyst Checklist Report for this chemical batch",
    )
    decision = forms.ChoiceField(
        label="Chemist review & Certificate of Analysis action",
        choices=(
            ("PASS", "Accept analysis & automatically generate Certificate of Analysis"),
            ("REJECT", "Reject batch"),
        ),
    )
    remarks = forms.CharField(
        required=False,
        max_length=3000,
        label="Chemist review remarks / CoA certification notes",
        widget=forms.Textarea(
            attrs={"rows": 4}
        ),
    )
    confirm = forms.BooleanField(
        required=True,
        label="I confirm this chemist review decision and authorize automated CoA certification with my digital signature and stamp",
    )

    def __init__(
        self,
        *args,
        user=None,
        process=None,
        batch=None,
        **kwargs,
    ):
        self.user = user
        self.process = process
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        self.has_failed_results = self.process is not None and self.process.failed_tests.exists()
        if self.has_failed_results:
            self.fields["decision"].choices = [
                ("REJECT", "Reject batch and issue non-conforming Certificate of Analysis"),
            ]
            self.fields["decision"].initial = "REJECT"
            self.fields["confirm"].label = (
                "I confirm batch rejection and authorize an unapproved, non-conforming Certificate of Analysis "
                "for record keeping; it does not permit use of the batch."
            )
        else:
            self.fields["decision"].choices = [
                ("PASS", "Accept analysis & automatically generate Certificate of Analysis"),
                ("REJECT", "Reject batch"),
            ]
            self.fields["decision"].initial = "PASS"

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        from ca.services.policies import validate_chemist_cert_approver

        validate_chemist_cert_approver(self.user, self.process, exc_class=ValidationError)

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        if self.process.status != (
            ChemicalAnalysisProcess.WorkflowStatus.QA
        ):
            raise ValidationError(
                "This analysis is not currently awaiting chemist review."
            )

        decision = cleaned.get("decision")
        raw_decision = (
            str(self.data.get(self.add_prefix("decision"), "") or "").strip()
            if self.is_bound
            else ""
        )
        if decision not in {"PASS", "REJECT"}:
            if not raw_decision and "decision" in self._errors:
                self.add_error(
                    "decision",
                    "Select a forward Chemist Review decision (Accept & Generate CoA, or Reject batch).",
                )
            else:
                raise ValidationError(
                    "Only forward Chemist Review actions (Accept & Generate CoA, or Reject batch) are permitted."
                )

        if decision == "PASS":
            if not self.process.is_analysis_complete:
                raise ValidationError(
                    "The analysis cannot pass Chemist Review while required tests remain incomplete."
                )
            if self.process.failed_tests.exists():
                raise ValidationError(
                    "Out-of-specification results cannot be accepted as conforming; reject the batch to issue a non-conforming Certificate of Analysis."
                )

        if (
            decision == "REJECT"
            and not (cleaned.get("remarks") or "").strip()
            and not self.has_failed_results
        ):
            self.add_error(
                "remarks",
                "Explain why the conforming analysis is being rejected.",
            )

        return cleaned


class ApprovalForm(forms.Form):
    decision = forms.ChoiceField(
        choices=(
            ("APPROVE", "Approve"),
        )
    )
    remarks = forms.CharField(
        required=False,
        max_length=3000,
        widget=forms.Textarea(
            attrs={"rows": 4}
        ),
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm this approval decision",
    )

    def __init__(
        self,
        *args,
        user=None,
        process=None,
        batch=None,
        **kwargs,
    ):
        self.user = user
        self.process = process
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An active approver is required.",
        )

        _require_permission(
            self.user,
            "ca.approve_chemical_batch",
            "You do not have permission to approve the chemical batch.",
        )

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        if self.process.status != (
            ChemicalAnalysisProcess.WorkflowStatus.QA
        ):
            raise ValidationError(
                "This process is not ready for final approval."
            )

        if not self.process.is_analysis_complete:
            raise ValidationError(
                "The analysis must be complete before approval."
            )

        if (
            cleaned.get("decision")
            == "REJECT"
            and not (
                cleaned.get(
                    "remarks"
                )
                or ""
            ).strip()
        ):
            self.add_error(
                "remarks",
                "A rejection reason is required.",
            )

        return cleaned


class RejectAnalysisForm(forms.Form):
    reason = forms.CharField(
        required=True,
        max_length=3000,
        widget=forms.Textarea(
            attrs={"rows": 4}
        ),
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm rejection",
    )

    def __init__(
        self,
        *args,
        user=None,
        process=None,
        batch=None,
        **kwargs,
    ):
        self.user = user
        self.process = process
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An active user is required.",
        )

        _require_permission(
            self.user,
            "ca.reject_chemical_batch",
            "You do not have permission to reject this analysis.",
        )

        if not (
            cleaned.get("reason")
            or ""
        ).strip():
            self.add_error(
                "reason",
                "A rejection reason is required.",
            )

        return cleaned


class RetestForm(forms.Form):
    parameter = forms.ModelChoiceField(
        queryset=ChemicalSpecification.objects.none(),
        empty_label="Select parameter",
    )
    reason = forms.CharField(
        required=True,
        max_length=3000,
        widget=forms.Textarea(
            attrs={"rows": 4}
        ),
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm retest request",
    )

    def __init__(
        self,
        *args,
        process=None,
        user=None,
        batch=None,
        **kwargs,
    ):
        self.process = process
        self.user = user
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        if process is not None:
            failed_ids = process.failed_tests.values_list("parameter_id", flat=True)
            self.fields["parameter"].queryset = (
                process.required_specifications()
                .filter(pk__in=failed_ids)
                .select_related("chemical", "method")
            )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An active analyst is required.",
        )

        _require_permission(
            self.user,
            "ca.perform_chemical_retest",
            "You do not have permission to request a chemical retest.",
        )

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        parameter = cleaned.get(
            "parameter"
        )

        if parameter is not None:
            if not self.process.required_specifications().filter(
                pk=parameter.pk
            ).exists():
                raise ValidationError(
                    "The selected parameter is not required for this analysis."
                )

            failed_result = self.process.failed_tests.filter(parameter_id=parameter.pk).first()
            if failed_result and failed_result.analyst_id == getattr(self.user, "pk", None):
                self.add_error("parameter", "The failed result must be repeated by the newly assigned analyst, not its original analyst.")

        reason = (
            cleaned.get("reason")
            or ""
        ).strip()

        if not reason:
            self.add_error(
                "reason",
                "A retest reason is required.",
            )

        return cleaned


class CAPAForm(forms.Form):
    corrective_action = forms.CharField(
        required=True,
        max_length=5000,
        widget=forms.Textarea(
            attrs={"rows": 5}
        ),
    )
    preventive_action = forms.CharField(
        required=True,
        max_length=5000,
        widget=forms.Textarea(
            attrs={"rows": 5}
        ),
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm CAPA submission",
    )

    def __init__(
        self,
        *args,
        user=None,
        process=None,
        batch=None,
        **kwargs,
    ):
        self.user = user
        self.process = process
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An active user is required to submit CAPA.",
        )

        _require_permission(
            self.user,
            "ca.review_chemical_analysis",
            "You do not have permission to submit CAPA.",
        )

        for field in (
            "corrective_action",
            "preventive_action",
        ):
            value = (
                cleaned.get(field)
                or ""
            ).strip()

            if not value:
                self.add_error(
                    field,
                    "This field is required.",
                )

        return cleaned


class CoAGenerationForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm generation of the Certificate of Analysis",
    )

    def __init__(
        self,
        *args,
        process=None,
        user=None,
        batch=None,
        **kwargs,
    ):
        self.process = process
        self.user = user
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated user is required.",
        )

        _require_permission(
            self.user,
            "ca.approve_chemical_coa",
            "You do not have permission to generate a Certificate of Analysis.",
        )

        if self.process is not None:
            if not self.process.is_analysis_complete:
                raise ValidationError(
                    "The analysis must be complete before the CoA is generated."
                )

        return cleaned


class CoAApprovalForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm approval of the Certificate of Analysis",
    )
    remarks = forms.CharField(
        required=False,
        max_length=3000,
        widget=forms.Textarea(
            attrs={"rows": 4}
        ),
    )

    def __init__(
        self,
        *args,
        user=None,
        process=None,
        batch=None,
        **kwargs,
    ):
        self.user = user
        self.process = process
        self.batch = batch or getattr(process, "batch", None)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An active certificate approver is required.",
        )

        _require_permission(
            self.user,
            "ca.approve_chemical_coa",
            "You do not have permission to approve the CoA.",
        )

        if self.process is not None:
            _validate_plant_access(
                self.user,
                self.process.batch.treatment_plant,
            )

        return cleaned


class ConfirmActionForm(forms.Form):
    action = forms.ChoiceField(
        label="Choose the batch disposition",
        choices=(
            ("UTILIZE", "Utilize the approved batch"),
            ("RETURN", "Return to supplier"),
        ),
        widget=forms.RadioSelect(),
    )
    confirm = forms.BooleanField(
        required=True,
        label="I confirm this is the correct disposition for the approved batch",
    )
    remarks = forms.CharField(
        required=False,
        max_length=2000,
        label="Disposition notes (optional)",
        help_text="These notes are retained with the batch disposition record.",
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )

    def __init__(
        self,
        *args,
        batch=None,
        user=None,
        process=None,
        allow_return=True,
        **kwargs,
    ):
        self.batch = batch or getattr(process, "batch", None)
        self.user = user
        self.process = process
        self.allow_return = bool(allow_return)

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)
        self.fields["action"].widget.attrs["class"] = "ca-disposition-radio-control"

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated user is required.",
        )

        if self.batch is None:
            raise ValidationError(
                "A chemical batch is required."
            )

        _validate_plant_access(
            self.user,
            self.batch.treatment_plant,
        )

        if self.batch.status != (
            ChemicalBatch.Status.APPROVED
        ):
            raise ValidationError(
                "Only approved chemical batches can be utilized or returned."
            )

        action = cleaned.get("action")
        if action == "RETURN" and not self.allow_return:
            raise ValidationError(
                "Returning a conforming batch to the supplier is disabled."
            )

        permission = {
            "UTILIZE": "ca.utilize_chemical_batch",
            "RETURN": "ca.return_chemical_batch",
        }.get(action)

        if permission:
            _require_permission(
                self.user,
                permission,
            )

        return cleaned


class BatchStatusTransitionForm(forms.Form):
    target_status = forms.ChoiceField(
        choices=()
    )
    remarks = forms.CharField(
        required=False,
        max_length=2000,
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm status transition",
    )

    def __init__(
        self,
        *args,
        batch=None,
        user=None,
        **kwargs,
    ):
        self.batch = batch
        self.user = user

        super().__init__(
            *args,
            **kwargs,
        )

        if batch is not None:
            labels = dict(
                ChemicalBatch.Status.choices
            )

            self.fields[
                "target_status"
            ].choices = [
                (
                    status,
                    labels.get(
                        status,
                        status,
                    ),
                )
                for status in batch.batch_transitions.get(
                    batch.status,
                    [],
                )
            ]

        apply_field_classes(self)

    def clean_target_status(self):
        target = self.cleaned_data.get(
            "target_status"
        )

        if self.batch is None:
            raise ValidationError(
                "A chemical batch is required."
            )

        if not self.batch.can_transition_to(
            target
        ):
            raise ValidationError(
                f"The batch cannot transition from "
                f"{self.batch.status} to {target}."
            )

        permission_map = {
            ChemicalBatch.Status.ANALYSED:
                "ca.complete_chemical_analysis",
            ChemicalBatch.Status.APPROVED:
                "ca.approve_chemical_batch",
            ChemicalBatch.Status.REJECTED:
                "ca.reject_chemical_batch",
            ChemicalBatch.Status.UTILIZED:
                "ca.utilize_chemical_batch",
            ChemicalBatch.Status.RETURNED:
                "ca.return_chemical_batch",
        }

        permission = permission_map.get(
            target
        )

        if permission:
            _require_permission(
                self.user,
                permission,
            )

        return target


class RequestStatusTransitionForm(forms.Form):
    target_status = forms.ChoiceField(
        choices=()
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm analysis request transition",
    )

    def __init__(
        self,
        *args,
        request=None,
        user=None,
        **kwargs,
    ):
        self.analysis_request = request
        self.user = user

        super().__init__(
            *args,
            **kwargs,
        )

        if request is not None:
            labels = dict(
                ChemicalAnalysisRequest.Status.choices
            )

            self.fields[
                "target_status"
            ].choices = [
                (
                    status,
                    labels.get(
                        status,
                        status,
                    ),
                )
                for status in request.request_transitions.get(
                    request.status,
                    (),
                )
            ]

        apply_field_classes(self)

    def clean_target_status(self):
        target = self.cleaned_data.get(
            "target_status"
        )

        if self.analysis_request is None:
            raise ValidationError(
                "An analysis request is required."
            )

        if not self.analysis_request.can_transition_to(
            target
        ):
            raise ValidationError(
                f"The analysis request cannot transition from "
                f"{self.analysis_request.status} to {target}."
            )

        return target


class ChemicalProcessActionForm(forms.Form):
    ACTION_CHOICES = (
        (
            "START_ANALYSIS",
            "Start analysis",
        ),
        (
            "COMPLETE_ANALYSIS",
            "Complete analysis",
        ),
        (
            "APPROVE",
            "Approve",
        ),
        (
            "REJECT",
            "Reject",
        ),
        (
            "RETEST",
            "Request retest",
        ),
        (
            "CAPA",
            "Initiate CAPA",
        ),
    )

    action = forms.ChoiceField(
        choices=ACTION_CHOICES
    )
    remarks = forms.CharField(
        required=False,
        max_length=2000,
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm workflow action",
    )

    def __init__(
        self,
        *args,
        process=None,
        available_actions=None,
        user=None,
        **kwargs,
    ):
        self.process = process
        self.user = user

        super().__init__(
            *args,
            **kwargs,
        )

        labels = dict(
            self.ACTION_CHOICES
        )

        if available_actions is None:
            available_actions = []

            if process is not None:
                status = process.status

                if status == ChemicalAnalysisProcess.WorkflowStatus.CHECKLIST:
                    if process.analysis_ready and _has_perm(user, "ca.start_chemical_analysis"):
                        available_actions.append("START_ANALYSIS")

                if status == (
                    ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS
                ):
                    if _has_perm(
                        user,
                        "ca.complete_chemical_analysis",
                    ):
                        available_actions.append(
                            "COMPLETE_ANALYSIS"
                        )

                if status == (
                    ChemicalAnalysisProcess.WorkflowStatus.QA
                ):
                    if _has_perm(
                        user,
                        "ca.approve_chemical_batch",
                    ):
                        available_actions.append(
                            "APPROVE"
                        )

                    if _has_perm(
                        user,
                        "ca.reject_chemical_batch",
                    ):
                        available_actions.append(
                            "REJECT"
                        )

                    if _has_perm(
                        user,
                        "ca.perform_chemical_retest",
                    ):
                        available_actions.append(
                            "RETEST"
                        )

                    if _has_perm(
                        user,
                        "ca.review_chemical_analysis",
                    ):
                        available_actions.append(
                            "CAPA"
                        )

        self.fields[
            "action"
        ].choices = [
            (
                action,
                labels.get(
                    action,
                    action.replace(
                        "_",
                        " ",
                    ).title(),
                ),
            )
            for action in available_actions
        ]

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated workflow user is required.",
        )

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        _validate_plant_access(
            self.user,
            self.process.batch.treatment_plant,
        )

        if self.process.status == (
            ChemicalAnalysisProcess.WorkflowStatus.COMPLETED
        ):
            raise ValidationError(
                "No workflow actions are available after completion."
            )

        action = cleaned.get(
            "action"
        )

        if not action:
            return cleaned

        permission_map = {
            "START_ANALYSIS":
                "ca.start_chemical_analysis",
            "COMPLETE_ANALYSIS":
                "ca.complete_chemical_analysis",
            "APPROVE":
                "ca.approve_chemical_batch",
            "REJECT":
                "ca.reject_chemical_batch",
            "RETEST":
                "ca.perform_chemical_retest",
            "CAPA":
                "ca.review_chemical_analysis",
        }

        permission = permission_map.get(
            action
        )

        if permission:
            _require_permission(
                self.user,
                permission,
            )

        return cleaned


class ChemicalDashboardActionForm(forms.Form):
    ACTION_CHOICES = (
        (
            "start_analysis",
            "Start analysis",
        ),
        (
            "complete_analysis",
            "Complete analysis",
        ),
        (
            "complete_checklist",
            "Complete checklist",
        ),
        (
            "complete_sampling",
            "Complete sampling",
        ),
        (
            "request_retest",
            "Request retest",
        ),
        (
            "qa_review",
            "Chemist review",
        ),
        (
            "capa",
            "CAPA",
        ),
        (
            "reject",
            "Reject",
        ),
        (
            "utilize",
            "Utilize",
        ),
        (
            "return",
            "Return to supplier",
        ),
    )

    action = forms.ChoiceField(
        choices=ACTION_CHOICES
    )
    process_id = forms.IntegerField(
        min_value=1,
        widget=forms.HiddenInput()
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm action",
    )
    remarks = forms.CharField(
        required=False,
        max_length=2000,
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )

    def __init__(
        self,
        *args,
        available_actions=None,
        process=None,
        user=None,
        **kwargs,
    ):
        self.process = process
        self.user = user

        super().__init__(
            *args,
            **kwargs,
        )

        if available_actions is not None:
            available = set(
                available_actions
            )

            self.fields[
                "action"
            ].choices = [
                choice
                for choice in self.ACTION_CHOICES
                if choice[0] in available
            ]

        if process is not None:
            self.initial.setdefault(
                "process_id",
                process.pk,
            )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated user is required.",
        )

        if self.process is None:
            raise ValidationError(
                "The chemical analysis process is required."
            )

        if (
            cleaned.get("process_id")
            != self.process.pk
        ):
            raise ValidationError(
                "The selected workflow process is invalid."
            )

        _validate_plant_access(
            self.user,
            self.process.batch.treatment_plant,
        )

        return cleaned


class UtilizationForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm utilization of the approved chemical batch",
    )
    quantity_used = forms.DecimalField(
        required=False,
        min_value=Decimal("0.000001"),
        max_digits=16,
        decimal_places=6,
        widget=forms.NumberInput(
            attrs={"step": "any"}
        ),
    )
    remarks = forms.CharField(
        required=False,
        max_length=2000,
        widget=forms.Textarea(
            attrs={"rows": 3}
        ),
    )

    def __init__(
        self,
        *args,
        batch=None,
        user=None,
        **kwargs,
    ):
        self.batch = batch
        self.user = user

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated user is required.",
        )

        _require_permission(
            self.user,
            "ca.utilize_chemical_batch",
            "You do not have permission to utilize chemical batches.",
        )

        if self.batch is None:
            raise ValidationError(
                "A chemical batch is required."
            )

        _validate_plant_access(
            self.user,
            self.batch.treatment_plant,
        )

        if self.batch.status != (
            ChemicalBatch.Status.APPROVED
        ):
            raise ValidationError(
                "Only approved batches can be utilized."
            )

        quantity = cleaned.get(
            "quantity_used"
        )

        if (
            quantity is not None
            and quantity
            > Decimal(
                str(
                    self.batch.quantity_received
                )
            )
        ):
            self.add_error(
                "quantity_used",
                "Quantity utilized cannot exceed quantity received.",
            )

        return cleaned


class ReturnToSupplierForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label="Confirm return of the chemical batch to supplier",
    )
    quantity_returned = forms.DecimalField(
        required=False,
        min_value=Decimal("0.000001"),
        max_digits=16,
        decimal_places=6,
        widget=forms.NumberInput(
            attrs={"step": "any"}
        ),
    )
    reason = forms.CharField(
        required=True,
        max_length=3000,
        widget=forms.Textarea(
            attrs={"rows": 4}
        ),
    )

    def __init__(
        self,
        *args,
        batch=None,
        user=None,
        **kwargs,
    ):
        self.batch = batch
        self.user = user

        super().__init__(
            *args,
            **kwargs,
        )

        apply_field_classes(self)
        if batch is not None and batch.supplier_collection_due_at:
            self.fields["confirm"].label = "Confirm the supplier collected the rejected consignment"
            self.fields["reason"].label = "Collection details"
            self.fields["reason"].help_text = "Record the supplier representative, handover details or collection evidence."

    def clean(self):
        cleaned = super().clean()

        _require_active_user(
            self.user,
            "An authenticated user is required.",
        )

        _require_permission(
            self.user,
            "ca.return_chemical_batch",
            "You do not have permission to return chemical batches.",
        )

        if self.batch is None:
            raise ValidationError(
                "A chemical batch is required."
            )

        _validate_plant_access(
            self.user,
            self.batch.treatment_plant,
        )

        if self.batch.status not in {
            ChemicalBatch.Status.APPROVED,
            ChemicalBatch.Status.REJECTED,
        }:
            raise ValidationError(
                "This batch cannot currently be returned to the supplier."
            )
        if self.batch.supplier_collection_due_at and self.batch.supplier_collected_at:
            raise ValidationError("Supplier collection has already been recorded.")

        if not (
            cleaned.get("reason")
            or ""
        ).strip():
            self.add_error(
                "reason",
                "A return reason is required.",
            )

        quantity = cleaned.get(
            "quantity_returned"
        )

        if (
            quantity is not None
            and quantity
            > Decimal(
                str(
                    self.batch.quantity_received
                )
            )
        ):
            self.add_error(
                "quantity_returned",
                "Quantity returned cannot exceed quantity received.",
            )

        return cleaned


class ChemicalSpecificationFilterForm(forms.Form):
    chemical = forms.ModelChoiceField(
        queryset=Chemical.objects.none(),
        required=False,
        empty_label="All chemicals",
    )
    required_only = forms.BooleanField(
        required=False,
        initial=True,
        label="Required specifications only",
    )

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        **kwargs,
    ):
        self.user = user
        self.treatment_plant = _effective_plant(
            user,
            treatment_plant,
        )

        super().__init__(
            *args,
            **kwargs,
        )

        self.fields[
            "chemical"
        ].queryset = Chemical.objects.order_by(
            "name"
        )

        apply_field_classes(self)


class TestResultFilterForm(forms.Form):
    status = forms.ChoiceField(
        required=False,
        choices=(
            ("", "All statuses"),
            *BatchTestResult.Status.choices,
        ),
    )
    parameter = forms.ModelChoiceField(
        queryset=ChemicalSpecification.objects.none(),
        required=False,
        empty_label="All parameters",
    )
    analyst = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        empty_label="All analysts",
    )

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        section=None,
        **kwargs,
    ):
        super().__init__(
            *args,
            **kwargs,
        )

        self.fields[
            "analyst"
        ].queryset = scoped_user_queryset(
            treatment_plant,
            section=section,
            user=user,
        )

        self.fields["parameter"].queryset = ChemicalSpecification.current_for(
            ChemicalSpecification.objects.select_related("chemical")
        ).order_by(
            "chemical__name",
            "parameter_name",
            "-version",
        )

        apply_field_classes(self)


class ProcessFilterForm(forms.Form):
    status = forms.ChoiceField(
        required=False,
        choices=(
            ("", "All workflow states"),
            *ChemicalAnalysisProcess.WorkflowStatus.choices,
        ),
    )
    analyst = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        empty_label="All analysts",
    )
    qa_officer = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        empty_label="All QA officers",
    )
    overdue_only = forms.BooleanField(
        required=False,
        label="Overdue only",
    )

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        section=None,
        **kwargs,
    ):
        super().__init__(
            *args,
            **kwargs,
        )

        users = scoped_user_queryset(
            treatment_plant,
            section=section,
            user=user,
        )

        self.fields[
            "analyst"
        ].queryset = users

        self.fields[
            "qa_officer"
        ].queryset = users

        apply_field_classes(self)


class ChemicalCertApproverForm(forms.Form):
    approver = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=True,
        empty_label="Select certificate approver",
    )
    confirm = forms.BooleanField(
        required=True,
        label="Confirm certificate approval assignment",
    )

    def __init__(
        self,
        *args,
        user=None,
        treatment_plant=None,
        **kwargs,
    ):
        self.user = user

        super().__init__(
            *args,
            **kwargs,
        )

        plant = _effective_plant(
            user,
            treatment_plant,
        )

        self.fields[
            "approver"
        ].queryset = approver_queryset(
            plant
        )

        apply_field_classes(self)

    def clean_approver(self):
        approver = self.cleaned_data.get(
            "approver"
        )

        if approver is None:
            raise ValidationError(
                "A certificate approver is required."
            )

        if not approver.is_active:
            raise ValidationError(
                "An inactive user cannot approve a certificate."
            )

        if not _has_perm(
            approver,
            "ca.approve_chemical_coa",
        ):
            raise ValidationError(
                "The selected user does not have the required CoA approval permission."
            )

        return approver


class AnalystAssignmentForm(forms.Form):
    analysts = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        required=True,
        widget=forms.CheckboxSelectMultiple(
            attrs={
                "aria-label": "Select analysts permitted to perform chemical analysis",
            }
        ),
    )
    confirm = forms.BooleanField(required=True, label="Confirm analyst assignment")

    def __init__(self, *args, process=None, user=None, **kwargs):
        self.process = process
        self.user = user
        super().__init__(*args, **kwargs)
        plant = getattr(process, "treatment_plant", None)
        if plant is None:
            plant = getattr(getattr(process, "batch", None), "treatment_plant", None)
        batch = getattr(process, "batch", None)
        analyst_queryset = (
            chemical_analysis_analyst_queryset(
                treatment_plant=plant,
                batch=batch,
                analysis_request=process if isinstance(process, ChemicalAnalysisRequest) else None,
            )
            if plant is not None else User.objects.none()
        )
        analyst_field = self.fields["analysts"]
        analyst_field.queryset = analyst_queryset
        analyst_field.help_text = "Only eligible Laboratory analysts rostered on the active Shift Control shift can be assigned."
        analyst_field.label_from_instance = lambda analyst: (
            f"{analyst.full_name} · @{analyst.get_username()}"
            if analyst.full_name
            else analyst.get_username()
        )
        analyst_candidates = list(analyst_queryset)
        self.analyst_count = len(analyst_candidates)
        analyst_field.choices = [
            (
                str(analyst.pk),
                analyst_field.label_from_instance(analyst),
            )
            for analyst in analyst_candidates
        ]
        if process is not None:
            self.initial["analysts"] = process.assigned_analysts.values_list("pk", flat=True)
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()
        _require_active_user(self.user)
        _require_permission(self.user, "ca.create_analysis_request", "You do not have permission to assign analysts.")
        if self.process is None:
            raise ValidationError("The chemical analysis process is required.")
        _validate_plant_access(self.user, self.process.treatment_plant)
        if not cleaned.get("analysts"):
            raise ValidationError("At least one analyst must be assigned.")
        return cleaned


class AnalystAutoAssignmentForm(forms.Form):
    confirm = forms.BooleanField(required=True, label="Confirm automatic analyst assignment")

    def __init__(self, *args, process=None, user=None, **kwargs):
        self.process = process
        self.user = user
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()
        _require_active_user(self.user)
        _require_permission(self.user, "ca.create_analysis_request", "You do not have permission to trigger analyst assignment.")
        if self.process is None or self.process.analysis_request_id is None:
            raise ValidationError("An analysis request is required before analyst assignment.")
        request = self.process.analysis_request
        if not request.assignment_overdue:
            raise ValidationError("An analyst is already assigned to this request.")
        _validate_plant_access(self.user, self.process.treatment_plant)
        return cleaned


class ChemicalBatchInspectionForm(forms.Form):
    country_of_origin = forms.ChoiceField(
        required=True,
        label="Country of origin",
        choices=ChemicalBatchInspection._meta.get_field("country_of_origin").choices,
    )
    bill_of_lading = forms.FileField(
        required=False,
        label="Bill of lading",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}),
    )
    vehicle_registration = forms.CharField(
        required=True,
        max_length=40,
        label="Truck / vehicle registration",
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "e.g. KXX 123A"}),
    )
    vehicle_seal_number = forms.CharField(
        required=False,
        max_length=100,
        label="Delivery seal number",
        help_text="Enter the seal number when the delivery is sealed; otherwise select not applicable.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "Optional"}),
    )
    manufacturer_batch_number = forms.CharField(
        required=True,
        max_length=100,
        label="Manufacturer batch number",
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "As printed on the package"}),
    )
    manufacture_date = forms.DateField(
        required=True,
        label="Manufacture date",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    expiry_date = forms.DateField(
        required=True,
        label="Expiry date",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    observed_storage_conditions = forms.CharField(
        required=True,
        max_length=255,
        label="Storage conditions on label",
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "e.g. Keep cool and dry"}),
    )
    observed_package_count = forms.IntegerField(
        required=True,
        min_value=1,
        max_value=2147483647,
        label="Packages counted",
        widget=forms.NumberInput(attrs={"min": "1", "step": "1"}),
    )
    expiry_label_attachment = forms.FileField(
        required=True,
        label="Expiry label",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}),
    )
    batch_number_label_attachment = forms.FileField(
        required=True,
        label="Batch number label",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}),
    )
    declared_package_weight = forms.DecimalField(
        required=True,
        min_value=Decimal("0.1"),
        max_digits=18,
        decimal_places=1,
        label="Declared net weight per package",
        help_text="Pre-filled from the package weight captured at receipt; each sample is checked against it.",
        widget=forms.NumberInput(attrs={"min": "0.1", "step": "0.1"}),
    )
    inspection_notes = forms.CharField(
        required=False,
        label="Inspection notes",
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, inspection=None, batch=None, user=None, **kwargs):
        self.inspection = inspection
        self.batch = batch or getattr(inspection, "batch", None)
        self.user = user
        super().__init__(*args, **kwargs)
        if self.batch is None:
            raise ValidationError("A chemical batch is required for inspection.")
        self.samples = list(inspection.samples.order_by("package_number")) if inspection else []
        self.fields["country_of_origin"].initial = inspection.country_of_origin if inspection else "KE"
        if inspection is not None:
            self.fields["expiry_label_attachment"].required = not bool(inspection.expiry_label_attachment)
            self.fields["batch_number_label_attachment"].required = not bool(inspection.batch_number_label_attachment)
        submitted_country = (
            self.data.get("country_of_origin")
            if self.is_bound
            else self.fields["country_of_origin"].initial
        )
        self.fields["bill_of_lading"].required = str(submitted_country or "KE").upper() != "KE" and not bool(
            inspection and inspection.bill_of_lading
        )
        if self.batch.package_weight is not None:
            self.fields["declared_package_weight"].initial = Decimal(
                str(self.batch.package_weight)
            ).quantize(Decimal("0.1"))
            self.fields["declared_package_weight"].disabled = True
        if inspection is not None:
            self.fields["vehicle_registration"].initial = inspection.vehicle_registration
            self.fields["vehicle_seal_number"].initial = inspection.vehicle_seal_number
            self.fields["manufacturer_batch_number"].initial = inspection.manufacturer_batch_number
            self.fields["manufacture_date"].initial = inspection.manufacture_date
            self.fields["expiry_date"].initial = inspection.expiry_date
            self.fields["observed_storage_conditions"].initial = inspection.observed_storage_conditions
            self.fields["observed_package_count"].initial = inspection.observed_package_count
            if self.batch.package_weight is None and self.batch.quantity_received is not None:
                self.fields["declared_package_weight"].initial = Decimal(
                    str(inspection.declared_package_weight)
                ).quantize(Decimal("0.1"))
                self.fields["declared_package_weight"].disabled = True

        self.checklist_field_names = []
        for key, label in CHEMICAL_INSPECTION_CHECKLIST:
            if key in CHEMICAL_INSPECTION_AUTOMATIC_CHECKLIST:
                automatic_value = ""
                if inspection and inspection.observed_package_count is not None:
                    automatic_value = (
                        "PASS"
                        if inspection.observed_package_count == inspection.package_count
                        else "FAIL"
                    )
                self.fields[key] = forms.ChoiceField(
                    required=False,
                    disabled=True,
                    label=label,
                    choices=(("", "Awaiting committee count"), ("PASS", "Match"), ("FAIL", "Mismatch")),
                    initial=automatic_value,
                    help_text="Automatically compares the package count recorded at receipt with the committee count.",
                    widget=forms.Select(attrs={"data-inspection-auto-check": key}),
                )
                continue
            choices = (("", "Select result"), ("PASS", "Pass"), ("FAIL", "Fail"))
            if key in CHEMICAL_INSPECTION_OPTIONAL_CHECKLIST:
                choices += (("NOT_APPLICABLE", "Not applicable"),)
            self.fields[key] = forms.ChoiceField(
                required=True,
                label=label,
                choices=choices,
                initial=(inspection.checklist_results.get(key) if inspection else None),
            )
            self.checklist_field_names.append(key)

        self.sample_field_names = []
        for sample in self.samples:
            name = f"package_weight_{sample.pk}"
            measured_weight = sample.measured_weight
            if measured_weight is not None:
                measured_weight = Decimal(str(measured_weight)).quantize(Decimal("0.1"))
            self.fields[name] = forms.DecimalField(
                required=True,
                min_value=Decimal("0.1"),
                max_digits=18,
                decimal_places=1,
                label=f"Measured weight · package {sample.package_number}",
                help_text=f"Enter the measured net weight in {self.batch.unit}.",
                initial=measured_weight,
                widget=forms.NumberInput(attrs={
                    "min": "0.1",
                    "step": "0.1",
                    "data-sampling-weight": "true",
                    "aria-keyshortcuts": "ArrowLeft ArrowRight ArrowUp ArrowDown",
                }),
            )
            self.sample_field_names.append(name)
        apply_field_classes(self)

    def _clean_label_evidence(self, field_name):
        upload = self.cleaned_data.get(field_name)
        if not upload:
            return upload
        if Path(upload.name).suffix.lower() not in ChemicalBatchReceiptForm.RECEIPT_DOCUMENT_EXTENSIONS:
            raise ValidationError("Upload a PDF, PNG or JPEG document.")
        if upload.size > ChemicalBatchReceiptForm.MAX_RECEIPT_DOCUMENT_SIZE:
            raise ValidationError("Each label attachment must be 20 MB or smaller.")
        return upload

    def clean_expiry_label_attachment(self):
        return self._clean_label_evidence("expiry_label_attachment")

    def clean_batch_number_label_attachment(self):
        return self._clean_label_evidence("batch_number_label_attachment")

    def clean_bill_of_lading(self):
        upload = self.cleaned_data.get("bill_of_lading")
        if upload and Path(upload.name).suffix.lower() not in ChemicalBatchReceiptForm.RECEIPT_DOCUMENT_EXTENSIONS:
            raise ValidationError("Upload a PDF, PNG or JPEG document.")
        if upload and upload.size > ChemicalBatchReceiptForm.MAX_RECEIPT_DOCUMENT_SIZE:
            raise ValidationError("The bill of lading must be 20 MB or smaller.")
        return upload

    def clean(self):
        cleaned = super().clean()
        _require_active_user(self.user)
        _validate_plant_access(self.user, self.batch.treatment_plant)
        from ca.services.inspection_committee import (
            committee_attendance_status,
            is_active_committee_secretary,
        )

        if not is_active_committee_secretary(self.user, self.batch.treatment_plant_id):
            self.add_error(None, "Only the appointed Inspection Committee secretary may submit the checklist.")
        seal_number = (cleaned.get("vehicle_seal_number") or "").strip()
        seal_result = cleaned.get("delivery_seal_matches")
        if seal_result == "PASS" and not seal_number:
            self.add_error("vehicle_seal_number", "Record the seal number before passing the seal check.")
        elif seal_result == "NOT_APPLICABLE" and seal_number:
            self.add_error("delivery_seal_matches", "A recorded seal number cannot be marked not applicable.")
        attendance = committee_attendance_status(self.batch)
        if attendance["total_members"] == 0:
            self.add_error(None, "Appoint an Inspection Committee before inspecting this consignment.")
        elif not attendance["quorum_possible"]:
            self.add_error(None, "Appoint at least one active committee member in addition to the secretary.")
        elif not attendance["network_configured"]:
            self.add_error(None, "Configure this treatment plant's inspection LAN before inspecting a consignment.")
        elif not attendance["quorum_met"]:
            self.add_error(
                None,
                f"The inspection form unlocks when at least two-thirds of active committee members, "
                f"excluding the secretary, acknowledge their notification "
                f"({attendance['quorum_present_count']} of {attendance['quorum_member_count']} present; "
                f"{attendance['required_count']} required).",
            )
        elif not any(
            member.user_id == getattr(self.user, "pk", None)
            and member.role == ChemicalInspectionCommitteeMember.Role.SECRETARY
            for member in attendance["present_members"]
        ):
            self.add_error(None, "The appointed committee secretary must acknowledge the inspection notification before submitting the checklist.")
        declared_weight = cleaned.get("declared_package_weight")
        if (
            declared_weight is not None
            and self.batch.package_weight is not None
            and declared_weight != self.batch.package_weight
        ):
            self.add_error(
                "declared_package_weight",
                "This value must match the package weight captured at receipt.",
            )
        country_code = str(cleaned.get("country_of_origin") or "KE").upper()
        if country_code != "KE" and not cleaned.get("bill_of_lading") and not (
            self.inspection and self.inspection.bill_of_lading
        ):
            self.add_error("bill_of_lading", "A bill of lading is required for non-Kenyan origin.")
        if self.inspection is None or self.inspection.status != ChemicalBatchInspection.Status.PENDING:
            raise ValidationError("There is no pending inspection attempt to complete.")
        if len(self.samples) != self.inspection.sample_count:
            raise ValidationError("The sampling plan is incomplete. Contact an administrator before proceeding.")
        if self.inspection_failure_reasons(cleaned) and not (cleaned.get("inspection_notes") or "").strip():
            self.add_error("inspection_notes", "Add a brief reason for any failed check, weight, identity, date or count.")
        return cleaned

    def inspection_failure_reasons(self, cleaned=None):
        cleaned = cleaned if cleaned is not None else getattr(self, "cleaned_data", {})
        if self.inspection is None:
            return []

        reasons = []
        labels = dict(CHEMICAL_INSPECTION_CHECKLIST)
        for key in self.checklist_field_names:
            if cleaned.get(key) == "FAIL":
                reasons.append(labels.get(key, key.replace("_", " ").title()))

        observed_count = cleaned.get("observed_package_count")
        if observed_count is not None and observed_count != self.inspection.package_count:
            reasons.append(
                f"Package count differs: {observed_count} observed; {self.inspection.package_count} expected"
            )
        if not (cleaned.get("manufacturer_batch_number") or "").strip():
            reasons.append("Manufacturer batch number is missing")
        if not (cleaned.get("observed_storage_conditions") or "").strip():
            reasons.append("Storage conditions are missing")

        manufacture_date = cleaned.get("manufacture_date")
        expiry_date = cleaned.get("expiry_date")
        today = timezone.localdate()
        if not (
            manufacture_date
            and expiry_date
            and manufacture_date <= expiry_date
            and manufacture_date <= today
            and expiry_date >= today
        ):
            reasons.append("Manufacture or expiry date is invalid for the inspection date")

        declared_weight = cleaned.get("declared_package_weight")
        if declared_weight is not None:
            for sample in self.samples:
                name = f"package_weight_{sample.pk}"
                measured_weight = cleaned.get(name)
                if (
                    measured_weight is not None
                    and abs(measured_weight - declared_weight) > self.inspection.weight_tolerance
                ):
                    reasons.append(
                        f"Package {sample.package_number} weight is outside the allowed tolerance"
                    )
        return reasons

    def inspection_would_fail(self):
        return bool(self.inspection_failure_reasons())

    def save_inspection(self):
        results = {key: self.cleaned_data[key] for key in self.checklist_field_names}
        measurements = {
            sample.pk: self.cleaned_data[f"package_weight_{sample.pk}"]
            for sample in self.samples
        }
        return self.inspection.complete(
            checklist_results=results,
            measured_weights=measurements,
            declared_package_weight=self.cleaned_data["declared_package_weight"],
            vehicle_registration=self.cleaned_data["vehicle_registration"],
            vehicle_seal_number=self.cleaned_data.get("vehicle_seal_number", ""),
            manufacturer_batch_number=self.cleaned_data.get("manufacturer_batch_number", ""),
            manufacture_date=self.cleaned_data.get("manufacture_date"),
            expiry_date=self.cleaned_data.get("expiry_date"),
            observed_storage_conditions=self.cleaned_data.get("observed_storage_conditions", ""),
            observed_package_count=self.cleaned_data["observed_package_count"],
            country_of_origin=self.cleaned_data["country_of_origin"],
            bill_of_lading=self.cleaned_data.get("bill_of_lading"),
            expiry_label_attachment=self.cleaned_data.get("expiry_label_attachment"),
            batch_number_label_attachment=self.cleaned_data.get("batch_number_label_attachment"),
            notes=self.cleaned_data.get("inspection_notes", ""),
            performed_by=self.user,
        )


class SupplyChainInspectionReviewForm(forms.Form):
    decision = forms.ChoiceField(
        required=True,
        label="Supply Chain decision",
        choices=((ChemicalBatchInspection.SupplyChainDecision.REJECT, "Reject consignment and require supplier collection"),),
        widget=forms.RadioSelect,
    )
    remarks = forms.CharField(
        required=True,
        min_length=5,
        label="Decision and reason",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    confirm = forms.BooleanField(required=True, label="Confirm this Supply Chain decision")

    def __init__(self, *args, inspection=None, user=None, **kwargs):
        self.inspection = inspection
        self.user = user
        super().__init__(*args, **kwargs)
        apply_field_classes(self)

    def clean(self):
        cleaned = super().clean()
        _require_active_user(self.user)
        _require_permission(self.user, "ca.reject_chemical_batch", "You do not have permission to review failed inspections.")
        if self.inspection is None or not (
            self.inspection.status == ChemicalBatchInspection.Status.FAIL
            or self.inspection.report_approval_status == ChemicalBatchInspection.ReportApprovalStatus.REJECTED
        ):
            raise ValidationError("A failed inspection or rejected committee report is required.")
        if self.inspection.reviewed_at:
            raise ValidationError("Supply Chain has already reviewed this failed inspection.")
        _validate_plant_access(self.user, self.inspection.batch.treatment_plant)
        return cleaned


class ChemicalInspectionReportGateForm(forms.Form):
    pass

    def save_review(self):
        return self.inspection.record_supply_chain_decision(
            decision=self.cleaned_data["decision"],
            remarks=self.cleaned_data["remarks"],
            reviewed_by=self.user,
        )
