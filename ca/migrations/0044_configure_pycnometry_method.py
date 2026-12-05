import hashlib
import json

from django.db import migrations
from django.utils import timezone


METHOD_NAME = "Pycnometry"
FORMULA = "((C - A) * rho_liquid) / (((B - A) - (D - C)) * rho_water)"
METHOD_UNIT = "dimensionless"
DESCRIPTION = (
    "Determine the specific gravity of a representative aluminium sulphate crystal "
    "or lump using a liquid pycnometer and an approved nonaqueous displacement "
    "liquid. Aluminium sulphate is soluble in water, so do not use water as the "
    "displacement liquid. The approved liquid must be confirmed not to dissolve "
    "or react with the sample. Weigh the clean, dry pycnometer, the pycnometer "
    "filled with liquid, the pycnometer with sample, and the pycnometer with "
    "sample and liquid at the same test temperature. Record the liquid density "
    "and reference-water density at the temperatures required by the approved "
    "laboratory procedure. Keep the sample's exterior dry; do not oven-dry or "
    "change its hydration state unless the approved procedure requires it."
)
INPUTS = [
    {
        "name": "A",
        "label": "Mass of empty, dry pycnometer (A)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Weigh the clean, dry pycnometer before adding sample or displacement liquid.",
    },
    {
        "name": "B",
        "label": "Mass of pycnometer filled with displacement liquid (B)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Fill to the calibration mark with only the approved displacement liquid confirmed not to dissolve or react with the sample. Do not use water.",
    },
    {
        "name": "C",
        "label": "Mass of pycnometer with sample (C)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Add a representative sample with a dry exterior. Do not oven-dry it or change its hydration state unless the approved procedure requires it.",
    },
    {
        "name": "D",
        "label": "Mass of pycnometer, sample and displacement liquid (D)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Remove entrapped air, fill to the calibration mark with the approved displacement liquid, and weigh at the same test temperature.",
    },
    {
        "name": "liquid_name",
        "label": "Approved displacement liquid",
        "type": "text",
        "required": True,
        "help_text": "Record the nonaqueous liquid specified by the approved laboratory procedure and confirmed suitable for this aluminium sulphate sample.",
    },
    {
        "name": "rho_liquid",
        "label": "Displacement liquid density (ρL)",
        "type": "decimal",
        "unit": "g/mL",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Enter the density of the approved displacement liquid at the pycnometer test temperature.",
    },
    {
        "name": "rho_water",
        "label": "Reference water density (ρW)",
        "type": "decimal",
        "unit": "g/mL",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Enter water density at the reference temperature specified by the approved method. Water is a calculation reference, not the displacement liquid.",
    },
]


def _formula_hash(method, formula, inputs, unit, precision, rounding_mode):
    raw = json.dumps(
        {
            "method": method.method,
            "reference": method.kebs_reference,
            "formula": formula,
            "inputs": inputs,
            "unit": unit,
            "precision": precision,
            "rounding_mode": rounding_mode,
            "version": method.version,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def configure_pycnometry(apps, schema_editor):
    database = schema_editor.connection.alias
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    Input = apps.get_model("ca", "ChemicalAnalysisInput")
    Specification = apps.get_model("ca", "ChemicalSpecification")

    for method in Method.objects.using(database).filter(
        method__iexact=METHOD_NAME,
        is_active=True,
    ).iterator():
        structure = [dict(item) for item in INPUTS]
        formula_hash = _formula_hash(
            method,
            FORMULA,
            structure,
            METHOD_UNIT,
            3,
            method.rounding_mode,
        )
        Method.objects.using(database).filter(pk=method.pk).update(
            formula=FORMULA,
            inputs_structure=structure,
            unit=METHOD_UNIT,
            rounding_precision=3,
            description=DESCRIPTION,
            formula_hash=formula_hash,
            updated_at=timezone.now(),
        )

        input_names = [definition["name"] for definition in INPUTS]
        Input.objects.using(database).filter(method_id=method.pk).exclude(
            name__in=input_names
        ).delete()
        for position, definition in enumerate(INPUTS):
            Input.objects.using(database).update_or_create(
                method_id=method.pk,
                name=definition["name"],
                defaults={
                    "label": definition["label"],
                    "input_type": definition["type"],
                    "unit": definition.get("unit", ""),
                    "help_text": definition["help_text"],
                    "required": definition["required"],
                    "min_value": definition.get("min_value"),
                    "max_value": definition.get("max_value"),
                    "choices": [],
                    "uses_standardization": False,
                    "standardization_value": "",
                    "position": position,
                },
            )

        # Specific gravity is a ratio. Preserve numeric limits until the
        # product-specific approved range is confirmed.
        Specification.objects.using(database).filter(
            method_id=method.pk,
            is_active=True,
            parameter_name__icontains="specific gravity",
        ).update(unit=METHOD_UNIT)


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0043_standardization_reference_input"),
        ("analysis_methods", "0003_chemical_method_rounding_mode"),
    ]

    operations = [
        migrations.RunPython(
            configure_pycnometry,
            migrations.RunPython.noop,
        ),
    ]
