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
    "titrate excess EDTA with ZnCl2 solution to reddish purple end point "
    "(1 mL EDTA = 5.1 mg Al2O3)."
)
KS85_INPUTS_STRUCTURE = [
    {
        "name": "V",
        "label": "Volume of Zinc Chloride Solution (V)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": (
            "Volume in mL of zinc chloride solution used to titrate excess EDTA "
            "(blue to reddish purple end point)."
        ),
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
