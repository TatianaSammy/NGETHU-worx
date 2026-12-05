from django.db import migrations, models


METHOD_NAME = "Complexometric Titration (EDTA Method)"
INPUT_NAME = "N1"
NEW_LABEL = "Known normality of EDTA reference standard (N1)"
NEW_HELP = (
    "Known normality of the EDTA reference standard used to standardize Zinc Chloride. "
    "The compatible Standardization record supplies this reference value."
)
OLD_LABEL = "Normality of EDTA (N1)"
OLD_HELP = (
    "Normality of EDTA determined by standardization against ZnCl2 "
    "(N1*V1 = N2*V2, Clause B.2.4.6; nominally 0.1 N)."
)


def update_reference_input(apps, schema_editor):
    database = schema_editor.connection.alias
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    AnalysisInput = apps.get_model("ca", "ChemicalAnalysisInput")

    for method in Method.objects.using(database).filter(method=METHOD_NAME).iterator():
        structure = method.inputs_structure
        changed = False
        if isinstance(structure, list):
            updated = []
            for item in structure:
                if isinstance(item, dict) and item.get("name") == INPUT_NAME:
                    item = {
                        **item,
                        "label": NEW_LABEL,
                        "help_text": NEW_HELP,
                        "uses_standardization": True,
                        "standardization_value": "standard_normality",
                    }
                    changed = True
                updated.append(item)
            structure = updated
        elif isinstance(structure, dict) and INPUT_NAME in structure:
            item = structure[INPUT_NAME]
            if isinstance(item, dict):
                structure[INPUT_NAME] = {
                    **item,
                    "label": NEW_LABEL,
                    "help_text": NEW_HELP,
                    "uses_standardization": True,
                    "standardization_value": "standard_normality",
                }
                changed = True
        if changed:
            Method.objects.using(database).filter(pk=method.pk).update(inputs_structure=structure)

        AnalysisInput.objects.using(database).filter(method_id=method.pk, name=INPUT_NAME).update(
            label=NEW_LABEL,
            help_text=NEW_HELP,
            uses_standardization=True,
            standardization_value="standard_normality",
        )


def restore_titrant_normality_input(apps, schema_editor):
    database = schema_editor.connection.alias
    Method = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    AnalysisInput = apps.get_model("ca", "ChemicalAnalysisInput")

    for method in Method.objects.using(database).filter(method=METHOD_NAME).iterator():
        structure = method.inputs_structure
        changed = False
        if isinstance(structure, list):
            updated = []
            for item in structure:
                if isinstance(item, dict) and item.get("name") == INPUT_NAME:
                    item = {
                        **item,
                        "label": OLD_LABEL,
                        "help_text": OLD_HELP,
                        "uses_standardization": True,
                    }
                    item.pop("standardization_value", None)
                    changed = True
                updated.append(item)
            structure = updated
        elif isinstance(structure, dict) and INPUT_NAME in structure:
            item = structure[INPUT_NAME]
            if isinstance(item, dict):
                item.update({"label": OLD_LABEL, "help_text": OLD_HELP, "uses_standardization": True})
                item.pop("standardization_value", None)
                changed = True
        if changed:
            Method.objects.using(database).filter(pk=method.pk).update(inputs_structure=structure)

        AnalysisInput.objects.using(database).filter(method_id=method.pk, name=INPUT_NAME).update(
            label=OLD_LABEL,
            help_text=OLD_HELP,
            uses_standardization=True,
            standardization_value="",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0042_remove_spec_treatment_plant"),
        ("standardization", "0004_seed_zinc_chloride_reference"),
    ]

    operations = [
        migrations.AddField(
            model_name="chemicalanalysisinput",
            name="standardization_value",
            field=models.CharField(
                blank=True,
                choices=[
                    ("actual_normality", "Calculated titrant normality"),
                    ("standard_normality", "Known reference normality"),
                ],
                default="",
                help_text="Choose whether this input uses the calculated titrant normality or the known reference normality.",
                max_length=32,
            ),
        ),
        migrations.RunPython(update_reference_input, restore_titrant_normality_input),
    ]
