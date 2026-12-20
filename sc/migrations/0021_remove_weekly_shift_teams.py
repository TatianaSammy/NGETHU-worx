from django.db import migrations

def preserve_supervisors(apps, schema_editor):
    Team = apps.get_model("sc", "WeeklyShiftTeam")
    Assignment = apps.get_model("sc", "ShiftAssignment")
    database = schema_editor.connection.alias
    for team in Team.objects.using(database).exclude(supervisor_id=None).iterator():
        Assignment.objects.using(database).filter(duty_roster_id=team.duty_roster_id, shift_id=team.shift_id,
            staff__section_id=team.section_id, date__range=(team.week_start,team.week_end),
            is_deleted=False, supervisor_id=None).update(supervisor_id=team.supervisor_id)

class Migration(migrations.Migration):
    dependencies = [("sc", "0020_public_holiday")]
    operations = [
        migrations.RunPython(preserve_supervisors, migrations.RunPython.noop),
        migrations.RemoveField(model_name="weeklyshiftteam", name="members"),
        migrations.DeleteModel(name="WeeklyShiftTeamMember"),
        migrations.DeleteModel(name="WeeklyShiftTeam"),
    ]
