# Generated cleanly for section-wide shift-agnostic ShiftSupervisor architecture.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def migrate_weekly_supervisors_to_teams(apps, schema_editor):
    database = schema_editor.connection.alias
    ShiftSupervisor = apps.get_model("sc", "ShiftSupervisor")
    WeeklyShiftTeam = apps.get_model("sc", "WeeklyShiftTeam")
    MonthlyDutyRoster = apps.get_model("sc", "MonthlyDutyRoster")

    weekly_rows = ShiftSupervisor.objects.using(database).filter(week_start__isnull=False)
    for row in weekly_rows.iterator():
        if row.shift_id and row.section_id and row.week_end:
            roster, _ = MonthlyDutyRoster.objects.using(database).get_or_create(
                treatment_plant_id=row.treatment_plant_id,
                year=row.week_start.year,
                month=row.week_start.month,
            )
            team, _ = WeeklyShiftTeam.objects.using(database).get_or_create(
                duty_roster_id=roster.pk,
                shift_id=row.shift_id,
                section_id=row.section_id,
                week_start=row.week_start,
                defaults={"week_end": row.week_end},
            )
            if not team.supervisor_id:
                team.supervisor_id = row.user_id
                team.supervisor_designated_by_id = row.designated_by_id
                team.save(using=database, update_fields=["supervisor", "supervisor_designated_by"])

    weekly_rows.delete()

    # Keep at most one active ShiftSupervisor pool entry per user.
    seen_active_users = set()
    for row in (
        ShiftSupervisor.objects.using(database)
        .filter(is_active=True)
        .order_by("id")
    ):
        if row.user_id in seen_active_users:
            row.delete()
        else:
            seen_active_users.add(row.user_id)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0003_group_dashboard_redirect"),
        ("sc", "0018_weekly_shift_teams"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="weeklyshiftteam",
            name="supervisor",
            field=models.ForeignKey(
                blank=True,
                help_text="Weekly supervisor designated to lead this shift team.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="supervised_weekly_teams",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="weeklyshiftteam",
            name="supervisor_designated_by",
            field=models.ForeignKey(
                blank=True,
                help_text="User who designated this weekly shift supervisor.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="created_weekly_team_supervisors",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddIndex(
            model_name="weeklyshiftteam",
            index=models.Index(fields=["supervisor", "week_start", "week_end"], name="sc_weeklyteam_sup_idx"),
        ),
        migrations.AddConstraint(
            model_name="weeklyshiftteam",
            constraint=models.UniqueConstraint(
                condition=models.Q(("supervisor__isnull", False)),
                fields=("supervisor", "week_start"),
                name="sc_weeklyteam_one_supervisor_per_week",
            ),
        ),
        migrations.RunPython(migrate_weekly_supervisors_to_teams, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="shiftsupervisor",
            name="sc_one_active_supervisor_per_shift_section",
        ),
        migrations.RemoveConstraint(
            model_name="shiftsupervisor",
            name="sc_active_sup_one_shift",
        ),
        migrations.RemoveConstraint(
            model_name="shiftsupervisor",
            name="sc_active_supervisor_requires_shift_section",
        ),
        migrations.RemoveConstraint(
            model_name="shiftsupervisor",
            name="sc_shiftsup_weekly_unique_shift_section_week",
        ),
        migrations.RemoveConstraint(
            model_name="shiftsupervisor",
            name="sc_shiftsup_weekly_one_user_per_week",
        ),
        migrations.RemoveConstraint(
            model_name="shiftsupervisor",
            name="sc_shiftsup_weekly_valid_dates",
        ),
        migrations.RemoveIndex(
            model_name="shiftsupervisor",
            name="sc_shiftsup_shift_sec_act",
        ),
        migrations.RemoveIndex(
            model_name="shiftsupervisor",
            name="sc_shiftsup_weekly_scope_idx",
        ),
        migrations.RemoveIndex(
            model_name="shiftsupervisor",
            name="sc_shiftsup_weekly_user_idx",
        ),
        migrations.RemoveField(
            model_name="shiftsupervisor",
            name="designated_by",
        ),
        migrations.RemoveField(
            model_name="shiftsupervisor",
            name="shift",
        ),
        migrations.RemoveField(
            model_name="shiftsupervisor",
            name="week_end",
        ),
        migrations.RemoveField(
            model_name="shiftsupervisor",
            name="week_start",
        ),
        migrations.AlterModelOptions(
            name="shiftsupervisor",
            options={
                "ordering": ("treatment_plant__name", "section__name", "user__username"),
                "verbose_name": "Shift Supervisor",
                "verbose_name_plural": "Shift Supervisors",
            },
        ),
        migrations.AlterField(
            model_name="shiftsupervisor",
            name="is_active",
            field=models.BooleanField(
                db_index=True,
                default=True,
                help_text="Active supervisors can be dynamically scheduled across any shift in their section.",
            ),
        ),
        migrations.AlterField(
            model_name="shiftsupervisor",
            name="section",
            field=models.ForeignKey(
                blank=True,
                help_text="Section covered by this supervisor pool member.",
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="shift_supervisors",
                to="core.section",
            ),
        ),
        migrations.AddConstraint(
            model_name="shiftsupervisor",
            constraint=models.UniqueConstraint(
                condition=models.Q(("is_active", True)),
                fields=("user",),
                name="sc_active_sup_one_section",
            ),
        ),
        migrations.AddConstraint(
            model_name="shiftsupervisor",
            constraint=models.CheckConstraint(
                condition=models.Q(("is_active", False), ("section__isnull", False), _connector="OR"),
                name="sc_active_supervisor_requires_section",
            ),
        ),
    ]
