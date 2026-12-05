from django.db import migrations


def seed_zinc_chloride_reference(apps, schema_editor):
    Category = apps.get_model("inventory", "Category")
    LaboratoryReagent = apps.get_model("inventory", "LaboratoryReagent")

    category, _ = Category.objects.get_or_create(
        name="Standard Solutions",
        defaults={"description": "Prepared and reference solutions used in laboratory analysis."},
    )
    existing = LaboratoryReagent.objects.filter(rname__iexact="Zinc Chloride").first()
    if existing is None:
        LaboratoryReagent.objects.create(
            rname="Zinc Chloride",
            category=category,
            quantity=0,
            normality=None,
            purpose="Reference solution for EDTA reagent standardization in aluminium sulphate analysis.",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0003_add_reagent_fields"),
        ("standardization", "0003_drop_legacy_columns_unconditionally"),
    ]

    operations = [
        migrations.RunPython(seed_zinc_chloride_reference, migrations.RunPython.noop),
    ]
