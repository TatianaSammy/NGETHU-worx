import hashlib
import json

from django.db import migrations
from django.db.models import Q


METHOD_NAME = "Complexometric Titration (EDTA Method)"
METHOD_REFERENCE = "KS 85:2007 (Clause B.2.5 / B.2.6)"
METHOD_UNIT = "% m/m"
METHOD_FORMULA = "((10.2 * (20 - V)) / E) * (N1 / 0.1)"
METHOD_DESCRIPTION = (
    "Determination of total aluminium oxide (Al2O3) content in Aluminium Sulphate "
    "per KS 85:2007 (B.2.5 Procedure & B.2.6 Calculation). Dissolve 10 g or 20 g of "
    "Al2(SO4)3 in distilled water, make up to 1 L, pipette 50 mL into a 250 mL flask, "
    "add 20 mL EDTA, 15 mL ammonium acetate, and 2.5 mL NH4Cl/NH3 buffer, heat to "
    "60 C, cool to room temperature, add 1-2 drops eriochrome indicator (blue), and "
    "titrate excess EDTA with ZnCl2 solution to the reddish-purple endpoint. Repeat the titration "
    "three times on representative aliquots and use the arithmetic mean ZnCl2 volume in the calculation "
    "(1 mL EDTA = 5.1 mg Al2O3)."
)
METHOD_TAGS = ["aluminium-sulphate", "alum", "al2o3", "edta", "titration", "ks-85-2007"]
INPUTS = [
    {
        "name": "V1",
        "label": "Zinc chloride titre 1 (v₁)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": "First replicate: zinc chloride volume used to reach the reddish-purple endpoint.",
    },
    {
        "name": "V2",
        "label": "Zinc chloride titre 2 (v₂)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": "Second replicate zinc chloride titre; the calculation uses the mean of all three titres.",
    },
    {
        "name": "V3",
        "label": "Zinc chloride titre 3 (v₃)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": "Third replicate zinc chloride titre; the calculation uses the mean of all three titres.",
    },
    {
        "name": "V",
        "label": "Average zinc chloride volume (V)",
        "type": "decimal",
        "unit": "mL",
        "required": False,
        "min_value": "0",
        "max_value": "20",
        "help_text": "Automatically calculated as (V₁ + V₂ + V₃) / 3.",
    },
    {
        "name": "E",
        "label": "Mass of Sample Used (E)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "max_value": "100",
        "help_text": "Mass in grams of Al2(SO4)3 sample weighed (10 g or 20 g per Clause B.2.5).",
    },
    {
        "name": "N1",
        "label": "Known normality of EDTA reference standard (N1)",
        "type": "decimal",
        "unit": "N",
        "required": True,
        "uses_standardization": True,
        "standardization_value": "standard_normality",
        "min_value": "0.0001",
        "max_value": "5",
        "help_text": (
            "Known normality of the EDTA reference standard used to standardize Zinc Chloride. "
            "The compatible Standardization record supplies this reference value."
        ),
    },
]


def _formula_hash(version):
    payload = json.dumps(
        {
            "method": METHOD_NAME,
            "reference": METHOD_REFERENCE,
            "formula": METHOD_FORMULA,
            "inputs": INPUTS,
            "unit": METHOD_UNIT,
            "precision": 2,
            "rounding_mode": "HALF_UP",
            "version": version,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _sync_input_rows(AnalysisInput, database, method):
    for position, definition in enumerate(INPUTS):
        AnalysisInput.objects.using(database).update_or_create(
            method_id=method.pk,
            name=definition["name"],
            defaults={
                "label": definition["label"],
                "input_type": definition.get("type", "decimal"),
                "unit": definition.get("unit", ""),
                "help_text": definition.get("help_text", ""),
                "required": definition.get("required", True),
                "min_value": definition.get("min_value"),
                "max_value": definition.get("max_value"),
                "choices": definition.get("choices") or [],
                "uses_standardization": definition.get("uses_standardization", False),
                "standardization_value": definition.get("standardization_value", ""),
                "position": position,
            },
        )
    AnalysisInput.objects.using(database).filter(method_id=method.pk).exclude(
        name__in=[definition["name"] for definition in INPUTS]
    ).delete()


def _correct_method(method):
    return bool(
        method
        and method.method == METHOD_NAME
        and method.formula == METHOD_FORMULA
        and method.inputs_structure == INPUTS
        and method.kebs_reference == METHOD_REFERENCE
        and method.unit == METHOD_UNIT
        and method.rounding_precision == 2
        and method.rounding_mode == "HALF_UP"
    )


def configure_alumina_titres(apps, schema_editor):
    database = schema_editor.connection.alias
    Chemical = apps.get_model("ca", "Chemical")
    Specification = apps.get_model("ca", "ChemicalSpecification")
    Remark = apps.get_model("ca", "ChemicalSpecificationRemark")
    AnalysisMethod = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    AnalysisInput = apps.get_model("ca", "ChemicalAnalysisInput")
    AnalysisRequest = apps.get_model("ca", "ChemicalAnalysisRequest")

    alum_ids = Chemical.objects.using(database).filter(
        Q(code__iexact="ALUM")
        | Q(name__icontains="aluminium sulphate")
        | Q(name__icontains="aluminium sulfate")
        | Q(name__icontains="aluminum sulphate")
        | Q(name__icontains="aluminum sulfate")
    ).values_list("pk", flat=True)
    specifications = list(
        Specification.objects.using(database)
        .filter(
            chemical_id__in=alum_ids,
            is_active=True,
            parameter_name__icontains="oxide",
            method__method=METHOD_NAME,
        )
        .order_by("pk")
    )
    if not specifications:
        return

    correct_method = next(
        (
            method
            for method in AnalysisMethod.objects.using(database).filter(method=METHOD_NAME).order_by("-version")
            if _correct_method(method)
        ),
        None,
    )
    if correct_method is None:
        previous = specifications[0].method
        version = (
            AnalysisMethod.objects.using(database)
            .filter(method=METHOD_NAME)
            .order_by("-version")
            .values_list("version", flat=True)
            .first()
            or 0
        ) + 1
        correct_method = AnalysisMethod.objects.using(database).create(
            method=METHOD_NAME,
            version=version,
            is_active=True,
            kebs_reference=METHOD_REFERENCE,
            formula=METHOD_FORMULA,
            inputs_structure=INPUTS,
            unit=METHOD_UNIT,
            rounding_precision=2,
            rounding_mode="HALF_UP",
            description=METHOD_DESCRIPTION,
            category="Chemical Analysis",
            tags=METHOD_TAGS,
            formula_hash=_formula_hash(version),
        )
        if previous:
            AnalysisMethod.objects.using(database).filter(pk=previous.pk).update(is_active=False)

    AnalysisMethod.objects.using(database).filter(method=METHOD_NAME, is_active=True).exclude(
        pk=correct_method.pk
    ).update(is_active=False)
    if not correct_method.is_active:
        AnalysisMethod.objects.using(database).filter(pk=correct_method.pk).update(is_active=True)
    _sync_input_rows(AnalysisInput, database, correct_method)

    target_specifications = {}
    for specification in specifications:
        if specification.method_id == correct_method.pk:
            target_specifications[(specification.chemical_id, specification.parameter_name)] = specification
            continue
        old_specification_id = specification.pk
        Specification.objects.using(database).filter(pk=old_specification_id).update(is_active=False)
        latest_version = (
            Specification.objects.using(database)
            .filter(chemical_id=specification.chemical_id, parameter_name=specification.parameter_name)
            .order_by("-version")
            .values_list("version", flat=True)
            .first()
            or specification.version
        )
        replacement = Specification.objects.using(database).create(
            chemical_id=specification.chemical_id,
            parameter_name=specification.parameter_name,
            unit=specification.unit,
            method_id=correct_method.pk,
            min_limit=specification.min_limit,
            max_limit=specification.max_limit,
            is_required=specification.is_required,
            is_active=True,
            requires_instrument=specification.requires_instrument,
            version=latest_version + 1,
        )
        prior_remarks = list(
            Remark.objects.using(database)
            .filter(specification_id=old_specification_id)
            .values("on_pass", "on_fail")
        )
        if prior_remarks:
            Remark.objects.using(database).bulk_create(
                [Remark(specification_id=replacement.pk, **remark) for remark in prior_remarks]
            )
        target_specifications[(specification.chemical_id, specification.parameter_name)] = replacement

    # Open requests retain a specification snapshot, so move only their
    # uncompleted alumina item onto the new version. Results already recorded
    # keep their original immutable method/specification snapshots.
    for request in AnalysisRequest.objects.using(database).filter(
        status__in=("PENDING", "IN_PROGRESS"),
        batch__chemical_id__in=alum_ids,
    ).only("pk", "specification_snapshot").iterator():
        snapshot = request.specification_snapshot or {}
        items = snapshot.get("items") if isinstance(snapshot, dict) else None
        if not isinstance(items, list):
            continue
        changed = False
        for item in items:
            target = target_specifications.get((item.get("chemical_id"), item.get("parameter_name")))
            if target is None:
                continue
            item.update(
                {
                    "specification_id": target.pk,
                    "version": target.version,
                    "method_id": str(correct_method.pk),
                    "method_name": correct_method.method,
                    "method_version": correct_method.version,
                    "method_reference": correct_method.kebs_reference,
                    "method_formula_hash": correct_method.formula_hash,
                    "method_inputs": INPUTS,
                    "method_unit": correct_method.unit,
                    "method_rounding_precision": correct_method.rounding_precision,
                    "method_rounding_mode": correct_method.rounding_mode,
                }
            )
            changed = True
        if changed:
            AnalysisRequest.objects.using(database).filter(pk=request.pk).update(
                specification_snapshot=snapshot
            )


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0053_configure_kemira_basicity_methods"),
    ]

    operations = [migrations.RunPython(configure_alumina_titres, migrations.RunPython.noop)]
