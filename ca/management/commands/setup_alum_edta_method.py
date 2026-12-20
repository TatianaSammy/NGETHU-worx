from django.core.management.base import BaseCommand
from django.db import transaction

from analysis_methods.models import ChemicalAnalysisMethod
from ca.models import Chemical, ChemicalAnalysisInput, ChemicalSpecification
from t.models import TreatmentPlant


KS85_METHOD_NAME = "Complexometric Titration (EDTA Method)"
KS85_REFERENCE = "KS 85:2007 (Clause B.2.5 / B.2.6)"
KS85_FORMULA = "((10.2 * (20 - V)) / E) * (N1 / 0.1)"
KS85_UNIT = "% m/m"
KS85_DESCRIPTION = (
    "Determination of total aluminium oxide (Al2O3) content in Aluminium Sulphate "
    "per KS 85:2007 (B.2.5 Procedure & B.2.6 Calculation). Dissolve 10 g or 20 g of "
    "Al2(SO4)3 in distilled water, make up to 1 L, pipette 50 mL into a 250 mL flask, "
    "add 20 mL EDTA, 15 mL ammonium acetate, and 2.5 mL NH4Cl/NH3 buffer, heat to "
    "60 C, cool to room temperature, add 1-2 drops eriochrome indicator (blue), and "
    "titrate excess EDTA with ZnCl2 solution to the reddish-purple endpoint. Repeat the titration "
    "three times on representative aliquots and use the arithmetic mean ZnCl2 volume in the calculation "
    "(1 mL EDTA = 5.1 mg Al2O3)."
)
KS85_INPUTS_STRUCTURE = [
    {
        "name": "V1",
        "label": "Zinc chloride titre 1 (v₁)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": (
            "First replicate: zinc chloride volume used to titrate excess EDTA to the reddish-purple endpoint."
        ),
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
        "help_text": (
            "Mass in grams of Al2(SO4)3 sample weighed (10 g or 20 g per Clause B.2.5)."
        ),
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


class Command(BaseCommand):
    help = (
        "Update ChemicalAnalysisMethod (KS 85:2007 EDTA method for Aluminium Sulphate), "
        "sync ChemicalAnalysisInput fields, and ensure ChemicalSpecification links."
    )

    @transaction.atomic
    def handle(self, *args, **options):
        method = (
            ChemicalAnalysisMethod.objects.filter(
                method=KS85_METHOD_NAME,
                is_active=True,
            )
            .order_by("-version")
            .first()
        )
        if method is None:
            method = ChemicalAnalysisMethod(method=KS85_METHOD_NAME)

        method.kebs_reference = KS85_REFERENCE
        method.formula = KS85_FORMULA
        method.inputs_structure = KS85_INPUTS_STRUCTURE
        method.unit = KS85_UNIT
        method.rounding_precision = 2
        method.rounding_mode = "HALF_UP"
        method.category = "Chemical Analysis"
        method.tags = [
            "aluminium-sulphate",
            "alum",
            "al2o3",
            "edta",
            "titration",
            "ks-85-2007",
        ]
        method.description = KS85_DESCRIPTION
        method.is_active = True
        method.save()

        inputs_count = ChemicalAnalysisInput.objects.filter(method=method).count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Active method: {method.method} v{method.version} ({method.pk}) "
                f"with {inputs_count} ChemicalAnalysisInput rows."
            )
        )

        # Existing versions can have stale related input rows (for example a
        # single V field), so keep them aligned with this formula definition.
        for position, definition in enumerate(KS85_INPUTS_STRUCTURE):
            ChemicalAnalysisInput.objects.update_or_create(
                method=method,
                name=definition["name"],
                defaults={
                    "label": definition["label"],
                    "input_type": definition.get("type", "decimal"),
                    "unit": definition.get("unit", ""),
                    "help_text": definition.get("help_text", ""),
                    "required": definition.get("required", True),
                    "min_value": definition.get("min_value"),
                    "max_value": definition.get("max_value"),
                    "uses_standardization": definition.get("uses_standardization", False),
                    "standardization_value": definition.get("standardization_value", ""),
                    "position": position,
                },
            )
        configured_names = [item["name"] for item in KS85_INPUTS_STRUCTURE]
        ChemicalAnalysisInput.objects.filter(method=method).exclude(name__in=configured_names).delete()

        # Ensure N1 input has uses_standardization=True in the DB
        n1_input = ChemicalAnalysisInput.objects.filter(method=method, name="N1").first()
        if n1_input and (
            not n1_input.uses_standardization
            or n1_input.label != KS85_INPUTS_STRUCTURE[-1]["label"]
            or n1_input.standardization_value != "standard_normality"
            or n1_input.help_text != KS85_INPUTS_STRUCTURE[-1]["help_text"]
        ):
            n1_input.uses_standardization = True
            n1_input.label = KS85_INPUTS_STRUCTURE[-1]["label"]
            n1_input.standardization_value = "standard_normality"
            n1_input.help_text = KS85_INPUTS_STRUCTURE[-1]["help_text"]
            n1_input.save(update_fields=["label", "uses_standardization", "standardization_value", "help_text"])
            self.stdout.write(self.style.SUCCESS("Updated N1 to use the EDTA reference normality"))

        chemical = Chemical.objects.filter(name__iexact="Aluminium Sulphate").first()
        if chemical is None:
            self.stdout.write(self.style.WARNING("Chemical 'Aluminium Sulphate' not found; skipping specs."))
            return

        param_name = "Total Aluminium Oxide (Al2O3)"
        spec = ChemicalSpecification.objects.filter(
            chemical=chemical,
            parameter_name=param_name,
            is_active=True,
        ).first()
        if spec is None:
            spec = ChemicalSpecification.objects.create(
                chemical=chemical,
                parameter_name=param_name,
                unit=KS85_UNIT,
                method=method,
                is_required=True,
                is_active=True,
            )
            self.stdout.write(f"Created global spec: {spec}")
        elif spec.method_id != method.pk or spec.unit != KS85_UNIT:
            spec.method = method
            spec.unit = KS85_UNIT
            spec.save()
            self.stdout.write(f"Updated global spec: {spec}")
