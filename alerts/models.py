import io
import os
import subprocess
import time
import uuid
import logging
import shutil
import tempfile
import threading
from contextlib import contextmanager
from typing import Optional
from django.db import IntegrityError, models, transaction
from django.utils import timezone
from django.db.models import JSONField, F
from django.contrib.postgres.indexes import GinIndex
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import MaxValueValidator, MinValueValidator
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.dispatch import receiver
from django.db.models.signals import post_save
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from accounts.models import CustomUser
from .utils import (
    SafeConditionEvaluator,
    InstanceSerializer,
    AIAlertPriorityPredictor,
    GeoContextAnalyzer,
    AIEscalationForecaster,
)

User = CustomUser
logger = logging.getLogger(__name__)


# ============================================================
# 🧠 ALERT TEMPLATE SYSTEM
# ============================================================
class AlertTemplate(models.Model):
    name = models.CharField(max_length=120, unique=True)
    subject_template = models.TextField()
    body_template = models.TextField()
    version = models.IntegerField(default=1)
    active = models.BooleanField(default=True)
    metadata = JSONField(default=dict)
    auto_voice_enabled = models.BooleanField(default=True, editable=False)

    class Meta:
        unique_together = ('name', 'version')

    def __str__(self):
        return f"{self.name} v{self.version}"

    def save(self, *args, **kwargs):
        self.auto_voice_enabled = True
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"auto_voice_enabled"}
        return super().save(*args, **kwargs)


# ============================================================
# ⚙️ ALERT CATEGORY
# ============================================================
class AlertCategory(models.Model):
    name = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    parent = models.ForeignKey(
        'self', null=True, blank=True,
        on_delete=models.CASCADE, related_name='subcategories'
    )
    ai_cluster_code = models.CharField(max_length=32, blank=True)

    def __str__(self):
        return self.name


# ============================================================
# 🚨 ALERT CONFIG
# ============================================================
class AlertConfig(models.Model):
    class AlertType(models.TextChoices):
        NONCONFORMITY = 'nonconformity', 'Nonconformity'
        AUTO_VERIFICATION = 'auto_verification', 'Automatic Verification'
        SAMPLING_DELAY = 'sampling_delay', 'Sampling Delay'
        ANALYSIS_MISSED = 'analysis_missed', 'Analysis Missed'
        MAINTENANCE_DUE = 'maintenance_due', 'Maintenance Due'
        VERIFICATION_PENDING = 'verification_pending', 'Verification Pending'
        PERFORMANCE_DEVIATION = 'performance_deviation', 'Performance Deviation'
        WATER_QUALITY_LIMIT = 'water_quality_limit', 'Water Quality Treatment Limit'
        SENSOR_THRESHOLD = 'sensor_threshold', 'Instrument Sensor Threshold'
        SENSOR_HEALTH = 'sensor_health', 'Instrument Sensor Health'
        DERIVED_METRIC = 'derived_metric', 'Instrument Derived Metric'
        PHASE_ANOMALY = 'phase_anomaly', 'Treatment Phase Anomaly'
        CA_ASSIGNMENT_PENDING = 'ca_assignment_pending', 'CA analyst assignment pending'
        CA_ASSIGNMENT_ESCALATION = 'ca_assignment_escalation', 'CA analyst assignment escalation'
        CA_OOS_RESULT = 'ca_oos_result', 'Chemical analysis out-of-specification result'
        CA_INSTRUMENT_UNAVAILABLE = 'ca_instrument_unavailable', 'Chemical laboratory instrument unavailable'

    class VoicePersistenceMode(models.TextChoices):
        ONCE = 'once', 'Play once'
        UNTIL_ACKNOWLEDGED = 'until_acknowledged', 'Repeat until acknowledged'
        UNTIL_ANALYST_ASSIGNED = 'until_analyst_assigned', 'Repeat until an analyst is assigned'

    class PriorityLevel(models.TextChoices):
        LOW = 'low', 'Low'
        MEDIUM = 'medium', 'Medium'
        HIGH = 'high', 'High'
        CRITICAL = 'critical', 'Critical'

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    alert_type = models.CharField(max_length=100, choices=AlertType.choices)
    category = models.ForeignKey(AlertCategory, null=True, blank=True, on_delete=models.SET_NULL)
    priority = models.CharField(max_length=20, choices=PriorityLevel.choices, default=PriorityLevel.MEDIUM)
    template = models.ForeignKey(AlertTemplate, on_delete=models.PROTECT)
    recipients = models.ManyToManyField(User, related_name='alert_configs')

    # Customizable targeting fields
    target_sections = models.ManyToManyField("core.Section", blank=True, help_text="Send alert only to users in these sections")
    target_groups = models.ManyToManyField("auth.Group", blank=True, help_text="Send alert only to users in these groups")
    target_treatment_plants = models.ManyToManyField("t.TreatmentPlant", blank=True, help_text="Send alert only to users linked to these treatment plants")
    allow_ai_recipients = models.BooleanField(default=True, help_text="Include AI-prioritized recipients")

    # Alert timing & escalation
    verify_timeout = models.DurationField()
    verify_before_subsequent = models.DurationField()
    approve_timeout = models.DurationField(default=timezone.timedelta(minutes=30))
    tat_for_escalation = models.DurationField(default=timezone.timedelta(hours=1))
    escalation_timeout = models.DurationField(default=timezone.timedelta(hours=2))
    escalate_to = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='escalated_alerts')
    voice_persistence_mode = models.CharField(
        max_length=32,
        choices=VoicePersistenceMode.choices,
        default=VoicePersistenceMode.UNTIL_ACKNOWLEDGED,
        help_text="Controls how long voiced notifications repeat until their configured completion condition.",
    )
    voice_repeat_interval_seconds = models.PositiveIntegerField(
        default=60,
        help_text="Seconds between voice reminders. Minimum effective interval is 5 seconds.",
    )
    voice_repeat_max_count = models.PositiveIntegerField(
        default=0,
        help_text="Maximum repeat count; 0 repeats until the selected completion condition is met.",
    )

    filter_conditions = JSONField(default=dict)
    trigger_action = JSONField(default=dict)
    escalation_policy = JSONField(default=dict)
    adaptive_retry_policy = JSONField(default=dict)
    ai_recommended_recipients = JSONField(default=list, blank=True)

    custom_fields = JSONField(default=dict)
    active = models.BooleanField(default=True)
    retry_count = models.PositiveIntegerField(default=0)

    last_triggered = models.DateTimeField(null=True, blank=True)
    last_escalation = models.DateTimeField(null=True, blank=True)
    geo_context = JSONField(default=dict)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    activated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='activated_alerts')

    class Meta:
        indexes = [
            GinIndex(fields=['filter_conditions']),
            GinIndex(fields=['trigger_action']),
            GinIndex(fields=['custom_fields']),
        ]

    def __str__(self):
        return f"{self.alert_type} [{self.priority}]"

    def clean(self):
        SafeConditionEvaluator.validate_structure(self.filter_conditions, 'filter_conditions')
        SafeConditionEvaluator.validate_structure(self.trigger_action, 'trigger_action')

    # ============================================================
    # ✅ FULL ALERT LIFECYCLE
    # ============================================================
    def send_alert(self, instance):
        """Route legacy callers through the single durable alert lifecycle."""
        from .engine import AlertEngine

        return AlertEngine.trigger_alert(
            instance,
            alert_type=self.alert_type,
            alert_config_id=self.pk,
        )

    # ============================================================
    # ✅ GENERIC AUTO-ESCALATION
    # ============================================================
    def auto_escalate_if_unacknowledged(self):
        """Schedule eligible states; never send an escalation before its TAT."""
        from .engine import AlertEngine

        return AlertEngine.auto_escalate_unacknowledged(alert_type=self.alert_type)


# ============================================================
# 🔁 ALERT STATE
# ============================================================
class AlertState(models.Model):
    class StateChoices(models.TextChoices):
        QUEUED = 'queued'
        SENT = 'sent'
        ESCALATED = 'escalated'
        ACKNOWLEDGED = 'acknowledged'
        VERIFIED = 'verified'
        CLOSED = 'closed'

    alert_config = models.ForeignKey(AlertConfig, on_delete=models.CASCADE)
    instance_ref = models.CharField(max_length=255)
    title = models.CharField(max_length=255, blank=True)
    message = models.TextField(blank=True)
    priority = models.CharField(max_length=20, default="medium")
    state = models.CharField(max_length=20, choices=StateChoices.choices, default=StateChoices.QUEUED)
    geo_context = JSONField(default=dict)
    escalation_due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_escalated_at = models.DateTimeField(null=True, blank=True)
    escalation_count = models.PositiveSmallIntegerField(default=0)
    repeat_due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    repeat_count = models.PositiveIntegerField(default=0)
    # Explicit default keeps the field upgradeable for existing alert rows.
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("alert_config", "instance_ref"),
                condition=models.Q(state__in=("queued", "sent", "escalated")),
                name="alerts_open_state_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.alert_config.alert_type} → {self.state}"


class AlertNotification(models.Model):
    """Durable per-recipient inbox event and delivery outbox record."""

    class DeliveryStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        PARTIAL = "partial", "Partially delivered"
        SENT = "sent", "Sent"
        STORED = "stored", "Stored in inbox"
        FAILED = "failed", "Failed"

    alert_state = models.ForeignKey(
        AlertState,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    recipient = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="alert_notifications",
    )
    sequence = models.PositiveSmallIntegerField(default=0)
    title = models.CharField(max_length=255)
    message = models.TextField()
    priority = models.CharField(max_length=20, default="medium")
    is_escalation = models.BooleanField(default=False)
    channels = JSONField(default=list, blank=True)
    delivery_status = models.CharField(
        max_length=20,
        choices=DeliveryStatus.choices,
        default=DeliveryStatus.PENDING,
    )
    delivery_results = JSONField(default=dict, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=("recipient", "acknowledged_at", "created_at"),
                name="alerts_notif_user_ack_idx",
            ),
            models.Index(
                fields=("delivery_status", "next_attempt_at"),
                name="alerts_notif_delivery_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("alert_state", "recipient", "sequence"),
                name="alerts_state_recipient_sequence_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.title} → {self.recipient} ({self.delivery_status})"


# ============================================================
# ✅ ACKNOWLEDGMENT
# ============================================================
class AlarmAcknowledgment(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")

    acknowledged = models.BooleanField(default=False)
    verified = models.BooleanField(default=False)
    sentiment_score = models.FloatField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'content_type', 'object_id')


# ============================================================
# 🧩 ALERT LOGS
# ============================================================
class AlertLog(models.Model):
    alert = models.ForeignKey(AlertConfig, on_delete=models.CASCADE)
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")
    details = JSONField(default=dict)
    timestamp = models.DateTimeField(auto_now_add=True)


# ============================================================
# 🔔 LIVE STATE PUSH
# ============================================================
@receiver(post_save, sender=AlertState)
def alert_state_change_observer(sender, instance, created=False, **kwargs):
    """Publish lifecycle changes only to users with a persisted inbox row."""
    if created:
        # The alert dispatch path sends the initial event to each recipient.
        return
    if instance.state not in {
        AlertState.StateChoices.ACKNOWLEDGED,
        AlertState.StateChoices.VERIFIED,
        AlertState.StateChoices.CLOSED,
    }:
        # Sent/escalated transitions have their own per-recipient outbox rows.
        return
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return
    try:
        recipient_ids = set()
        for notification in instance.notifications.select_related("recipient"):
            recipient_ids.add(notification.recipient_id)
        if not recipient_ids:
            return
        message = {
            "type": "alert_state",
            "id": f"state_{instance.pk}",
            "title": instance.title or instance.alert_config.alert_type,
            "message": instance.message or f"Alert state changed to {instance.state}",
            "priority": instance.priority,
            "alert_type": instance.alert_config.alert_type,
            "instance_ref": instance.instance_ref,
            "state": instance.state,
            "auto_voice": True,
            "timestamp": timezone.now().isoformat(),
        }
        for user_id in recipient_ids:
            async_to_sync(channel_layer.group_send)(f"user_{user_id}_alerts", message)
    except Exception:
        logger.exception("Could not publish alert state update to its recipients")


# ============================================================
# 🧠 USER PREFERENCES
# ============================================================
class UserAlertPreference(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="alert_preferences")
    receive_email = models.BooleanField(default=True)
    receive_sms = models.BooleanField(default=False)
    receive_push = models.BooleanField(default=True)
    receive_whatsapp = models.BooleanField(default=False)
    receive_slack = models.BooleanField(default=False)

    preferred_time_window_start = models.TimeField(null=True, blank=True)
    preferred_time_window_end = models.TimeField(null=True, blank=True)
    geo_zone = models.CharField(max_length=120, blank=True)


# ============================================================
# 🎚️ VOICE SETTINGS (CUSTOMIZABLE TTS & SPEECH PLAYBACK)
# ============================================================
class VoiceSetting(models.Model):
    class EngineMode(models.TextChoices):
        AUTO = "auto", "Auto (Online gTTS + Offline espeak-ng fallback)"
        OFFLINE_ESPEAK = "offline_espeak", "Offline Engine (espeak-ng)"
        ONLINE_GTTS = "online_gtts", "Online gTTS (with offline fallback)"
        BROWSER_ONLY = "browser_only", "Browser Speech Only"

    class LanguageChoices(models.TextChoices):
        EN_GB = "en-gb", "English (UK)"
        EN_US = "en-us", "English (US)"
        EN_GB_RP = "en-gb-x-rp", "English (Received Pronunciation)"
        EN_GB_SCOTLAND = "en-gb-scotland", "English (Scotland)"
        EN_029 = "en-029", "English (Caribbean)"
        SWAHILI = "sw", "Swahili"
        FRENCH = "fr", "French"

    class GTtsTldChoices(models.TextChoices):
        UK = "co.uk", "United Kingdom (co.uk)"
        US = "com", "United States / Default (com)"
        ZA = "co.za", "South Africa (co.za)"
        AU = "com.au", "Australia (com.au)"
        IN = "co.in", "India (co.in)"
        CA = "ca", "Canada (ca)"

    class GenderChoices(models.TextChoices):
        AUTO = "auto", "Auto / Neutral"
        FEMALE = "female", "Female"
        MALE = "male", "Male"

    class VoiceVariantChoices(models.TextChoices):
        AUTO = "", "Auto (based on Gender)"
        F1 = "f1", "Female 1 (Clear)"
        F2 = "f2", "Female 2 (Warm)"
        F3 = "f3", "Female 3 (Smooth)"
        F4 = "f4", "Female 4 (Bright)"
        F5 = "f5", "Female 5 (Soft)"
        ALICIA = "Alicia", "Alicia (Female)"
        ANDREA = "Andrea", "Andrea (Female)"
        LINDA = "linda", "Linda (Female)"
        M1 = "m1", "Male 1 (Clear)"
        M2 = "m2", "Male 2 (Deep)"
        M3 = "m3", "Male 3 (Standard)"
        M7 = "m7", "Male 7 (Firm)"
        ALEX = "Alex", "Alex (Male)"
        DAVID = "david", "David (Male)"
        WHISPER = "whisper", "Whisper"

    name = models.CharField(
        max_length=100,
        default="Sweet & Soothing Female (Offline)",
        help_text="Descriptive label for this voice profile.",
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="voice_setting",
        help_text="Optional user-specific override. Leave blank for a system-wide voice setting.",
    )
    is_default = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Use as the active system default voice when a user has no personal override.",
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
    )
    engine_mode = models.CharField(
        max_length=24,
        choices=EngineMode.choices,
        default=EngineMode.OFFLINE_ESPEAK,
        help_text="Choose how voice alerts are synthesized (online, offline espeak-ng, or browser speech).",
    )
    language = models.CharField(
        max_length=24,
        choices=LanguageChoices.choices,
        default=LanguageChoices.EN_GB,
        help_text="Primary voice language and regional accent.",
    )
    gtts_tld = models.CharField(
        max_length=16,
        choices=GTtsTldChoices.choices,
        default=GTtsTldChoices.UK,
        verbose_name="Online gTTS accent (TLD)",
        help_text="Regional accent used when online gTTS is active.",
    )
    voice_gender = models.CharField(
        max_length=12,
        choices=GenderChoices.choices,
        default=GenderChoices.FEMALE,
        help_text="Preferred speaker gender for offline synthesis and browser speech fallback.",
    )
    voice_variant = models.CharField(
        max_length=24,
        choices=VoiceVariantChoices.choices,
        blank=True,
        default="f5",
        help_text="Specific espeak-ng voice character/timbre (leave Auto to derive from Gender).",
    )
    browser_voice_name = models.CharField(
        max_length=160,
        blank=True,
        default="",
        help_text="Optional exact browser speech voice name (e.g. Microsoft Zira, Google UK English Female).",
    )
    speaking_rate_wpm = models.PositiveSmallIntegerField(
        default=150,
        validators=[MinValueValidator(80), MaxValueValidator(300)],
        verbose_name="Speaking speed (WPM)",
        help_text="Words per minute (80–300, default 140). Also scales browser speech speed.",
    )
    pitch = models.PositiveSmallIntegerField(
        default=60,
        validators=[MinValueValidator(0), MaxValueValidator(99)],
        help_text="Voice pitch (0–99, default 48; lower sounds deeper).",
    )
    word_gap_ms = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(0), MaxValueValidator(20)],
        verbose_name="Word pause (×10 ms)",
        help_text="Pause between spoken words in 10ms units (0–20).",
    )
    volume = models.FloatField(
        default=1.0,
        validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
        help_text="Playback volume from 0.0 (muted) to 1.0 (full volume).",
    )
    speech_prefix = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Optional phrase spoken before each alert (e.g. 'Attention:').",
    )
    auto_voice_enabled = models.BooleanField(
        default=True,
        help_text="Automatically announce incoming unread notifications.",
    )
    play_chime_before_voice = models.BooleanField(
        default=True,
        help_text="Play a gentle notification chime before speaking alerts.",
    )
    repeat_unread_enabled = models.BooleanField(
        default=True,
        help_text="Allow repeating persistent unacknowledged voice notifications.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Voice Setting"
        verbose_name_plural = "Voice Settings"
        ordering = ("-is_default", "user__username", "name")
        constraints = [
            models.UniqueConstraint(
                fields=("is_default",),
                condition=models.Q(user__isnull=True, is_default=True),
                name="alerts_single_global_default_voice_setting",
            ),
        ]

    def __str__(self):
        if self.user_id:
            scope = self.user.get_username()
        elif self.is_default:
            scope = "System Default"
        else:
            scope = "Global Profile"
        return f"{self.name} ({scope})"

    def clean(self):
        super().clean()
        errors = {}
        if self.user_id and self.is_default:
            errors["is_default"] = "A user-specific override cannot be marked as the global system default."
        if self.is_default and not self.is_active:
            errors["is_active"] = "The active system default voice setting must remain active."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        with transaction.atomic():
            self.auto_voice_enabled = True
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"auto_voice_enabled"}
            self.full_clean()
            if self.is_default and not self.user_id:
                type(self).objects.filter(
                    user__isnull=True,
                    is_default=True,
                ).exclude(pk=self.pk).update(is_default=False)
            super().save(*args, **kwargs)

    @classmethod
    def get_active_for_user(cls, user=None) -> Optional["VoiceSetting"]:
        try:
            if user and getattr(user, "is_authenticated", False):
                user_pref = cls.objects.filter(user_id=user.pk, is_active=True).first()
                if user_pref:
                    return user_pref
            default_pref = cls.objects.filter(user__isnull=True, is_default=True, is_active=True).first()
            if default_pref:
                return default_pref
            return cls.objects.filter(user__isnull=True, is_active=True).order_by("-updated_at").first()
        except Exception:
            return None

    def get_gtts_lang(self) -> str:
        lang = (self.language or "en").lower()
        if lang.startswith("en"):
            return "en"
        if lang.startswith("fr"):
            return "fr"
        if lang.startswith("sw"):
            return "sw"
        return lang.split("-")[0] or "en"

    def build_espeak_voice_spec(self) -> str:
        base_lang = (self.language or "en-gb").strip() or "en-gb"
        variant = (self.voice_variant or "").strip()
        if not variant:
            if self.voice_gender == self.GenderChoices.FEMALE:
                variant = "f5"
            elif self.voice_gender == self.GenderChoices.MALE:
                variant = "m3"
        if variant:
            return f"{base_lang}+{variant}"
        return base_lang

    def get_espeak_amplitude(self) -> int:
        vol = max(0.0, min(1.0, float(self.volume if self.volume is not None else 1.0)))
        if vol <= 0.0:
            return 0
        return max(10, min(200, int(round(vol * 160))))

    def build_spoken_text(self, message: str) -> str:
        clean = (message or "").strip()
        prefix = (self.speech_prefix or "").strip()
        if prefix and clean and not clean.lower().startswith(prefix.lower()):
            return f"{prefix} {clean}"
        return clean

    def profile_label(self) -> str:
        return f"{self.get_language_display()} · {self.get_voice_gender_display()}"

    @classmethod
    def default_client_dict(cls) -> dict:
        return {
            "name": "Sweet & Soothing Female (Offline)",
            "enabled": True,
            "engine_mode": cls.EngineMode.OFFLINE_ESPEAK,
            "language": cls.LanguageChoices.EN_GB,
            "voice_gender": cls.GenderChoices.FEMALE,
            "voice_variant": "f5",
            "browser_voice_name": "",
            "speaking_rate_wpm": 150,
            "pitch": 60,
            "speech_rate": 0.94,
            "speech_pitch": 1.2,
            "volume": 1.0,
            "play_chime": True,
            "repeat_unread": True,
            "speech_prefix": "",
        }

    def to_client_dict(self) -> dict:
        wpm = max(80, min(300, int(self.speaking_rate_wpm or 160)))
        pitch_val = max(0, min(99, int(self.pitch if self.pitch is not None else 50)))
        vol = max(0.0, min(1.0, float(self.volume if self.volume is not None else 1.0)))
        return {
            "id": self.pk,
            "name": self.name,
            "enabled": bool(self.auto_voice_enabled and vol > 0.0),
            "engine_mode": self.engine_mode,
            "language": self.language,
            "voice_gender": self.voice_gender,
            "voice_variant": self.voice_variant,
            "browser_voice_name": self.browser_voice_name,
            "speaking_rate_wpm": wpm,
            "pitch": pitch_val,
            "speech_rate": round(max(0.5, min(2.0, wpm / 160.0)), 2),
            "speech_pitch": round(max(0.1, min(2.0, pitch_val / 50.0)), 2),
            "volume": round(vol, 2),
            "play_chime": bool(self.play_chime_before_voice),
            "repeat_unread": bool(self.repeat_unread_enabled),
            "speech_prefix": self.speech_prefix or "",
        }


# ============================================================
# 🎙️ LIGHTWEIGHT TEXT-TO-SPEECH (TTS) NOTIFICATION ENGINE
# ============================================================
_GTTS_COOLDOWN_LOCK = threading.Lock()
_GTTS_BACKOFF_UNTIL = 0.0
_GTTS_BACKOFF_SECONDS = 300.0
_GTTS_TIMEOUT_SECONDS = 2.0


def _try_gtts_bounded(
    clean_text: str,
    lang: str = "en",
    tld: str = "com",
    slow: bool = False,
    timeout: float = _GTTS_TIMEOUT_SECONDS,
) -> Optional[tuple[bytes, str]]:
    """Attempt gTTS within a strict wall-clock budget; back off when offline."""
    global _GTTS_BACKOFF_UNTIL
    with _GTTS_COOLDOWN_LOCK:
        if time.monotonic() < _GTTS_BACKOFF_UNTIL:
            return None

    result: dict = {}

    def _worker():
        try:
            from gtts import gTTS
            fp = io.BytesIO()
            tts = gTTS(text=clean_text, lang=lang or "en", tld=tld or "com", slow=bool(slow))
            tts.write_to_fp(fp)
            audio_bytes = fp.getvalue()
            if audio_bytes and len(audio_bytes) > 100:
                result["audio"] = (audio_bytes, "mp3")
        except Exception as exc:
            result["error"] = exc

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    thread.join(timeout=timeout)

    if thread.is_alive() or "audio" not in result:
        with _GTTS_COOLDOWN_LOCK:
            _GTTS_BACKOFF_UNTIL = time.monotonic() + _GTTS_BACKOFF_SECONDS
        if "error" in result:
            logger.debug("[TTS] gTTS unavailable (%s); backing off for %ss", result["error"], _GTTS_BACKOFF_SECONDS)
        elif thread.is_alive():
            logger.debug("[TTS] gTTS timed out after %ss; backing off for %ss", timeout, _GTTS_BACKOFF_SECONDS)
        return None

    return result["audio"]


def _run_espeak_cli(
    clean_text: str,
    lang: str = "en",
    voice_spec: Optional[str] = None,
    speed: int = 160,
    pitch: int = 50,
    amplitude: int = 120,
    word_gap: int = 1,
) -> Optional[tuple[bytes, str]]:
    """Synthesize offline WAV speech using espeak-ng or espeak CLI."""
    binary = shutil.which("espeak-ng") or shutil.which("espeak")
    if not binary:
        return None

    safe_speed = max(80, min(300, int(speed or 160)))
    safe_pitch = max(0, min(99, int(pitch if pitch is not None else 50)))
    safe_amp = max(0, min(200, int(amplitude if amplitude is not None else 120)))
    safe_gap = max(0, min(20, int(word_gap if word_gap is not None else 1)))
    chosen_voice = (voice_spec or lang or "en").strip()

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = tmp.name
        cmd = [
            binary,
            "-s", str(safe_speed),
            "-p", str(safe_pitch),
            "-a", str(safe_amp),
            "-g", str(safe_gap),
            "-v", chosen_voice,
            "-w", tmp_path,
            "--", clean_text,
        ]
        proc = subprocess.run(cmd, check=False, capture_output=True, timeout=15)
        if proc.returncode != 0 and "en-ke" in chosen_voice.lower():
            fallback_voice = chosen_voice.lower().replace("en-ke", "en-gb", 1)
            if "+" in chosen_voice:
                fallback_voice = f"en-gb+{chosen_voice.split('+', 1)[1]}"
            cmd[cmd.index("-v") + 1] = fallback_voice
            proc = subprocess.run(cmd, check=False, capture_output=True, timeout=15)
        if proc.returncode != 0:
            # Retry with base female voice if custom variant isn't present
            proc = subprocess.run(
                [binary, "-v", "en-gb+f5", "-s", str(safe_speed), "-p", str(safe_pitch), "-a", str(safe_amp), "-g", str(safe_gap), "-w", tmp_path, "--", clean_text],
                check=False,
                capture_output=True,
                timeout=15,
            )
        if proc.returncode == 0 and os.path.exists(tmp_path):
            with open(tmp_path, "rb") as f:
                wav_bytes = f.read()
            if wav_bytes.startswith(b"RIFF") and wav_bytes[8:12] == b"WAVE" and len(wav_bytes) > 44:
                return wav_bytes, "wav"
    except Exception as exc:
        logger.debug("[TTS] espeak CLI synthesis failed: %s", exc)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return None


def synthesize_simple_tts(
    message: str,
    lang: str = "en",
    voice_setting: Optional[VoiceSetting] = None,
    speaker_user=None,
) -> tuple[bytes, str]:
    """
    Lightweight Text-To-Speech generator governed by active VoiceSetting.
    Supports customizable online gTTS accents, offline espeak-ng pitch/speed/variants,
    pyttsx3 fallback, and browser-only speech mode.
    Returns: (audio_bytes, format_extension)
    """
    setting = voice_setting or VoiceSetting.get_active_for_user(speaker_user)
    clean_text = setting.build_spoken_text(message) if setting else (message or "").strip()
    if not clean_text:
        return b"", "mp3"

    engine_mode = setting.engine_mode if setting else VoiceSetting.EngineMode.OFFLINE_ESPEAK
    if engine_mode == VoiceSetting.EngineMode.BROWSER_ONLY:
        return b"", "mp3"

    gtts_lang = setting.get_gtts_lang() if setting else lang
    gtts_tld = setting.gtts_tld if setting else VoiceSetting.GTtsTldChoices.UK
    gtts_slow = bool(setting and setting.speaking_rate_wpm <= 115)

    voice_spec = setting.build_espeak_voice_spec() if setting else "en-gb+f5"
    speed = setting.speaking_rate_wpm if setting else 150
    pitch = setting.pitch if setting else 60
    amplitude = setting.get_espeak_amplitude() if setting else 160
    word_gap = setting.word_gap_ms if setting else 2

    # 1. Online gTTS when engine mode permits
    if engine_mode != VoiceSetting.EngineMode.OFFLINE_ESPEAK:
        gtts_result = _try_gtts_bounded(
            clean_text,
            lang=gtts_lang,
            tld=gtts_tld,
            slow=gtts_slow,
        )
        if gtts_result:
            return gtts_result

    # 2. Offline Linux/container speech engine: espeak-ng / espeak CLI
    espeak_result = _run_espeak_cli(
        clean_text,
        lang=gtts_lang,
        voice_spec=voice_spec,
        speed=speed,
        pitch=pitch,
        amplitude=amplitude,
        word_gap=word_gap,
    )
    if espeak_result:
        return espeak_result

    # 3. Local pyttsx3 fallback (e.g., Windows SAPI5 environments)
    tmp_path = ""
    try:
        import pyttsx3
        engine = pyttsx3.init()
        try:
            engine.setProperty("rate", speed)
            if setting:
                engine.setProperty("volume", max(0.0, min(1.0, float(setting.volume))))
        except Exception:
            pass
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = tmp.name
        engine.save_to_file(clean_text, tmp_path)
        engine.runAndWait()
        with open(tmp_path, "rb") as f:
            wav_bytes = f.read()
        if wav_bytes.startswith(b"RIFF") and wav_bytes[8:12] == b"WAVE" and len(wav_bytes) > 44:
            return wav_bytes, "wav"
    except Exception as pyttsx_err:
        logger.debug("[TTS] Local speech-engine fallback skipped or unavailable: %s", pyttsx_err)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    return b"", "mp3"


def synthesize_alert_audio(message: str, **kwargs) -> tuple[bytes, bool]:
    """Backward-compatible helper returning (audio_bytes, is_cloned=False)."""
    audio_bytes, _ = synthesize_simple_tts(
        message,
        voice_setting=kwargs.get("voice_setting"),
        speaker_user=kwargs.get("speaker_user"),
    )
    return audio_bytes, False


# ============================================================
# 🔊 PERSISTENT VOICE / TTS ALERT MODEL
# ============================================================
class VoiceAlert(models.Model):
    """
    Persistent voice alert record accompanying every notification.
    Generated using lightweight text-to-speech for fast, responsive delivery.
    """
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    source_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    speaker_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voiced_alerts",
        help_text="The user associated with this alert."
    )
    alert_config = models.ForeignKey(
        AlertConfig,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voice_alerts",
        help_text="Associated alert configuration rule."
    )
    alert_state = models.ForeignKey(
        AlertState,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voice_alerts",
        help_text="Associated alert state/dispatch event."
    )
    title = models.CharField(max_length=255, blank=True)
    message = models.TextField(help_text="Full text message voiced in this alert.")
    audio_file = models.FileField(
        upload_to="voice_alerts/notifications/",
        help_text="Persistent audio file of the voiced alert."
    )
    duration_seconds = models.FloatField(default=0.0)
    is_played = models.BooleanField(default=False)
    play_count = models.PositiveIntegerField(default=0)
    repeat_due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    repeat_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Voice Alert"
        verbose_name_plural = "Voice Alerts"
        ordering = ["-created_at"]

    def __str__(self):
        speaker = getattr(self.speaker_user, "username", "System TTS")
        return f"VoiceAlert [{speaker}]: {self.title or self.message[:40]}"

    @property
    def profile_audio_ready(self):
        if not self.audio_file or not self.audio_file.name:
            return False
        try:
            return bool(self.audio_file.storage.exists(self.audio_file.name))
        except Exception:
            return bool(self.audio_file)

    @classmethod
    def generate_persistent_voice_alert(
        cls,
        message: str,
        title: str = "",
        alert_config: Optional[AlertConfig] = None,
        alert_state: Optional[AlertState] = None,
        source_key: Optional[str] = None,
        speaker_user: Optional[User] = None,
        voice_setting: Optional[VoiceSetting] = None,
        force_regenerate: bool = False,
        **kwargs,
    ) -> Optional["VoiceAlert"]:
        """
        Generates and persistently saves a lightweight TTS voice alert for a notification.
        """
        clean_message = (message or "").strip()
        if not clean_message:
            return None

        existing = cls.objects.filter(source_key=source_key).first() if source_key else None
        if existing and existing.profile_audio_ready and not force_regenerate:
            return existing

        active_setting = voice_setting or VoiceSetting.get_active_for_user(speaker_user)
        audio_bytes, ext = synthesize_simple_tts(
            clean_message,
            voice_setting=active_setting,
            speaker_user=speaker_user,
        )

        alert_uuid = existing.uuid if existing else uuid.uuid4()
        cache_bust = f"_{int(time.time())}" if force_regenerate else ""
        filename = f"tts_alert_{alert_uuid.hex[:12]}{cache_bust}.{ext}"

        voice_alert = existing or cls(uuid=alert_uuid, source_key=source_key)
        previous_audio_name = voice_alert.audio_file.name if voice_alert.audio_file else ""
        voice_alert.speaker_user = speaker_user
        voice_alert.alert_config = alert_config
        voice_alert.alert_state = alert_state
        voice_alert.title = title or (alert_config.alert_type if alert_config else "Alert Notification")
        voice_alert.message = clean_message
        voice_alert.duration_seconds = round(max(1.0, len(clean_message.split()) * 0.4), 1)

        if audio_bytes:
            voice_alert.audio_file.save(filename, ContentFile(audio_bytes), save=False)
        elif force_regenerate:
            voice_alert.audio_file = ""

        try:
            with transaction.atomic():
                voice_alert.save()
        except IntegrityError:
            if source_key:
                if audio_bytes:
                    voice_alert.audio_file.delete(save=False)
                existing = cls.objects.filter(source_key=source_key).first()
                if existing and existing.audio_file:
                    return existing
            raise

        if previous_audio_name and previous_audio_name != voice_alert.audio_file.name:
            try:
                voice_alert.audio_file.storage.delete(previous_audio_name)
            except Exception as storage_error:
                logger.debug("[TTS] Could not remove replaced audio file: %s", storage_error)

        logger.info(f"[TTS] Created lightweight voice alert {voice_alert.uuid} (size={len(audio_bytes)} bytes)")
        return voice_alert

