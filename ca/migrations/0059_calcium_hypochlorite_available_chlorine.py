import hashlib
import json
from decimal import Decimal

from django.db import migrations
from django.db.models import Max, Q


METHOD = {
    "name": "Available Chlorine in Calcium Hypochlorite Powder — Iodometric Thiosulphate Method",
    "reference": (
        "In-house calcium hypochlorite SOP supplied for this system; iodometric principle consistent with "
        "ASTM D2022 §§31–34 and EN 900:2014 §5.2.1"
    ),
    "formula": "V * N * 3.545 * dilution_volume_ml / (sample_mass_g * aliquot_volume_ml)",
    "unit": "% m/m as Cl₂",
    "precision": 2,
    "description": (
        "Determine available chlorine in calcium hypochlorite powder by iodometry: potassium iodide "
        "and dilute acetic acid liberate iodine, which is titrated with standardized sodium thiosulphate "
        "and starch endpoint. Formula: V × N × 3.545 / W, where W is the sample mass represented in "
        "the aliquot (sample mass × aliquot volume / dilution volume). The supplied working procedure "
        "uses approximately 10% v/v acetic acid but omits its volume; the approved local validated dose "
        "must be followed. The 65.00% minimum is configured as the available-chlorine acceptance limit."
    ),
    "tags": [
        "calcium_hypochlorite",
        "powder_chlorine",
        "available_chlorine",
        "calcium_hypochlorite_available_chlorine",
        "iodometric",
        "sodium_thiosulphate",
        "astm_d2022_principle",
        "en_900_2014_principle",
    ],
    "inputs": [
        {
            "name": "sample_mass_g",
            "label": "Calcium hypochlorite powder sample mass",
            "type": "decimal",
            "unit": "g",
            "required": True,
            "help_text": "Accurately weigh about 5.0 g and record the actual mass used.",
            "min_value": "0.1",
            "max_value": "100",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "dilution_volume_ml",
            "label": "Final dilution volume",
            "type": "decimal",
            "unit": "mL",
            "required": True,
            "help_text": "Transfer quantitatively to a 250 mL volumetric flask and make to the mark.",
            "min_value": "250",
            "max_value": "250",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "aliquot_volume_ml",
            "label": "Mixed sample aliquot",
            "type": "decimal",
            "unit": "mL",
            "required": True,
            "help_text": "Keep the preparation mixed and pipette the specified 25 mL aliquot.",
            "min_value": "25",
            "max_value": "25",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "acid_volume_ml",
            "label": "Approved dilute acetic acid volume used",
            "type": "decimal",
            "unit": "mL",
            "required": True,
            "help_text": "Record the measured amount of approximately 10% v/v acetic acid from the approved local SOP. The supplied procedure does not specify a volume; do not guess it.",
            "min_value": "0.01",
            "max_value": None,
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "V",
            "label": "Cumulative sodium thiosulphate titre (V)",
            "type": "decimal",
            "unit": "mL",
            "required": True,
            "help_text": "Record the cumulative titre, including burette refills. At 5.0 g / 250 mL / 25 mL and 0.1000 N, 65.00% corresponds to about 91.68 mL.",
            "min_value": "0.01",
            "max_value": "250",
            "uses_standardization": False,
            "standardization_value": "",
        },
        {
            "name": "N",
            "label": "Standardized sodium thiosulphate normality (N)",
            "type": "decimal",
            "unit": "N",
            "required": True,
            "help_text": "Select the current sodium thiosulphate standardization against iodine; use the recorded actual normality.",
            "min_value": "0.0001",
            "max_value": "1",
            "uses_standardization": True,
            "standardization_value": "actual_normality",
        },
    ],
}


def _method_hash(version):
    data = {
        "method": METHOD["name"],
        "reference": METHOD["reference"],
        "formula": METHOD["formula"],
        "inputs": METHOD["inputs"],
        "unit": METHOD["unit"],
        "precision": METHOD["precision"],
        "rounding_mode": "HALF_UP",
        "version": version,
    }
    serialized = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _upsert_method(apps, database):
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    AnalysisInput = apps.get_model("ca", "ChemicalAnalysisInput")
    current = Method.objects.using(database).filter(
        method=METHOD["name"], is_active=True
    ).order_by("-version", "-created_at").first()
    same = current and all((
        current.kebs_reference == METHOD["reference"],
        current.formula == METHOD["formula"],
        current.inputs_structure == METHOD["inputs"],
        current.unit == METHOD["unit"],
        current.rounding_precision == METHOD["precision"],
        current.rounding_mode == "HALF_UP",
        current.description == METHOD["description"],
        current.tags == METHOD["tags"],
    ))
    if same:
        method = current
    else:
        latest_version = Method.objects.using(database).filter(
            method=METHOD["name"]
        ).aggregate(value=Max("version"))["value"] or 0
        Method.objects.using(database).filter(
            method=METHOD["name"], is_active=True
        ).update(is_active=False)
        version = latest_version + 1
        method = Method.objects.using(database).create(
            method=METHOD["name"],
            kebs_reference=METHOD["reference"],
            formula=METHOD["formula"],
            inputs_structure=METHOD["inputs"],
            unit=METHOD["unit"],
            rounding_precision=METHOD["precision"],
            rounding_mode="HALF_UP",
            description=METHOD["description"],
            category="Water Treatment Chemical Analysis",
            tags=METHOD["tags"],
            formula_hash=_method_hash(version),
            version=version,
            is_active=True,
        )

    input_names = [item["name"] for item in METHOD["inputs"]]
    AnalysisInput.objects.using(database).filter(method_id=method.pk).exclude(
        name__in=input_names
    ).delete()
    for position, item in enumerate(METHOD["inputs"]):
        AnalysisInput.objects.using(database).update_or_create(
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
                "uses_standardization": bool(item.get("uses_standardization")),
                "standardization_value": item.get("standardization_value", ""),
                "position": position,
            },
        )
    return method


def _upsert_specification(apps, database, chemical, method, parameter_name):
    Specification = apps.get_model("ca", "ChemicalSpecification")
    Remark = apps.get_model("ca", "ChemicalSpecificationRemark")
    active = Specification.objects.using(database).filter(
        chemical_id=chemical.pk,
        parameter_name=parameter_name,
        is_active=True,
    ).order_by("-version", "-pk").first()
    expected = {
        "unit": "% m/m as Cl₂",
        "method_id": method.pk,
        "min_limit": Decimal("65.00"),
        "max_limit": None,
        "is_required": True,
        "is_active": True,
        "requires_instrument": False,
    }
    if active and all(getattr(active, field) == value for field, value in expected.items()):
        specification = active
    else:
        latest_version = Specification.objects.using(database).filter(
            chemical_id=chemical.pk,
            parameter_name=parameter_name,
        ).aggregate(value=Max("version"))["value"] or 0
        if active:
            Specification.objects.using(database).filter(pk=active.pk).update(is_active=False)
        specification = Specification.objects.using(database).create(
            chemical_id=chemical.pk,
            parameter_name=parameter_name,
            unit=expected["unit"],
            method_id=method.pk,
            min_limit=expected["min_limit"],
            max_limit=None,
            is_required=True,
            is_active=True,
            requires_instrument=False,
            version=latest_version + 1,
        )
    Remark.objects.using(database).update_or_create(
        specification_id=specification.pk,
        defaults={
            "on_pass": (
                "PASS: available chlorine as Cl₂ is at least 65.00% m/m. "
                "Apply the calcium hypochlorite iodometric SOP and report the standardized titrant normality."
            ),
            "on_fail": (
                "FAIL: available chlorine as Cl₂ is below 65.00% m/m. "
                "Review sampling, sample mixing, KI addition, validated dilute-acid dose, endpoint, and standardization."
            ),
        },
    )
    return specification


def configure_calcium_hypochlorite(apps, schema_editor):
    database = schema_editor.connection.alias
    Chemical = apps.get_model("ca", "Chemical")
    Specification = apps.get_model("ca", "ChemicalSpecification")
    method = _upsert_method(apps, database)
    chemicals = Chemical.objects.using(database).filter(
        Q(name__icontains="calcium hypochlorite")
        | Q(name__icontains="powder chlorine")
        | Q(name__icontains="powdered chlorine")
        | Q(name__icontains="chlorine powder")
    ).order_by("pk")

    for chemical in chemicals:
        active_matches = list(
            Specification.objects.using(database).filter(
                chemical_id=chemical.pk,
                is_active=True,
            ).order_by("pk")
        )
        active_matches = [
            item for item in active_matches
            if "available chlorine" in item.parameter_name.casefold()
        ]
        if active_matches:
            parameter_name = active_matches[0].parameter_name
            duplicate_ids = [item.pk for item in active_matches[1:]]
            if duplicate_ids:
                Specification.objects.using(database).filter(pk__in=duplicate_ids).update(is_active=False)
        else:
            historical = Specification.objects.using(database).filter(
                chemical_id=chemical.pk,
                parameter_name__icontains="available chlorine",
            ).order_by("-version", "-pk").first()
            parameter_name = historical.parameter_name if historical else "Available Chlorine as Cl₂"

        _upsert_specification(apps, database, chemical, method, parameter_name)


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0058_lime_assay_methods_and_unrated_results"),
        ("analysis_methods", "0003_chemical_method_rounding_mode"),
    ]

    operations = [
        migrations.RunPython(configure_calcium_hypochlorite, migrations.RunPython.noop),
    ]
