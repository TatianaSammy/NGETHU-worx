from django.db import migrations, models


def set_one_month_expiry(apps, schema_editor):
    SystemConfiguration = apps.get_model("core", "SystemConfiguration")
    SystemConfiguration.objects.filter(pk=1).update(password_expire_days=30)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_group_dashboard_redirect"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfiguration",
            name="require_password_change_on_login",
            field=models.BooleanField(
                default=True,
                help_text="Require users with a pending first-login or reset flag to change their password before continuing.",
            ),
        ),
        migrations.AddField(
            model_name="systemconfiguration",
            name="password_expiry_enabled",
            field=models.BooleanField(
                default=True,
                help_text="Require password changes after the configured expiry interval.",
            ),
        ),
        migrations.AddField(
            model_name="systemconfiguration",
            name="password_policy_apply_to_superusers",
            field=models.BooleanField(
                default=False,
                help_text="Include superuser accounts in the forced-change and expiry policies.",
            ),
        ),
        migrations.AlterField(
            model_name="systemconfiguration",
            name="password_expire_days",
            field=models.PositiveIntegerField(
                default=30,
                help_text="Password validity period in days (30 days is one month).",
            ),
        ),
        migrations.RunPython(set_one_month_expiry, migrations.RunPython.noop),
    ]
