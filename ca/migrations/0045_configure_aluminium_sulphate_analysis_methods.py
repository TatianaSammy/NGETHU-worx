import hashlib
import json

from django.db import migrations
from django.utils import timezone


PH_INPUTS = [
    {
        "name": "pH_reading",
        "label": "Stabilized pH meter reading",
        "type": "decimal",
        "unit": "pH",
        "required": True,
        "min_value": "0",
        "max_value": "14",
        "help_text": (
            "Record the stabilized reading from a calibrated pH meter after preparing "
            "the sample according to the laboratory's approved procedure."
        ),
    },
]

BASICITY_INPUTS = [
    {
        "name": "basicity_result",
        "label": "Calculated basicity as free Al₂O₃",
        "type": "decimal",
        "unit": "% m/m",
        "required": True,
        "min_value": "0",
        "max_value": "100",
        "help_text": (
            "Enter the final free-alumina percentage calculated using the laboratory's "
            "approved KS 85 procedure. The system records this result and evaluates "
            "the configured limits; it does not recalculate the titration."
        ),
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


def _configure_method(Method, Input, database, method, *, formula, inputs, unit, precision, description):
    structure = [dict(item) for item in inputs]
    Input.objects.using(database).filter(method_id=method.pk).exclude(
        name__in=[item["name"] for item in structure]
    ).delete()

    for position, definition in enumerate(structure):
        Input.objects.using(database).update_or_create(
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
                "choices": [],
                "uses_standardization": False,
                "standardization_value": "",
                "position": position,
            },
        )

    precision = precision if precision is not None else method.rounding_precision
    formula_hash = _formula_hash(
        method,
        formula,
        structure,
        unit,
        precision,
        method.rounding_mode,
    )
    Method.objects.using(database).filter(pk=method.pk).update(
        formula=formula,
        inputs_structure=structure,
        unit=unit,
        rounding_precision=precision,
        description=description,
        formula_hash=formula_hash,
        updated_at=timezone.now(),
    )


def configure_aluminium_sulphate_methods(apps, schema_editor):
    database = schema_editor.connection.alias
    Chemical = apps.get_model("ca", "Chemical")
    Specification = apps.get_model("ca", "ChemicalSpecification")
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    Input = apps.get_model("ca", "ChemicalAnalysisInput")

    chemical = Chemical.objects.using(database).filter(name__iexact="Aluminium Sulphate").first()
    if chemical is None:
        return

    specifications = Specification.objects.using(database).filter(
        chemical_id=chemical.pk,
        is_active=True,
    ).select_related("method")

    for specification in specifications:
        parameter = (specification.parameter_name or "").casefold()
        method = specification.method
        if method is None:
            continue

        if "ph" == parameter.strip():
            _configure_method(
                Method,
                Input,
                database,
                method,
                formula="pH_reading",
                inputs=PH_INPUTS,
                unit="pH",
                precision=2,
                description=(
                    "Direct potentiometric measurement of the Aluminium Sulphate sample. "
                    "Use a calibrated pH meter and the laboratory-approved sample preparation "
                    "procedure; record the stabilized meter reading."
                ),
            )
            if specification.unit != "pH":
                Specification.objects.using(database).filter(pk=specification.pk).update(unit="pH")

        elif parameter == "basicity":
            _configure_method(
                Method,
                Input,
                database,
                method,
                formula="basicity_result",
                inputs=BASICITY_INPUTS,
                unit="% m/m",
                precision=2,
                description=(
                    "Capture the laboratory-calculated basicity as free Al₂O₃ using the "
                    "approved KS 85 procedure. The recorded value is checked against the "
                    "configured specification limits; the titration calculation is not "
                    "encoded in this method."
                ),
            )
            if specification.unit != "% m/m":
                Specification.objects.using(database).filter(pk=specification.pk).update(unit="% m/m")

        elif "aluminium oxide" in parameter or "al2o3" in parameter or "al₂o₃" in parameter:
            if method.unit and specification.unit != method.unit:
                Specification.objects.using(database).filter(pk=specification.pk).update(unit=method.unit)


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0044_configure_pycnometry_method"),
    ]

    operations = [
        migrations.RunPython(
            configure_aluminium_sulphate_methods,
            migrations.RunPython.noop,
        ),
    ]
