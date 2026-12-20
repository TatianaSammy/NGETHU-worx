# Generated manually to store structured 8-point Pass/Fail receiving checklist evaluations.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ca", "0051_configure_chemical_specific_ph_methods"),
    ]

    operations = [
        migrations.AddField(
            model_name="checklistforwatertreatmentchemicalanalysis",
            name="receiving_checks",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
