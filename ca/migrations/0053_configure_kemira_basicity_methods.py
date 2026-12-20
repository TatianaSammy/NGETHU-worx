# Generated manually to configure Kemira PAC and Aluminium Sulphate Basicity methods.

import hashlib
import json

from django.db import migrations
from django.db.models import Q
from django.utils import timezone


KEMIRA_FORMULA = (
    "((((2 * V2 * C2) - (V1 * C1)) / (m * ((al2o3_percent * 20) / 101.96))) "
    "- ((6 * ((silicon_percent * 10) / 28.0855)) / ((al2o3_percent * 20) / 101.96))) * (100 / 3)"
)

LEGACY_PAC_BASICITY_METHOD = "PAC Basicity by Approved Titrimetric Procedure"
PAC_BASICITY_METHOD_NAME = "Acid-Digestion KF Back-Titration - PAC Basicity (Kemira)"
ALUM_BASICITY_METHOD_NAME = "Acid-Digestion KF Back-Titration - Aluminium Sulphate Basicity"


def _basicity_inputs(sample_desc: str) -> list[dict]:
    return [
        {
            "name": "m",
            "label": "Sample weight (m)",
            "unit": "g",
            "help_text": sample_desc,
            "required": True,
            "type": "decimal",
            "min_value": "0.0001",
            "max_value": "100",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "V2",
            "label": "Volume of H₂SO₄ added (V₂)",
            "unit": "mL",
            "help_text": "Volume of 0.25 M H₂SO₄ added prior to the 3-minute heating step (standard 20.00 mL).",
            "required": True,
            "type": "decimal",
            "min_value": "0.0001",
            "max_value": "500",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "C2",
            "label": "Molarity of H₂SO₄ (C₂)",
            "unit": "mol/L",
            "help_text": "Molar concentration of H₂SO₄ solution in mol/L (standard 0.25 M = 0.50 N).",
            "required": True,
            "type": "decimal",
            "min_value": "0.0001",
            "max_value": "20",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "V1",
            "label": "Volume of NaOH titrant (V₁)",
            "unit": "mL",
            "help_text": "NaOH back-titration volume after plastic-beaker transfer, 40 mL KF masking, and phenolphthalein indicator.",
            "required": True,
            "type": "decimal",
            "min_value": "0",
            "max_value": "500",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "C1",
            "label": "Molarity of NaOH titrant (C₁)",
            "unit": "mol/L",
            "help_text": "Populated from the selected Sodium Hydroxide standardization record (1 N NaOH = 1 mol/L).",
            "required": True,
            "type": "decimal",
            "min_value": "0.0001",
            "max_value": "20",
            "uses_standardization": True,
            "standardization_value": "actual_normality",
        },
        {
            "name": "al2o3_percent",
            "label": "Aluminium oxide concentration (% Al₂O₃)",
            "unit": "% m/m",
            "help_text": "Auto-linked from the batch Al₂O₃ determination when available (% Al = % Al₂O₃ / 1.8895; z = mol Al/kg).",
            "required": True,
            "type": "decimal",
            "min_value": "0.01",
            "max_value": "100",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "silicon_percent",
            "label": "Silicon / silicone correction (% Si)",
            "unit": "% m/m",
            "help_text": "Optional silicone/silica interference correction (y = %Si × 10 / 28.0855). Leave 0.00 when negligible per Kemira notes.",
            "required": True,
            "type": "decimal",
            "min_value": "0",
            "max_value": "100",
            "uses_standardization": False,
            "standardization_value": "",
        },
    ]


BASICITY_METHODS = {
    "pac": {
        "method": PAC_BASICITY_METHOD_NAME,
        "legacy_names": [LEGACY_PAC_BASICITY_METHOD],
        "reference": "Kemira PAC Basicity Method (Acid Digestion + KF Masking); KS 1924:2007",
        "unit": "%",
        "precision": 2,
        "description": (
            "Acid-digestion back-titration with potassium fluoride (KF) masking for liquid Polyaluminium Chloride (PAC). "
            "2.00 g PAC is heated for 3 min with 20 mL DI water and 20 mL 0.25 M H₂SO₄ (no rinsing), cooled to room temperature, "
            "transferred to a plastic beaker with 40 mL KF + phenolphthalein, and back-titrated against standardized NaOH."
        ),
        "tags": ["pac", "polyaluminium_chloride", "basicity", "kemira_pac", "kf_masking"],
        "inputs": _basicity_inputs(
            "Accurate mass of liquid PAC measured into the 100 mL measuring cylinder (standard 2.00 g)."
        ),
    },
    "alum": {
        "method": ALUM_BASICITY_METHOD_NAME,
        "legacy_names": [],
        "reference": "KS 05-459 / Kemira Acid-Digestion KF Back-Titration (Solid Alum Stones/Crystals/Pellets)",
        "unit": "% m/m",
        "precision": 2,
        "description": (
            "Acid-digestion back-titration with potassium fluoride (KF) masking for solid Aluminium Sulphate (stones, crystals, pellets). "
            "Pulverize sample cleanly, weigh 2.00 g, dissolve and heat 3 min with 20 mL DI water + 20 mL 0.25 M H₂SO₄ (no rinsing), "
            "cool and transfer to a plastic beaker with 40 mL KF + phenolphthalein, then back-titrate against standardized NaOH."
        ),
        "tags": ["aluminium_sulphate", "alum", "solid_alum", "basicity", "kf_masking"],
        "inputs": _basicity_inputs(
            "Accurate mass of pulverized Aluminium Sulphate stones, crystals, or pellets (standard 2.00 g)."
        ),
    },
}


def _compute_formula_hash(method_name, kebs_reference, formula, inputs_structure, unit, precision, rounding_mode, version):
    payload = json.dumps(
        {
            "method": method_name or "",
            "kebs_reference": kebs_reference or "",
            "formula": formula or "",
            "inputs_structure": inputs_structure or [],
            "unit": unit or "",
            "rounding_precision": precision,
            "rounding_mode": rounding_mode or "HALF_UP",
            "version": version,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _upsert_basicity_method(apps, database, definition):
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    Input = apps.get_model("ca", "ChemicalAnalysisInput")
    candidate_names = [definition["method"], *definition.get("legacy_names", [])]
    method = (
        Method.objects.using(database)
        .filter(method__in=candidate_names, is_active=True)
        .order_by("pk")
        .first()
        or Method.objects.using(database).filter(method__in=candidate_names).order_by("-version", "pk").first()
    )
    structure = definition["inputs"]
    version = method.version if method is not None else 1
    rounding_mode = method.rounding_mode if method is not None else "HALF_UP"
    formula_hash = _compute_formula_hash(
        definition["method"],
        definition["reference"],
        KEMIRA_FORMULA,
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
            formula=KEMIRA_FORMULA,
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
            method=definition["method"],
            kebs_reference=definition["reference"],
            formula=KEMIRA_FORMULA,
            inputs_structure=structure,
            unit=definition["unit"],
            rounding_precision=definition["precision"],
            rounding_mode=rounding_mode,
            description=definition["description"],
            category="Chemical Analysis",
            tags=definition["tags"],
            formula_hash=formula_hash,
            is_active=True,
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
                "uses_standardization": bool(item.get("uses_standardization", False)),
                "standardization_value": str(item.get("standardization_value") or ""),
                "position": position,
            },
        )
    return method


def configure_kemira_basicity_methods(apps, schema_editor):
    database = schema_editor.connection.alias
    Chemical = apps.get_model("ca", "Chemical")
    Specification = apps.get_model("ca", "ChemicalSpecification")

    pac_method = _upsert_basicity_method(apps, database, BASICITY_METHODS["pac"])
    alum_method = _upsert_basicity_method(apps, database, BASICITY_METHODS["alum"])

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

    for spec in Specification.objects.using(database).filter(is_active=True, parameter_name__icontains="basicity"):
        if spec.chemical_id in pac_ids:
            Specification.objects.using(database).filter(pk=spec.pk).update(
                method_id=pac_method.pk,
                unit="%",
            )
        elif spec.chemical_id in alum_ids:
            Specification.objects.using(database).filter(pk=spec.pk).update(
                method_id=alum_method.pk,
                unit="% m/m",
            )


class Migration(migrations.Migration):

    dependencies = [
        ("ca", "0052_checklist_receiving_checks"),
    ]

    operations = [
        migrations.RunPython(
            configure_kemira_basicity_methods,
            migrations.RunPython.noop,
        ),
    ]
