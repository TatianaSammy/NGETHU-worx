from django.db import migrations, models


def consolidate_company_profiles(apps, schema_editor):
    CompanyInfo = apps.get_model("CompanyInfo", "CompanyInfo")
    RegionalInfo = apps.get_model("CompanyInfo", "RegionalInfo")
    database = schema_editor.connection.alias
    companies = CompanyInfo.objects.using(database).order_by("pk")
    canonical = companies.first()

    if canonical is None:
        return

    merge_fields = (
        "name",
        "slug",
        "address",
        "location",
        "phone_number",
        "email",
        "telephone",
        "motto",
        "logo",
        "favicon",
        "coordinates",
    )
    changed_fields = set()

    for duplicate in companies.exclude(pk=canonical.pk):
        # Keep every region attached to the surviving company before removing
        # a duplicate, since the foreign key cascades on company deletion.
        RegionalInfo.objects.using(database).filter(company_id=duplicate.pk).update(
            company_id=canonical.pk
        )

        for field_name in merge_fields:
            current_value = getattr(canonical, field_name, None)
            duplicate_value = getattr(duplicate, field_name, None)
            if not current_value and duplicate_value:
                setattr(canonical, field_name, duplicate_value)
                changed_fields.add(field_name)

        duplicate.delete(using=database)

    if changed_fields:
        # Delete the source rows first so copying their unique slug or email
        # cannot collide with the values still stored on those duplicates.
        canonical.save(using=database, update_fields=list(changed_fields))

    CompanyInfo.objects.using(database).filter(pk=canonical.pk).update(singleton_key=1)


class Migration(migrations.Migration):

    dependencies = [
        ("CompanyInfo", "0002_companyinfo_email"),
    ]

    operations = [
        migrations.AddField(
            model_name="companyinfo",
            name="singleton_key",
            field=models.PositiveSmallIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.RunPython(consolidate_company_profiles, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="companyinfo",
            name="singleton_key",
            field=models.PositiveSmallIntegerField(default=1, editable=False, unique=True),
        ),
        migrations.AddConstraint(
            model_name="companyinfo",
            constraint=models.CheckConstraint(
                condition=models.Q(("singleton_key", 1)),
                name="companyinfo_singleton_key_one",
            ),
        ),
        migrations.AlterModelOptions(
            name="companyinfo",
            options={
                "ordering": ["name"],
                "verbose_name": "Company information",
                "verbose_name_plural": "Company information",
            },
        ),
    ]
