import django.core.validators
from django.db import migrations, models


def standardize_voice_profiles(apps, schema_editor):
    VoiceSetting = apps.get_model("alerts", "VoiceSetting")
    settings = VoiceSetting.objects.using(schema_editor.connection.alias)

    # Retire Kenyan-accent profile values and keep automatic voice enabled.
    settings.filter(language="en-ke").update(
        language="en-gb",
        gtts_tld="co.uk",
        engine_mode="offline_espeak",
        voice_gender="female",
        voice_variant="f3",
        speaking_rate_wpm=140,
        pitch=48,
    )
    settings.filter(gtts_tld="co.ke").update(gtts_tld="co.uk")
    settings.filter(name__icontains="Kenyan").update(
        name="Standard English Female (Offline)",
    )
    settings.update(auto_voice_enabled=True)

    # The system profile is authoritative for users without a personal profile.
    settings.filter(user__isnull=True, is_default=True).update(
        name="Standard English Female (Offline)",
        is_active=True,
        engine_mode="offline_espeak",
        language="en-gb",
        gtts_tld="co.uk",
        voice_gender="female",
        voice_variant="f3",
        speaking_rate_wpm=140,
        pitch=48,
        volume=1.0,
        auto_voice_enabled=True,
        play_chime_before_voice=True,
        repeat_unread_enabled=True,
    )


class Migration(migrations.Migration):
    dependencies = [("alerts", "0014_kenyan_female_offline_voice")]

    operations = [
        migrations.AlterField(
            model_name="voicesetting",
            name="name",
            field=models.CharField(
                default="Standard English Female (Offline)",
                help_text="Descriptive label for this voice profile.",
                max_length=100,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="language",
            field=models.CharField(
                choices=[
                    ("en-gb", "English (UK)"),
                    ("en-us", "English (US)"),
                    ("en-gb-x-rp", "English (Received Pronunciation)"),
                    ("en-gb-scotland", "English (Scotland)"),
                    ("en-029", "English (Caribbean)"),
                    ("sw", "Swahili"),
                    ("fr", "French"),
                ],
                default="en-gb",
                help_text="Primary voice language and regional accent.",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="gtts_tld",
            field=models.CharField(
                choices=[
                    ("co.uk", "United Kingdom (co.uk)"),
                    ("com", "United States / Default (com)"),
                    ("co.za", "South Africa (co.za)"),
                    ("com.au", "Australia (com.au)"),
                    ("co.in", "India (co.in)"),
                    ("ca", "Canada (ca)"),
                ],
                default="co.uk",
                help_text="Regional accent used when online gTTS is active.",
                max_length=16,
                verbose_name="Online gTTS accent (TLD)",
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
                default="f3",
                help_text="Specific espeak-ng voice character/timbre (leave Auto to derive from Gender).",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="speaking_rate_wpm",
            field=models.PositiveSmallIntegerField(
                default=140,
                help_text="Words per minute (80–300, default 140). Also scales browser speech speed.",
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
                default=48,
                help_text="Voice pitch (0–99, default 48; lower sounds deeper).",
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(99),
                ],
            ),
        ),
        migrations.RunPython(standardize_voice_profiles, migrations.RunPython.noop),
    ]
