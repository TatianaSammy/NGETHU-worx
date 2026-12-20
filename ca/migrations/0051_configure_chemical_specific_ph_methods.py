# Generated manually to configure chemical-specific potentiometric pH methods.

import hashlib
import json

from django.db import migrations
from django.db.models import Max, Q
from django.utils import timezone


PH_INPUTS = [
    {
        "name": "pH_reading",
        "label": "Stabilized pH meter reading",
        "unit": "pH",
        "help_text": (
            "Record the stabilized reading from a calibrated pH meter after completing "
            "the chemical-specific sample preparation procedure."
        ),
        "required": True,
        "type": "decimal",
        "min_value": "0",
        "max_value": "14",
        "uses_standardization": False,
        "standardization_value": "",
    }
]

PH_METHODS = {
    "alum": {
        "method": "Potentiometric Determination of pH - Aluminium Sulphate (1% w/v)",
        "reference": "KS 05-459 / KEBS Aluminium Sulphate Specification (1% w/v aqueous solution)",
        "formula": "pH_reading",
        "inputs": PH_INPUTS,
        "unit": "pH",
        "precision": 2,
        "tags": ["aluminium_sulphate", "alum", "ph", "potentiometric", "1pct_wv"],
        "description": (
            "Potentiometric determination of pH on a 1% w/v aqueous solution of solid or "
            "granular Aluminium Sulphate (1.00 g in 100 mL CO2-free deionized water at "
            "25 °C ± 2 °C) using a calibrated two-point pH meter."
        ),
    },
    "pac": {
        "method": "Potentiometric Determination of pH - PAC (1% v/v)",
        "reference": "KS 1924:2007 Polyaluminium Chloride Specification (1% v/v aqueous dilution)",
        "formula": "pH_reading",
        "inputs": PH_INPUTS,
        "unit": "pH",
        "precision": 2,
        "tags": ["pac", "polyaluminium_chloride", "ph", "potentiometric", "1pct_vv"],
        "description": (
            "Potentiometric determination of pH on a 1% v/v aqueous dilution of liquid "
            "Polyaluminium Chloride (1.0 mL sample diluted to 100 mL with deionized water) "
            "using a calibrated two-point pH meter."
        ),
    },
}


def _formula_hash(method_name, reference, formula, inputs, unit, precision, rounding_mode, version):
    raw = json.dumps(
        {
            "method": method_name,
            "reference": reference,
            "formula": formula,
            "inputs": inputs,
            "unit": unit,
            "precision": precision,
            "rounding_mode": rounding_mode,
            "version": version,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _configure_method(apps, database, definition):
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    Input = apps.get_model("ca", "ChemicalAnalysisInput")
    method = Method.objects.using(database).filter(
        method=definition["method"],
        is_active=True,
    ).order_by("-version").first()
    if method is None:
        latest_version = Method.objects.using(database).filter(
            method=definition["method"],
        ).aggregate(value=Max("version"))["value"] or 0
        version = latest_version + 1
        rounding_mode = "HALF_UP"
    else:
        version = method.version
        rounding_mode = method.rounding_mode

    structure = [dict(item) for item in definition["inputs"]]
    formula_hash = _formula_hash(
        definition["method"],
        definition["reference"],
        definition["formula"],
        structure,
        definition["unit"],
        definition["precision"],
        rounding_mode,
        version,
    )
    if method is None:
        method = Method.objects.using(database).create(
            method=definition["method"],
            kebs_reference=definition["reference"],
            formula=definition["formula"],
            inputs_structure=structure,
            unit=definition["unit"],
            rounding_precision=definition["precision"],
            rounding_mode=rounding_mode,
            description=definition["description"],
            category="Chemical Analysis",
            tags=definition["tags"],
            formula_hash=formula_hash,
            version=version,
            is_active=True,
        )
    else:
        Method.objects.using(database).filter(pk=method.pk).update(
            kebs_reference=definition["reference"],
            formula=definition["formula"],
            inputs_structure=structure,
            unit=definition["unit"],
            rounding_precision=definition["precision"],
            rounding_mode=rounding_mode,
            description=definition["description"],
            category="Chemical Analysis",
            tags=definition["tags"],
            formula_hash=formula_hash,
            updated_at=timezone.now(),
        )

    names = [item["name"] for item in structure]
    Input.objects.using(database).filter(method_id=method.pk).exclude(name__in=names).delete()
    for position, item in enumerate(structure):
        Input.objects.using(database).update_or_create(
            method_id=method.pk,
            name=item["name"],
            defaults={
                "label": item["label"],
                "input_type": item.get("type", "decimal"),
                "unit": item.get("unit", ""),
                "help_text": item.get("help_text", ""),
                "required": item.get("required", True),
                "min_value": item.get("min_value"),
                "max_value": item.get("max_value"),
                "choices": [],
                "uses_standardization": False,
                "standardization_value": "",
                "position": position,
            },
        )
    return method


def _is_ph_spec_name(name):
    tokens = set(
        "".join(ch if ch.isalnum() else " " for ch in str(name or "").casefold()).split()
    )
    return "ph" in tokens


def configure_chemical_specific_ph_methods(apps, schema_editor):
    database = schema_editor.connection.alias
    Chemical = apps.get_model("ca", "Chemical")
    Specification = apps.get_model("ca", "ChemicalSpecification")

    alum_method = _configure_method(apps, database, PH_METHODS["alum"])
    pac_method = _configure_method(apps, database, PH_METHODS["pac"])

    alum_ids = set(
        Chemical.objects.using(database).filter(
            Q(code__iexact="ALUM")
            | Q(name__icontains="aluminium sulphate")
            | Q(name__icontains="aluminium sulfate")
            | Q(name__icontains="aluminum sulphate")
            | Q(name__icontains="aluminum sulfate")
        ).values_list("pk", flat=True)
    )
    pac_ids = set(
        Chemical.objects.using(database).filter(
            Q(name__icontains="polyaluminium chloride")
            | Q(name__icontains="polyaluminum chloride")
        ).values_list("pk", flat=True)
    )

    for spec in Specification.objects.using(database).filter(is_active=True):
        if not _is_ph_spec_name(spec.parameter_name):
            continue
        if spec.chemical_id in alum_ids:
            Specification.objects.using(database).filter(pk=spec.pk).update(
                method_id=alum_method.pk,
                unit="pH",
                requires_instrument=True,
            )
        elif spec.chemical_id in pac_ids:
            Specification.objects.using(database).filter(pk=spec.pk).update(
                method_id=pac_method.pk,
                unit="pH",
                requires_instrument=True,
            )


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0050_chemicalinspectionreportvote_attachment"),
    ]

    operations = [
        migrations.RunPython(
            configure_chemical_specific_ph_methods,
            migrations.RunPython.noop,
        ),
    ]
