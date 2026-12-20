from django.db import migrations


def backfill_rostered_shift_links(apps, schema_editor):
    DailyTaskAssignment = apps.get_model("weeklytasks", "DailyTaskAssignment")
    ShiftAssignment = apps.get_model("sc", "ShiftAssignment")
    database = schema_editor.connection.alias

    assignments = (
        DailyTaskAssignment.objects.using(database)
        .filter(shift__isnull=True)
        .select_related("task")
        .iterator(chunk_size=500)
    )
    for assignment in assignments:
        task = assignment.task
        rostered_shift_ids = set(
            ShiftAssignment.objects.using(database)
            .filter(
                staff_id=assignment.user_id,
                date=assignment.date,
                is_deleted=False,
                shift__is_deleted=False,
                shift__treatment_plant_id=task.treatment_plant_id,
                shift__section_requirements__section_id=task.section_id,
            )
            .values_list("shift_id", flat=True)
            .distinct()
        )
        if len(rostered_shift_ids) == 1:
            DailyTaskAssignment.objects.using(database).filter(
                pk=assignment.pk,
                shift__isnull=True,
            ).update(shift_id=rostered_shift_ids.pop())


class Migration(migrations.Migration):
    dependencies = [
        ("sc", "0019_remove_shift_from_shiftsupervisor"),
        ("weeklytasks", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            backfill_rostered_shift_links,
            migrations.RunPython.noop,
        ),
    ]
