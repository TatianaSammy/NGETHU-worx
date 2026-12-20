from django.db import migrations, models
import django.core.validators


def update_default_voice(apps, schema_editor):
    VoiceSetting = apps.get_model("alerts", "VoiceSetting")
    VoiceSetting.objects.using(schema_editor.connection.alias).filter(
        user__isnull=True,
        is_default=True,
    ).update(
        name="Sweet & Soothing Female (Offline)",
        is_active=True,
        engine_mode="offline_espeak",
        language="en-gb",
        voice_gender="female",
        voice_variant="f5",
        speaking_rate_wpm=150,
        pitch=60,
        word_gap_ms=2,
        volume=1.0,
        auto_voice_enabled=True,
        play_chime_before_voice=True,
        repeat_unread_enabled=True,
    )


class Migration(migrations.Migration):
    dependencies = [("alerts", "0016_alter_alertconfig_alert_type")]

    operations = [
        migrations.AlterField(
            model_name="voicesetting",
            name="name",
            field=models.CharField(
                default="Sweet & Soothing Female (Offline)",
                help_text="Descriptive label for this voice profile.",
                max_length=100,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="voice_variant",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Auto (based on Gender)"),
                    ("f1", "Female 1 (Clear)"),
                    ("f2", "Female 2 (Warm)"),
                    ("f3", "Female 3 (Smooth)"),
                    ("f4", "Female 4 (Bright)"),
                    ("f5", "Female 5 (Soft)"),
                    ("Alicia", "Alicia (Female)"),
                    ("Andrea", "Andrea (Female)"),
                    ("linda", "Linda (Female)"),
                    ("m1", "Male 1 (Clear)"),
                    ("m2", "Male 2 (Deep)"),
                    ("m3", "Male 3 (Standard)"),
                    ("m7", "Male 7 (Firm)"),
                    ("Alex", "Alex (Male)"),
                    ("david", "David (Male)"),
                    ("whisper", "Whisper"),
                ],
                default="f5",
                help_text="Specific espeak-ng voice character/timbre (leave Auto to derive from Gender).",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="speaking_rate_wpm",
            field=models.PositiveSmallIntegerField(
                default=150,
                help_text="Words per minute (80–300, default 150). Also scales browser speech speed.",
                validators=[
                    django.core.validators.MinValueValidator(80),
                    django.core.validators.MaxValueValidator(300),
                ],
                verbose_name="Speaking speed (WPM)",
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="pitch",
            field=models.PositiveSmallIntegerField(
                default=60,
                help_text="Voice pitch (0–99, default 60; lower sounds deeper).",
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(99),
                ],
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="word_gap_ms",
            field=models.PositiveSmallIntegerField(
                default=2,
                help_text="Pause between spoken words in 10ms units (0–20).",
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(20),
                ],
                verbose_name="Word pause (×10 ms)",
            ),
        ),
        migrations.RunPython(update_default_voice, migrations.RunPython.noop),
    ]
