from django.db import migrations
from django.db.models import Q


def retire_aluminium_sulphate_specific_gravity(apps, schema_editor):
    Chemical = apps.get_model("ca", "Chemical")
    Specification = apps.get_model("ca", "ChemicalSpecification")
    database = schema_editor.connection.alias

    aluminium_sulphate_ids = Chemical.objects.using(database).filter(
        Q(code__iexact="ALUM")
        | Q(name__icontains="aluminium sulphate")
        | Q(name__icontains="aluminum sulphate")
        | Q(name__icontains="aluminium sulfate")
        | Q(name__icontains="aluminum sulfate")
    ).values_list("pk", flat=True)

    Specification.objects.using(database).filter(
        chemical_id__in=aluminium_sulphate_ids,
        is_active=True,
        parameter_name__icontains="specific gravity",
    ).update(is_active=False, is_required=False)


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0046_configure_pac_liquid_methods"),
    ]

    operations = [
        migrations.RunPython(
            retire_aluminium_sulphate_specific_gravity,
            migrations.RunPython.noop,
        ),
    ]
