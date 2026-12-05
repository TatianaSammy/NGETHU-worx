from __future__ import annotations

import re
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Max

from analysis_methods.models import ChemicalAnalysisMethod
from ca.models import ChemicalAnalysisInput, ChemicalSpecification


METHOD_NAME = "Potentiometric Method"
METHOD_REFERENCE = "Internal laboratory pH procedure"
METHOD_FORMULA = "stabilized_ph_reading"
METHOD_UNIT = "pH"
INPUT_DEFINITION = {
    "name": "stabilized_ph_reading",
    "label": "Stabilized pH meter reading",
    "type": "decimal",
    "unit": "pH",
    "required": True,
    "min_value": "0",
    "max_value": "14",
    "help_text": "Record the stable value displayed by the calibrated pH meter after the prescribed sample preparation.",
}


def is_ph_specification(specification: ChemicalSpecification) -> bool:
    return bool(re.search(r"\bph\b", specification.parameter_name or "", re.IGNORECASE))


def input_is_current(method: ChemicalAnalysisMethod) -> bool:
    if (
        method.formula != METHOD_FORMULA
        or method.unit.strip().casefold() != METHOD_UNIT.casefold()
        or method.inputs_structure != [INPUT_DEFINITION]
        or method.category != "Potentiometric Analysis"
        or method.rounding_precision != 2
        or method.rounding_mode != "HALF_UP"
    ):
        return False
    rows = list(method.analysis_inputs.order_by("position", "pk"))
    if not rows:
        definitions = method._input_definitions_from_structure()
        return len(definitions) == 1 and all(
            definitions[0].get(key) == value for key, value in INPUT_DEFINITION.items()
        )
    if len(rows) != 1:
        return False
    row = rows[0]
    return all((
        row.name == INPUT_DEFINITION["name"],
        row.label == INPUT_DEFINITION["label"],
        row.input_type == INPUT_DEFINITION["type"],
        row.unit == INPUT_DEFINITION["unit"],
        row.required is True,
        row.min_value == Decimal(INPUT_DEFINITION["min_value"]),
        row.max_value == Decimal(INPUT_DEFINITION["max_value"]),
        row.help_text == INPUT_DEFINITION["help_text"],
        not row.uses_standardization,
        row.standardization_value == "",
    ))


class Command(BaseCommand):
    help = "Configure the standardized Potentiometric Method and its stabilized pH input."

    @transaction.atomic
    def handle(self, *args, **options):
        versions = ChemicalAnalysisMethod.objects.filter(method__iexact=METHOD_NAME)
        method = versions.order_by("-version", "-updated_at", "-pk").first()
        created_version = False

        if method is None or not input_is_current(method):
            latest_version = versions.aggregate(value=Max("version"))["value"] or 0
            method = ChemicalAnalysisMethod(
                method=METHOD_NAME,
                version=latest_version + 1,
                kebs_reference=METHOD_REFERENCE,
                formula=METHOD_FORMULA,
                inputs_structure=[INPUT_DEFINITION],
                unit=METHOD_UNIT,
                rounding_precision=2,
                rounding_mode="HALF_UP",
                description=(
                    "Direct potentiometric measurement of pH with a calibrated pH meter. "
                    "The analyst records the stabilized meter reading; the workflow captures "
                    "the selected Inventory equipment and procedure checks."
                ),
                category="Potentiometric Analysis",
                tags=["pH", "potentiometric", "pH-meter"],
                is_active=True,
            )
            method.save()
            created_version = True
        else:
            if not method.is_active:
                method.is_active = True
            method.save()

        # Keep one active canonical version so new specifications and admin
        # selectors cannot drift between duplicate Potentiometric Methods.
        ChemicalAnalysisMethod.objects.filter(
            method__iexact=METHOD_NAME,
            is_active=True,
        ).exclude(pk=method.pk).update(is_active=False)

        input_record, _ = ChemicalAnalysisInput.objects.update_or_create(
            method=method,
            name=INPUT_DEFINITION["name"],
            defaults={
                "label": INPUT_DEFINITION["label"],
                "input_type": INPUT_DEFINITION["type"],
                "unit": INPUT_DEFINITION["unit"],
                "help_text": INPUT_DEFINITION["help_text"],
                "required": True,
                "min_value": INPUT_DEFINITION["min_value"],
                "max_value": INPUT_DEFINITION["max_value"],
                "choices": [],
                "uses_standardization": False,
                "standardization_value": "",
                "position": 0,
            },
        )
        ChemicalAnalysisInput.objects.filter(method=method).exclude(pk=input_record.pk).delete()

        specifications = [
            specification
            for specification in ChemicalSpecification.objects.filter(is_active=True).select_related("method")
            if is_ph_specification(specification)
        ]
        updated_specs = 0
        for specification in specifications:
            if (
                specification.method_id == method.pk
                and specification.unit == METHOD_UNIT
            ):
                continue
            specification.method = method
            specification.unit = METHOD_UNIT
            specification.save()
            updated_specs += 1

        for legacy in ChemicalAnalysisMethod.objects.filter(is_active=True).exclude(pk=method.pk):
            if not re.search(r"\bpotentiometric\b", legacy.method or "", re.IGNORECASE):
                continue
            if not ChemicalSpecification.objects.filter(method=legacy, is_active=True).exists():
                legacy.is_active = False
                legacy.save(update_fields=["is_active"])

        version_action = "Created" if created_version else "Reused"
        self.stdout.write(self.style.SUCCESS(
            f"{version_action} {method.method} v{method.version} ({method.pk}); "
            f"synced {ChemicalAnalysisInput.objects.filter(method=method).count()} pH input; "
            f"updated {updated_specs} active pH specification(s)."
        ))
