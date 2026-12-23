import hashlib
import json

from django.db import migrations, models
from django.db.models import Max, Q
from django.utils import timezone


def _input(name, label, unit, help_text, *, minimum=None, maximum=None, standardization_value=""):
    item = {
        "name": name,
        "label": label,
        "type": "decimal",
        "unit": unit,
        "required": True,
        "help_text": help_text,
        "min_value": minimum,
        "max_value": maximum,
        "uses_standardization": bool(standardization_value),
        "standardization_value": standardization_value,
    }
    return item


METHODS = [
    {
        "key": "quicklime_iodine",
        "name": "Available Lime as CaO in Quicklime — Iodine Method",
        "reference": "KS 03-221:1983, A2 and A3.2 (routine iodine method; ignited basis)",
        "formula": "56.08 * (V1 - V2) * M / (m * ((m_loi - m_loss) / m_loi))",
        "unit": "% m/m",
        "inputs": [
            _input("m", "Quicklime mass for available-lime assay", "g", "Weigh about 1 g into a glass-stoppered conical flask.", minimum="0.0001", maximum="100"),
            _input("m_loi", "Initial quicklime mass for loss-on-ignition correction", "g", "Weigh about 1 g to the nearest milligram into a tared lidded platinum crucible.", minimum="0.0001", maximum="100"),
            _input("m_loss", "Loss in mass on ignition", "g", "Record initial mass minus final constant mass after 900–1000 °C ignition.", minimum="0", maximum="100"),
            _input("iodine_volume_ml", "Standard iodine volume added", "mL", "Record the excess standard iodine volume (about 5 mL); use exactly this volume in the blank.", minimum="0.01", maximum="500"),
            _input("V1", "Sodium thiosulphate blank titre (V₁)", "mL", "Blank titre using exactly the same iodine volume and preparation as the sample.", minimum="0", maximum="500"),
            _input("V2", "Sodium thiosulphate sample titre (V₂)", "mL", "Titre of excess iodine in a 25 mL aliquot of the prepared sample solution.", minimum="0", maximum="500"),
            _input("M", "Standardized sodium thiosulphate molarity (M)", "mol/L", "Populated from the selected sodium thiosulphate standardization against standard iodine; use the actual titrant concentration.", minimum="0.0001", maximum="100", standardization_value="actual_normality"),
        ],
        "description": (
            "Routine available-lime determination for quicklime by the KS 03-221:1983 iodine method. "
            "The result is reported on the ignited basis: the analytical sample mass is corrected by "
            "(m₀ − loss on ignition) / m₀. Use freshly standardized 0.1 M sodium thiosulphate and "
            "1 M iodine freshly standardized against it; use carbon-dioxide-free distilled water. "
            "A matching blank uses the same iodine volume as the sample. This method source does not "
            "state grade acceptance limits, so a value without configured limits is reported as Not rated."
        ),
        "tags": ["lime", "quicklime", "quicklime_iodine", "available_lime", "iodometric", "ks_03_221_1983", "report_without_acceptance_limits"],
        "precision": 2,
    },
    {
        "key": "quicklime_sugar",
        "name": "Available Lime as CaO in Quicklime — Sugar Method (Dispute)",
        "reference": "KS 03-221:1983, A2 and A3.3 (sugar method for disputes; ignited basis)",
        "formula": "28.04 * (A - B) * M / (m * ((m_loi - m_loss) / m_loi))",
        "unit": "% m/m",
        "inputs": [
            _input("m", "Quicklime mass for sugar extraction", "g", "Weigh about 1 g finely powdered sample into a 500 mL volumetric flask.", minimum="0.0001", maximum="100"),
            _input("m_loi", "Initial quicklime mass for loss-on-ignition correction", "g", "Weigh about 1 g to the nearest milligram into a tared lidded platinum crucible.", minimum="0.0001", maximum="100"),
            _input("m_loss", "Loss in mass on ignition", "g", "Record initial mass minus final constant mass after 900–1000 °C ignition.", minimum="0", maximum="100"),
            _input("A", "Sodium hydroxide blank titre (A)", "mL", "Blank: 50 mL sugar solution plus 50 mL standard 0.1 M HCl.", minimum="0", maximum="500"),
            _input("B", "Sodium hydroxide sample titre (B)", "mL", "Titrate 50 mL filtrate after adding 50 mL standard 0.1 M HCl, using phenolphthalein.", minimum="0", maximum="500"),
            _input("M", "Standardized sodium hydroxide molarity (M)", "mol/L", "Populated from the selected sodium hydroxide standardization record.", minimum="0.0001", maximum="100", standardization_value="actual_normality"),
        ],
        "description": (
            "Dispute-resolution alternative to the routine iodine method in KS 03-221:1983. "
            "Use about 1 g finely powdered sample, minimum rectified spirit, approximately 400 mL "
            "15% m/v sugar solution in carbon-dioxide-free water, shake for 3 hours, dilute to 500 mL, "
            "coarse dry-filter and discard the first 25 mL. Titrate a 50 mL filtrate aliquot after "
            "adding 50 mL 0.1 M HCl against standardized 0.1 M NaOH with phenolphthalein; use the "
            "specified sugar/HCl blank. Apply the quicklime ignited-basis correction."
        ),
        "tags": ["lime", "quicklime", "quicklime_sugar", "available_lime", "dispute_method", "ks_03_221_1983", "report_without_acceptance_limits"],
        "precision": 2,
    },
    {
        "key": "quicklime_silica_insoluble",
        "name": "Silica and Acid-Insoluble Matter in Quicklime (Ignited Basis)",
        "reference": "KS 03-221:1983, A2 and A6 (quicklime result on ignited basis)",
        "formula": "m1 * 100 / (m2 * ((m_loi - m_loss) / m_loi))",
        "unit": "% m/m",
        "inputs": [
            _input("m_loi", "Initial quicklime mass for loss-on-ignition correction", "g", "Weigh about 1 g to the nearest milligram into a tared lidded platinum crucible.", minimum="0.0001", maximum="100"),
            _input("m_loss", "Loss in mass on ignition", "g", "Record the initial mass minus final constant mass after the 900–1000 °C heating sequence.", minimum="0", maximum="100"),
            _input("m2", "Original quicklime sample mass for silica digestion (m₂)", "g", "Accurately weigh 1.000 g of a separate quicklime portion before digestion.", minimum="0.0001", maximum="100"),
            _input("m1", "Silica and acid-insoluble residue mass (m₁)", "g", "Record the constant ignited residue mass after heating at 1000 ± 50 °C.", minimum="0", maximum="100"),
        ],
        "description": (
            "Determine silica and acid-insoluble matter under KS 03-221:1983 A6. Digest 1.000 g lime "
            "with 50 mL water and 10–15 mL concentrated HCl; boil for 15 minutes, filter and wash "
            "until chloride-free. Ignite the residue to 1000 ± 50 °C for about 15 minutes and repeat "
            "to constant mass. Report quicklime on the ignited basis using the A2 factor "
            "(m₀ − loss on ignition) / m₀. No product acceptance range is stated in the supplied method."
        ),
        "tags": ["lime", "quicklime", "quicklime_silica_insoluble", "silica", "acid_insoluble", "ks_03_221_1983", "report_without_acceptance_limits"],
        "precision": 2,
    },
    {
        "key": "hydrated_lime_iodine",
        "name": "Available Lime as Ca(OH)₂ in Hydrated Lime — Iodine Method",
        "reference": "KS 03-221:1983, A4.2 (routine iodine method)",
        "formula": "37.04 * (75 * N1 - V * N2) / m",
        "unit": "% m/m",
        "inputs": [
            _input("m", "Hydrated lime sample mass", "g", "Accurately weigh 0.10–0.20 g to the nearest 0.01 g.", minimum="0.10", maximum="0.20"),
            _input("V", "Sodium thiosulphate titre (V)", "mL", "Titre the excess iodine with standardized 0.1 N sodium thiosulphate.", minimum="0", maximum="500"),
            _input("N1", "Standard iodine normality (N₁)", "N", "Populated from the selected standardization record's known iodine reference normality.", minimum="0.0001", maximum="100", standardization_value="standard_normality"),
            _input("N2", "Sodium thiosulphate normality (N₂)", "N", "Populated from the selected sodium thiosulphate standardization's actual normality.", minimum="0.0001", maximum="100", standardization_value="actual_normality"),
        ],
        "description": (
            "Routine determination of available lime as Ca(OH)₂ in hydrated lime under KS 03-221:1983. "
            "Accurately weigh 0.10–0.20 g, add about 80 mL boiling water, shake for 30 minutes until "
            "hydration is complete and cool. Add 75 mL known excess standardized iodine; stir until "
            "the lime dissolves, allow about 10 minutes for reaction, then titrate excess iodine with "
            "standard 0.1 N sodium thiosulphate. The method source does not state grade acceptance limits."
        ),
        "tags": ["lime", "hydrated_lime", "hydrated_lime_iodine", "available_lime", "iodometric", "ks_03_221_1983", "report_without_acceptance_limits"],
        "precision": 2,
    },
    {
        "key": "hydrated_lime_sugar",
        "name": "Available Lime as Ca(OH)₂ in Hydrated Lime — Sugar Method (Dispute)",
        "reference": "KS 03-221:1983, A4.3 (sugar method for disputes)",
        "formula": "37.04 * (A - B) * M / m",
        "unit": "% m/m",
        "inputs": [
            _input("m", "Hydrated lime sample mass", "g", "Weigh about 1 g finely powdered sample into a 500 mL volumetric flask.", minimum="0.0001", maximum="100"),
            _input("A", "Sodium hydroxide blank titre (A)", "mL", "Blank: 50 mL sugar solution plus 50 mL standard 0.1 M HCl.", minimum="0", maximum="500"),
            _input("B", "Sodium hydroxide sample titre (B)", "mL", "Titrate 50 mL filtrate after adding 50 mL standard 0.1 M HCl, using phenolphthalein.", minimum="0", maximum="500"),
            _input("M", "Standardized sodium hydroxide molarity (M)", "mol/L", "Populated from the selected sodium hydroxide standardization record.", minimum="0.0001", maximum="100", standardization_value="actual_normality"),
        ],
        "description": (
            "Dispute-resolution alternative to the routine iodine method in KS 03-221:1983. "
            "Use the sugar extraction procedure: wet about 1 g finely powdered sample with minimal "
            "rectified spirit, shake with about 400 mL 15% m/v sugar solution for 3 hours, dilute to "
            "500 mL, coarse dry-filter and discard the first 25 mL. Titrate a 50 mL aliquot after "
            "adding 50 mL 0.1 M HCl against standardized 0.1 M NaOH; run the specified blank."
        ),
        "tags": ["lime", "hydrated_lime", "hydrated_lime_sugar", "available_lime", "dispute_method", "ks_03_221_1983", "report_without_acceptance_limits"],
        "precision": 2,
    },
    {
        "key": "hydrated_lime_volatile",
        "name": "Volatile Matter in Hydrated Lime at 105 °C",
        "reference": "KS 03-221:1983, A5",
        "formula": "(m1 - m2) * 100 / m1",
        "unit": "% m/m",
        "inputs": [
            _input("m1", "Initial hydrated lime sample mass (m₁)", "g", "Weigh about 1 g finely powdered sample to the nearest 0.01 g in a 30 mL platinum or silica dish.", minimum="0.0001", maximum="100"),
            _input("m2", "Hydrated lime mass after drying (m₂)", "g", "Dry at 105 ± 2 °C to constant mass, cool in a desiccator and weigh.", minimum="0", maximum="100"),
        ],
        "description": (
            "Determine volatile matter in hydrated lime at 105 °C under KS 03-221:1983. "
            "Weigh about 1 g finely powdered sample to 0.01 g in a 30 mL platinum or silica dish; "
            "dry at 105 ± 2 °C to constant mass. Calculate (m₁ − m₂) × 100 / m₁."
        ),
        "tags": ["lime", "hydrated_lime", "hydrated_lime_volatile", "volatile_matter", "ks_03_221_1983", "report_without_acceptance_limits"],
        "precision": 2,
    },
    {
        "key": "lime_silica_insoluble",
        "name": "Silica and Acid-Insoluble Matter in Lime",
        "reference": "KS 03-221:1983, A6",
        "formula": "m1 * 100 / m2",
        "unit": "% m/m",
        "inputs": [
            _input("m1", "Silica and acid-insoluble residue mass (m₁)", "g", "Record constant ignited residue mass after 1000 ± 50 °C and desiccator cooling.", minimum="0", maximum="100"),
            _input("m2", "Original lime sample mass (m₂)", "g", "Accurately weigh 1.000 g lime before digestion.", minimum="0.0001", maximum="100"),
        ],
        "description": (
            "Determine silica and acid-insoluble matter under KS 03-221:1983. Digest 1.000 g lime "
            "with 50 mL water and 10–15 mL concentrated HCl; boil for 15 minutes, filter and wash "
            "until chloride-free. Ignite residue slowly to 1000 ± 50 °C for about 15 minutes, cool "
            "in a desiccator, and repeat to constant mass. Calculate residue mass × 100 / sample mass."
        ),
        "tags": ["lime", "hydrated_lime", "lime_silica_insoluble", "silica", "acid_insoluble", "ks_03_221_1983", "report_without_acceptance_limits"],
        "precision": 2,
    },
]

SPECS = {
    "quicklime": [
        ("Available Lime as CaO (Ignited Basis)", "quicklime_iodine", True,
         "Routine iodine method. The KS test method supplies calculation and procedure but no grade acceptance range. Results without an approved range are reported as Not rated.",
         "Use the ignited-basis correction (m₀ − loss on ignition) / m₀; verify matching blank/sample iodine volume and standardized thiosulphate.",
         "Check sample handling, blank equivalence, standardization, and ignition correction; have the chemist review the result."),
        ("Available Lime as CaO (Sugar Method — Dispute)", "quicklime_sugar", False,
         "Optional dispute-resolution method. The KS test method supplies the calculation and procedure but no grade acceptance range.",
         "Sugar method is reserved for dispute resolution; report its result separately from the routine iodine method.",
         "Check blank preparation, standardization, extraction time, and ignited-basis correction; document the dispute review."),
        ("Silica and Acid-Insoluble Matter in Quicklime (Ignited Basis)", "quicklime_silica_insoluble", True,
         "The KS method supplies the residue calculation but no product acceptance range. Quicklime results are corrected to the ignited basis.",
         "Confirm the 20-minute initial ignition, subsequent 5-minute cycles to constant mass, chloride-free washing, and 1000 ± 50 °C residue ignition.",
         "Check the loss-on-ignition correction, digestion, washing, ignition, and constant-mass records; have the chemist review the result."),
    ],
    "hydrated_lime": [
        ("Available Lime as Ca(OH)₂", "hydrated_lime_iodine", True,
         "Routine iodine method. The KS test method supplies calculation and procedure but no grade acceptance range. Results without an approved range are reported as Not rated.",
         "Verify the 30-minute hydration, 75 mL iodine addition, approximately 10-minute reaction time, and linked iodine/thiosulphate normalities.",
         "Check hydration, iodine excess, endpoint, standardization, and the recorded titre; have the chemist review the result."),
        ("Available Lime as Ca(OH)₂ (Sugar Method — Dispute)", "hydrated_lime_sugar", False,
         "Optional dispute-resolution method. The KS test method supplies the calculation and procedure but no grade acceptance range.",
         "Sugar method is reserved for dispute resolution; report its result separately from the routine iodine method.",
         "Check blank preparation, standardization, and the three-hour extraction; document the dispute review."),
        ("Volatile Matter at 105 °C", "hydrated_lime_volatile", True,
         "Dry at 105 ± 2 °C to constant mass. The KS test method does not state a product acceptance limit for this result.",
         "Confirm constant-mass drying at 105 ± 2 °C and desiccator cooling before weighing m₂.",
         "Repeat the constant-mass check and inspect weighing/dish records; have the chemist review the result."),
        ("Silica and Acid-Insoluble Matter", "lime_silica_insoluble", True,
         "Digest, wash chloride-free, ignite to constant mass at 1000 ± 50 °C, and report the residue percentage. The KS method does not state a product acceptance limit.",
         "Confirm chloride-free washing, 1000 ± 50 °C ignition, desiccator cooling, and constant residue mass.",
         "Check digestion, washing, ignition, and constant-mass records; have the chemist review the result."),
    ],
}


def _hash_method(definition, version):
    payload = {
        "method": definition["name"],
        "reference": definition["reference"],
        "formula": definition["formula"],
        "inputs": definition["inputs"],
        "unit": definition["unit"],
        "precision": definition["precision"],
        "rounding_mode": "HALF_UP",
        "version": version,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _upsert_method(apps, database, definition):
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    AnalysisInput = apps.get_model("ca", "ChemicalAnalysisInput")
    current = Method.objects.using(database).filter(
        method=definition["name"], is_active=True
    ).order_by("-version", "-created_at").first()
    if current and (
        current.kebs_reference == definition["reference"]
        and current.formula == definition["formula"]
        and current.inputs_structure == definition["inputs"]
        and current.unit == definition["unit"]
        and current.rounding_precision == definition["precision"]
        and current.description == definition["description"]
        and current.tags == definition["tags"]
    ):
        method = current
    else:
        latest_version = Method.objects.using(database).filter(
            method=definition["name"]
        ).aggregate(value=Max("version"))["value"] or 0
        Method.objects.using(database).filter(
            method=definition["name"], is_active=True
        ).update(is_active=False, updated_at=timezone.now())
        version = latest_version + 1
        method = Method.objects.using(database).create(
            method=definition["name"],
            kebs_reference=definition["reference"],
            formula=definition["formula"],
            inputs_structure=definition["inputs"],
            unit=definition["unit"],
            rounding_precision=definition["precision"],
            rounding_mode="HALF_UP",
            description=definition["description"],
            category="Lime Chemical Analysis",
            tags=definition["tags"],
            formula_hash=_hash_method(definition, version),
            version=version,
            is_active=True,
        )

    input_names = [item["name"] for item in definition["inputs"]]
    AnalysisInput.objects.using(database).filter(method_id=method.pk).exclude(name__in=input_names).delete()
    for position, item in enumerate(definition["inputs"]):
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


def _upsert_specification(apps, database, chemical, parameter_name, method, required, remark_text, on_pass, on_fail):
    Specification = apps.get_model("ca", "ChemicalSpecification")
    Remark = apps.get_model("ca", "ChemicalSpecificationRemark")
    active = Specification.objects.using(database).filter(
        chemical_id=chemical.pk,
        parameter_name=parameter_name,
        is_active=True,
    ).order_by("-version", "-pk").first()
    expected = {
        "unit": "% m/m",
        "method_id": method.pk,
        "min_limit": None,
        "max_limit": None,
        "is_required": required,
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
            unit="% m/m",
            method_id=method.pk,
            min_limit=None,
            max_limit=None,
            is_required=required,
            is_active=True,
            requires_instrument=False,
            version=latest_version + 1,
        )
    Remark.objects.using(database).update_or_create(
        specification_id=specification.pk,
        defaults={
            "on_pass": f"{remark_text} {on_pass}".strip(),
            "on_fail": f"{remark_text} {on_fail}".strip(),
        },
    )
    return specification


def configure_lime_assays(apps, schema_editor):
    database = schema_editor.connection.alias
    Chemical = apps.get_model("ca", "Chemical")
    methods = {
        item["key"]: _upsert_method(apps, database, item)
        for item in METHODS
    }
    lime_chemicals = {
        "quicklime": Chemical.objects.using(database).filter(
            Q(name__icontains="quick lime") | Q(name__icontains="quicklime") | Q(name__icontains="calcium oxide")
        ).order_by("pk").first(),
        "hydrated_lime": Chemical.objects.using(database).filter(
            Q(name__icontains="hydrated lime") | Q(name__icontains="slaked lime") | Q(name__icontains="calcium hydroxide")
        ).order_by("pk").first(),
    }
    for chemical_key, chemical in lime_chemicals.items():
        if chemical is None:
            continue
        for parameter_name, method_key, required, remark_text, on_pass, on_fail in SPECS[chemical_key]:
            _upsert_specification(
                apps,
                database,
                chemical,
                parameter_name,
                methods[method_key],
                required,
                remark_text,
                on_pass,
                on_fail,
            )


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0057_chemicalcoa_certificate_number"),
        ("analysis_methods", "0003_chemical_method_rounding_mode"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="batchtestresult",
            name="ca_result_status_valid",
        ),
        migrations.AddConstraint(
            model_name="batchtestresult",
            constraint=models.CheckConstraint(
                condition=Q(status__isnull=True) | Q(status__in=["PASS", "FAIL", "NA", "NOT_RATED"]),
                name="ca_result_status_valid",
            ),
        ),
        migrations.AlterField(
            model_name="batchtestresult",
            name="status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("PASS", "Pass"),
                    ("FAIL", "Fail"),
                    ("NA", "Not Applicable"),
                    ("NOT_RATED", "Not rated"),
                ],
                db_index=True,
                max_length=10,
                null=True,
            ),
        ),
        migrations.RunPython(configure_lime_assays, migrations.RunPython.noop),
    ]
