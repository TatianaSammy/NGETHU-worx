import hashlib
import json

from django.db import migrations
from django.db.models import Max
from django.utils import timezone


ALUMINA_FORMULA = (
    "(((V1 * C1 - V2 * C2) * 26.98 * 200 * 100) / (m * V0 * 1000)) "
    "* (101.96 / (2 * 26.98))"
)
ALUMINA_INPUTS = [
    {
        "name": "V1",
        "label": "EDTA volume added (V₁)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Volume of EDTA added to the PAC sample before backtitration.",
    },
    {
        "name": "C1",
        "label": "EDTA concentration (C₁)",
        "type": "decimal",
        "unit": "mol/L",
        "required": True,
        "uses_standardization": True,
        "standardization_value": "standard_normality",
        "min_value": "0.0001",
        "help_text": (
            "Known EDTA reference concentration. A linked EDTA/Zinc Sulphate "
            "standardization record supplies the reference value."
        ),
    },
    {
        "name": "V2",
        "label": "Zinc Sulphate volume used (V₂)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Volume of standardized Zinc Sulphate titrant used for the EDTA backtitration.",
    },
    {
        "name": "C2",
        "label": "Zinc Sulphate concentration (C₂)",
        "type": "decimal",
        "unit": "mol/L",
        "required": True,
        "uses_standardization": True,
        "standardization_value": "actual_normality",
        "min_value": "0.0001",
        "help_text": (
            "Calculated concentration of Zinc Sulphate titrant. A linked EDTA/Zinc "
            "Sulphate standardization record supplies the titrant value."
        ),
    },
    {
        "name": "V0",
        "label": "PAC solution aliquot (V₀)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Volume of the prepared 200 mL sample solution aliquot used for this titration.",
    },
    {
        "name": "m",
        "label": "PAC sample mass (m)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Mass of liquid PAC sample weighed, recorded in grams.",
    },
]

SPECIFIC_GRAVITY_FORMULA = "(C - A) / (B - A)"
SPECIFIC_GRAVITY_INPUTS = [
    {
        "name": "A",
        "label": "Mass of clean, dry pycnometer (A)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Weigh the clean, dry pycnometer before adding liquid.",
    },
    {
        "name": "B",
        "label": "Pycnometer filled with reference water (B)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": "Mass of the pycnometer filled to its mark with reference water.",
    },
    {
        "name": "C",
        "label": "Pycnometer filled with PAC sample (C)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "help_text": (
            "Mass of the pycnometer filled to the same mark with liquid PAC. "
            "Measure water and PAC at the same approved test temperature and remove bubbles."
        ),
    },
]

BASICITY_INPUTS = [
    {
        "name": "basicity_result",
        "label": "Calculated PAC basicity",
        "type": "decimal",
        "unit": "%",
        "required": True,
        "min_value": "0",
        "max_value": "100",
        "help_text": (
            "Enter the final basicity percentage determined using the laboratory's "
            "approved PAC method. This method records the calculated result and "
            "checks the specification; it does not recalculate the titration."
        ),
    },
]


METHODS = [
    {
        "method": "Complexometric Backtitration (EDTA Method) - PAC",
        "reference": "KAM-AL-01 Rev. 06, section 9.1, formula A",
        "formula": ALUMINA_FORMULA,
        "inputs": ALUMINA_INPUTS,
        "unit": "% m/m",
        "precision": 2,
        "tags": ["pac", "polyaluminium-chloride", "al2o3", "edta", "zinc-sulphate", "backtitration"],
        "description": (
            "Liquid Polyaluminium Chloride alumina assay by complexometric EDTA "
            "backtitration. Apply formula A from KAM-AL-01 Rev. 06, with Zinc "
            "Sulphate as titrant and EDTA as the reference. The supplied expression "
            "returns elemental Al percent using 26.98 g/mol. This method applies "
            "the stoichiometric conversion 101.96/(2*26.98) so the result is "
            "reported as mass percent Al2O3. C1 and C2 use the paired standardization "
            "record's numeric concentrations for the 1:1 EDTA/Zinc Sulphate reaction. "
            "The formula assumes the prepared solution is made to 200 mL."
        ),
    },
    {
        "method": "Liquid PAC Pycnometer Specific Gravity",
        "reference": "KS 1924:2007 (PAC product specification); approved laboratory procedure",
        "formula": SPECIFIC_GRAVITY_FORMULA,
        "inputs": SPECIFIC_GRAVITY_INPUTS,
        "unit": "dimensionless",
        "precision": 3,
        "tags": ["pac", "polyaluminium-chloride", "liquid", "specific-gravity", "pycnometer"],
        "description": (
            "Determine liquid PAC relative density with a pycnometer by comparing "
            "equal-volume masses of sample and reference water at the same test "
            "temperature. Unlike the solid aluminium-sulphate setup, this method "
            "does not use a displacement liquid."
        ),
    },
    {
        "method": "PAC Basicity by Approved Titrimetric Procedure",
        "reference": "KS 1924:2007 (PAC product specification); approved laboratory procedure",
        "formula": "basicity_result",
        "inputs": BASICITY_INPUTS,
        "unit": "%",
        "precision": 2,
        "tags": ["pac", "polyaluminium-chloride", "basicity", "titration"],
        "description": (
            "Record the PAC basicity result calculated by the approved laboratory "
            "titrimetric procedure. The procedure's titration calculation is not "
            "encoded here; the system records the result and applies the product limit."
        ),
    },
]

SPECIFICATIONS = [
    {
        "parameter_name": "Aluminium Oxide (Al₂O₃) Concentration",
        "method": "Complexometric Backtitration (EDTA Method) - PAC",
        "unit": "% m/m",
        "minimum": "17.0",
        "maximum": None,
    },
    {
        "parameter_name": "Basicity",
        "method": "PAC Basicity by Approved Titrimetric Procedure",
        "unit": "%",
        "minimum": "35.01",
        "maximum": None,
    },
    {
        "parameter_name": "Specific Gravity",
        "method": "Liquid PAC Pycnometer Specific Gravity",
        "unit": "dimensionless",
        "minimum": "1.35",
        "maximum": "1.40",
    },
]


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
                "uses_standardization": bool(item.get("uses_standardization", False)),
                "standardization_value": item.get("standardization_value", ""),
                "position": position,
            },
        )
    return method


def _ensure_specification(Specification, database, chemical_id, definition, method):
    current = Specification.objects.using(database).filter(
        chemical_id=chemical_id,
        parameter_name=definition["parameter_name"],
        is_active=True,
    ).order_by("-version").first()
    defaults = {
        "unit": definition["unit"],
        "method_id": method.pk,
        "min_limit": definition["minimum"],
        "max_limit": definition["maximum"],
        "is_required": True,
        "is_active": True,
    }
    if current is not None:
        Specification.objects.using(database).filter(pk=current.pk).update(**defaults)
        return

    version = (Specification.objects.using(database).filter(
        chemical_id=chemical_id,
        parameter_name=definition["parameter_name"],
    ).aggregate(value=Max("version"))["value"] or 0) + 1
    Specification.objects.using(database).create(
        chemical_id=chemical_id,
        parameter_name=definition["parameter_name"],
        version=version,
        **defaults,
    )


def configure_pac_methods(apps, schema_editor):
    database = schema_editor.connection.alias
    Chemical = apps.get_model("ca", "Chemical")
    Specification = apps.get_model("ca", "ChemicalSpecification")
    Category = apps.get_model("inventory", "Category")
    Reagent = apps.get_model("inventory", "LaboratoryReagent")

    category, _ = Category.objects.using(database).get_or_create(
        name="Standard Solutions",
        defaults={"description": "Prepared and reference solutions used in laboratory analysis."},
    )
    if not Reagent.objects.using(database).filter(
        rname__in=("Zinc Sulphate", "Zinc Sulfate", "ZnSO4"),
    ).exists():
        Reagent.objects.using(database).create(
            rname="Zinc Sulphate",
            category_id=category.pk,
            quantity=0,
            normality=None,
            purpose=(
                "Titrant for liquid Polyaluminium Chloride EDTA backtitration; "
                "standardized against the EDTA reference."
            ),
        )
    if not Reagent.objects.using(database).filter(rname__iexact="EDTA").exists():
        Reagent.objects.using(database).create(
            rname="EDTA",
            category_id=category.pk,
            quantity=0,
            normality=None,
            purpose="Reference solution for Zinc Sulphate standardization in PAC analysis.",
        )

    pac_chemicals = list(
        Chemical.objects.using(database).filter(name__icontains="Polyaluminium Chloride").order_by("pk")
    )
    if not pac_chemicals:
        return

    methods = {
        definition["method"]: _configure_method(apps, database, definition)
        for definition in METHODS
    }
    for chemical in pac_chemicals:
        for definition in SPECIFICATIONS:
            _ensure_specification(
                Specification,
                database,
                chemical.pk,
                definition,
                methods[definition["method"]],
            )


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0045_configure_aluminium_sulphate_analysis_methods"),
        ("standardization", "0005_mark_zinc_chloride_as_titrant"),
    ]

    operations = [
        migrations.RunPython(configure_pac_methods, migrations.RunPython.noop),
    ]
