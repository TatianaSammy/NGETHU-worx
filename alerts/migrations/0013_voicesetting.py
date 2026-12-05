# Generated cleanly for customizable alert VoiceSetting profile support.

import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def seed_default_voice_setting(apps, schema_editor):
    database = schema_editor.connection.alias
    VoiceSetting = apps.get_model("alerts", "VoiceSetting")
    if not VoiceSetting.objects.using(database).filter(user__isnull=True, is_default=True).exists():
        VoiceSetting.objects.using(database).create(
            name="System Default Voice",
            user=None,
            is_default=True,
            is_active=True,
            engine_mode="auto",
            language="en-gb",
            gtts_tld="co.uk",
            voice_gender="female",
            voice_variant="",
            browser_voice_name="",
            speaking_rate_wpm=160,
            pitch=50,
            word_gap_ms=1,
            volume=1.0,
            speech_prefix="",
            auto_voice_enabled=True,
            play_chime_before_voice=True,
            repeat_unread_enabled=True,
        )


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("alerts", "0012_alter_alertconfig_voice_persistence_mode"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="VoiceSetting",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(default="System Default Voice", help_text="Descriptive label for this voice profile.", max_length=100)),
                ("is_default", models.BooleanField(db_index=True, default=False, help_text="Use as the active system default voice when a user has no personal override.")),
                ("is_active", models.BooleanField(db_index=True, default=True)),
                ("engine_mode", models.CharField(choices=[("auto", "Auto (Online gTTS + Offline espeak-ng fallback)"), ("offline_espeak", "Offline Engine (espeak-ng)"), ("online_gtts", "Online gTTS (with offline fallback)"), ("browser_only", "Browser Speech Only")], default="auto", help_text="Choose how voice alerts are synthesized (online, offline espeak-ng, or browser speech).", max_length=24)),
                ("language", models.CharField(choices=[("en-gb", "English (UK)"), ("en-us", "English (US)"), ("en-gb-x-rp", "English (Received Pronunciation)"), ("en-gb-scotland", "English (Scotland)"), ("en-029", "English (Caribbean)"), ("sw", "Swahili"), ("fr", "French")], default="en-gb", help_text="Primary voice language and regional accent.", max_length=24)),
                ("gtts_tld", models.CharField(choices=[("co.uk", "United Kingdom (co.uk)"), ("com", "United States / Default (com)"), ("co.za", "South Africa (co.za)"), ("com.au", "Australia (com.au)"), ("co.in", "India (co.in)"), ("ca", "Canada (ca)")], default="co.uk", help_text="Regional accent used when online gTTS is active.", max_length=16, verbose_name="Online gTTS accent (TLD)")),
                ("voice_gender", models.CharField(choices=[("auto", "Auto / Neutral"), ("female", "Female"), ("male", "Male")], default="female", help_text="Preferred speaker gender for offline synthesis and browser speech fallback.", max_length=12)),
                ("voice_variant", models.CharField(blank=True, choices=[("", "Auto (based on Gender)"), ("f1", "Female 1 (Clear)"), ("f2", "Female 2 (Warm)"), ("f3", "Female 3 (Smooth)"), ("f4", "Female 4 (Bright)"), ("f5", "Female 5 (Soft)"), ("Alicia", "Alicia (Female)"), ("Andrea", "Andrea (Female)"), ("linda", "Linda (Female)"), ("m1", "Male 1 (Clear)"), ("m2", "Male 2 (Deep)"), ("m3", "Male 3 (Standard)"), ("m7", "Male 7 (Firm)"), ("Alex", "Alex (Male)"), ("david", "David (Male)"), ("whisper", "Whisper")], default="", help_text="Specific espeak-ng voice character/timbre (leave Auto to derive from Gender).", max_length=24)),
                ("browser_voice_name", models.CharField(blank=True, default="", help_text="Optional exact browser speech voice name (e.g. Microsoft Zira, Google UK English Female).", max_length=160)),
                ("speaking_rate_wpm", models.PositiveSmallIntegerField(default=160, help_text="Words per minute (80–300, default 160). Also scales browser speech speed.", validators=[django.core.validators.MinValueValidator(80), django.core.validators.MaxValueValidator(300)], verbose_name="Speaking speed (WPM)")),
                ("pitch", models.PositiveSmallIntegerField(default=50, help_text="Voice pitch (0–99, default 50; higher sounds lighter, lower sounds deeper).", validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(99)])),
                ("word_gap_ms", models.PositiveSmallIntegerField(default=1, help_text="Pause between spoken words in 10ms units (0–20).", validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(20)], verbose_name="Word pause (×10 ms)")),
                ("volume", models.FloatField(default=1.0, help_text="Playback volume from 0.0 (muted) to 1.0 (full volume).", validators=[django.core.validators.MinValueValidator(0.0), django.core.validators.MaxValueValidator(1.0)])),
                ("speech_prefix", models.CharField(blank=True, default="", help_text="Optional phrase spoken before each alert (e.g. 'Attention:').", max_length=120)),
                ("auto_voice_enabled", models.BooleanField(default=True, help_text="Automatically announce incoming unread notifications.")),
                ("play_chime_before_voice", models.BooleanField(default=True, help_text="Play a gentle notification chime before speaking alerts.")),
                ("repeat_unread_enabled", models.BooleanField(default=True, help_text="Allow repeating persistent unacknowledged voice notifications.")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("user", models.OneToOneField(blank=True, help_text="Optional user-specific override. Leave blank for a system-wide voice setting.", null=True, on_delete=django.db.models.deletion.CASCADE, related_name="voice_setting", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "verbose_name": "Voice Setting",
                "verbose_name_plural": "Voice Settings",
                "ordering": ("-is_default", "user__username", "name"),
                "constraints": [
                    models.UniqueConstraint(condition=models.Q(("is_default", True), ("user__isnull", True)), fields=("is_default",), name="alerts_single_global_default_voice_setting"),
                ],
            },
        ),
        migrations.RunPython(seed_default_voice_setting, noop),
    ]
