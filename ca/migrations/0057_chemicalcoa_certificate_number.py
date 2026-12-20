from django.db import migrations, models
def backfill_certificate_numbers(apps, schema_editor):
    ChemicalCoA = apps.get_model("ca", "ChemicalCoA")
    database = schema_editor.connection.alias

    # Keep identifiers on existing generated files consistent with their PDFs.
    for coa in ChemicalCoA.objects.using(database).only("pk").order_by("pk").iterator():
        ChemicalCoA.objects.using(database).filter(pk=coa.pk).update(
            certificate_number=f"COA-{coa.pk:06d}"
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ca", "0056_alter_chemicalbatch_package_type"),
    ]

    operations = [
        migrations.CreateModel(
            name="ChemicalCoACertificateSequence",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("year", models.PositiveSmallIntegerField(unique=True)),
                ("last_number", models.PositiveIntegerField(default=0)),
            ],
            options={
                "ordering": ["year"],
            },
        ),
        migrations.AddField(
            model_name="chemicalcoa",
            name="certificate_number",
            field=models.CharField(blank=True, max_length=50, null=True, unique=True),
        ),
        migrations.RunPython(backfill_certificate_numbers, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="chemicalcoa",
            name="certificate_number",
            field=models.CharField(blank=True, editable=False, max_length=50, unique=True),
        ),
    ]
