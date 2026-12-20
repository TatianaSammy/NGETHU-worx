from django.core.validators import FileExtensionValidator
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ca", "0049_remove_chemicalcustodyevent_actor_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="chemicalinspectionreportvote",
            name="attachment",
            field=models.FileField(
                blank=True,
                null=True,
                upload_to="chemical_batch_inspections/report_vote_evidence/%Y/%m/",
                validators=[FileExtensionValidator(("pdf", "png", "jpg", "jpeg"))],
            ),
        ),
    ]
