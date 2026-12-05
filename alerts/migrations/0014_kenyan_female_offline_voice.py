# Migration to standardize alerts on one offline Kenyan female voice profile.

import django.core.validators
from django.db import migrations, models


def apply_kenyan_female_offline_default(apps, schema_editor):
    database = schema_editor.connection.alias
    VoiceSetting = apps.get_model("alerts", "VoiceSetting")
    defaults = {
        "name": "Kenyan Female (Offline)",
        "is_active": True,
        "engine_mode": "offline_espeak",
        "language": "en-ke",
        "gtts_tld": "co.ke",
        "voice_gender": "female",
        "voice_variant": "f4",
        "speaking_rate_wpm": 148,
        "pitch": 60,
    }
    updated = VoiceSetting.objects.using(database).filter(
        user__isnull=True,
        is_default=True,
    ).update(**defaults)
    if not updated:
        VoiceSetting.objects.using(database).create(
            user=None,
            is_default=True,
            browser_voice_name="",
            word_gap_ms=1,
            volume=1.0,
            speech_prefix="",
            auto_voice_enabled=True,
            play_chime_before_voice=True,
            repeat_unread_enabled=True,
            **defaults,
        )


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("alerts", "0013_voicesetting"),
    ]

    operations = [
        migrations.AlterField(
            model_name="voicesetting",
            name="engine_mode",
            field=models.CharField(
                choices=[
                    ("auto", "Auto (Online gTTS + Offline espeak-ng fallback)"),
                    ("offline_espeak", "Offline Engine (espeak-ng)"),
                    ("online_gtts", "Online gTTS (with offline fallback)"),
                    ("browser_only", "Browser Speech Only"),
                ],
                default="offline_espeak",
                help_text="Choose how voice alerts are synthesized (online, offline espeak-ng, or browser speech).",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="gtts_tld",
            field=models.CharField(
                choices=[
                    ("co.ke", "Kenya (co.ke)"),
                    ("co.uk", "United Kingdom (co.uk)"),
                    ("com", "United States / Default (com)"),
                    ("co.za", "South Africa (co.za)"),
                    ("com.au", "Australia (com.au)"),
                    ("co.in", "India (co.in)"),
                    ("ca", "Canada (ca)"),
                ],
                default="co.ke",
                help_text="Regional accent used when online gTTS is active.",
                max_length=16,
                verbose_name="Online gTTS accent (TLD)",
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="language",
            field=models.CharField(
                choices=[
                    ("en-ke", "English (Kenya)"),
                    ("en-gb", "English (UK)"),
                    ("en-us", "English (US)"),
                    ("en-gb-x-rp", "English (Received Pronunciation)"),
                    ("en-gb-scotland", "English (Scotland)"),
                    ("en-029", "English (Caribbean)"),
                    ("sw", "Swahili"),
                    ("fr", "French"),
                ],
                default="en-ke",
                help_text="Primary voice language and regional accent.",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="name",
            field=models.CharField(
                default="Kenyan Female (Offline)",
                help_text="Descriptive label for this voice profile.",
                max_length=100,
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="pitch",
            field=models.PositiveSmallIntegerField(
                default=60,
                help_text="Voice pitch (0–99, default 60; higher sounds lighter, lower sounds deeper).",
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(99),
                ],
            ),
        ),
        migrations.AlterField(
            model_name="voicesetting",
            name="speaking_rate_wpm",
            field=models.PositiveSmallIntegerField(
                default=148,
                help_text="Words per minute (80–300, default 148). Also scales browser speech speed.",
                validators=[
                    django.core.validators.MinValueValidator(80),
                    django.core.validators.MaxValueValidator(300),
                ],
                verbose_name="Speaking speed (WPM)",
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
                default="f4",
                help_text="Specific espeak-ng voice character/timbre (leave Auto to derive from Gender).",
                max_length=24,
            ),
        ),
        migrations.RunPython(apply_kenyan_female_offline_default, noop),
    ]
