from django.db import migrations


OLD_PURPOSE = (
    "Reference solution for EDTA reagent standardization in aluminium sulphate analysis."
)
NEW_PURPOSE = (
    "Titrant for aluminium sulphate analysis; standardized against the EDTA reference standard."
)


def mark_zinc_chloride_titrant(apps, schema_editor):
    LaboratoryReagent = apps.get_model("inventory", "LaboratoryReagent")
    database = schema_editor.connection.alias
    LaboratoryReagent.objects.using(database).filter(
        rname__iexact="Zinc Chloride",
        purpose=OLD_PURPOSE,
    ).update(purpose=NEW_PURPOSE)


def restore_seeded_purpose(apps, schema_editor):
    LaboratoryReagent = apps.get_model("inventory", "LaboratoryReagent")
    database = schema_editor.connection.alias
    LaboratoryReagent.objects.using(database).filter(
        rname__iexact="Zinc Chloride",
        purpose=NEW_PURPOSE,
    ).update(purpose=OLD_PURPOSE)


class Migration(migrations.Migration):
    dependencies = [
        ("standardization", "0004_seed_zinc_chloride_reference"),
    ]

    operations = [
        migrations.RunPython(mark_zinc_chloride_titrant, restore_seeded_purpose),
    ]
