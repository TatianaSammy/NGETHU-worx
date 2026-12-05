"""DRF ViewSets for the alerts app."""

from __future__ import annotations

import logging
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone
from django.db.models import Q
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.views.decorators.http import require_GET

from core.engine.super_user import SuperUserEngine
from .models import (
    AlertTemplate,
    AlertCategory,
    AlertConfig,
    AlertState,
    AlertNotification,
    VoiceAlert,
    AlarmAcknowledgment,
    AlertLog,
    UserAlertPreference,
    VoiceSetting,
    synthesize_simple_tts,
)
from .serializers import (
    AlertTemplateSerializer,
    AlertCategorySerializer,
    AlertConfigSerializer,
    AlertStateSerializer,
    AlertNotificationSerializer,
    VoiceAlertSerializer,
    AlarmAcknowledgmentSerializer,
    AlertLogSerializer,
    UserAlertPreferenceSerializer,
    VoiceSettingSerializer,
)
from .engine import AlertEngine

logger = logging.getLogger(__name__)


class AlertNotificationViewSet(viewsets.ModelViewSet):
    """Inbox and outbox records for alert notifications."""

    serializer_class = AlertNotificationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = AlertNotification.objects.select_related(
            "recipient",
            "alert_state",
            "alert_state__alert_config",
        )
        if not SuperUserEngine.is_superuser(user):
            qs = qs.filter(recipient=user)
        status_filter = self.request.query_params.get("delivery_status")
        if status_filter:
            qs = qs.filter(delivery_status=status_filter)
        unread_only = self.request.query_params.get("unread")
        if unread_only and unread_only.lower() in ("true", "1"):
            qs = qs.filter(acknowledged_at__isnull=True)
        return qs.order_by("-created_at")

    @action(detail=True, methods=["post"])
    def acknowledge(self, request, pk=None):
        notification = self.get_object()
        now = timezone.now()
        notification.acknowledged_at = now
        notification.save(update_fields=["acknowledged_at", "updated_at"])

        # Also delegate to the central engine to ensure state, logs, and repeats update
        engine_res = AlertEngine.acknowledge_alert(
            user=request.user,
            alert_state_id=notification.alert_state_id,
            notes=request.data.get("notes"),
        )
        return Response({
            "success": True,
            "notification_id": notification.pk,
            "engine_result": engine_res,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        notification = self.get_object()
        from .tasks import deliver_alert_notification
        deliver_alert_notification.delay(notification.pk)
        return Response({
            "success": True,
            "message": f"Delivery retried for notification {notification.pk}.",
        }, status=status.HTTP_200_OK)


class AlertStateViewSet(viewsets.ModelViewSet):
    """Lifecycle and escalation states of alerts."""

    serializer_class = AlertStateSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = AlertState.objects.select_related(
            "alert_config",
            "alert_config__template",
            "alert_config__category",
        ).prefetch_related("notifications")
        if not SuperUserEngine.is_superuser(user):
            user_plant = getattr(user, "assigned_treatment_plant_id", None)
            if user_plant:
                qs = qs.filter(
                    Q(geo_context__plant_id=str(user_plant))
                    | Q(geo_context__plant_id__isnull=True)
                    | Q(notifications__recipient=user)
                ).distinct()
            else:
                qs = qs.filter(notifications__recipient=user).distinct()
        state_filter = self.request.query_params.get("state")
        if state_filter:
            qs = qs.filter(state=state_filter)
        priority_filter = self.request.query_params.get("priority")
        if priority_filter:
            qs = qs.filter(priority=priority_filter)
        return qs.order_by("-created_at")

    @action(detail=True, methods=["post"])
    def acknowledge(self, request, pk=None):
        state = self.get_object()
        result = AlertEngine.acknowledge_alert(
            user=request.user,
            alert_state_id=state.pk,
            notes=request.data.get("notes"),
        )
        status_code = status.HTTP_200_OK if result.get("success") else status.HTTP_400_BAD_REQUEST
        return Response(result, status=status_code)

    @action(detail=True, methods=["post"])
    def escalate(self, request, pk=None):
        state = self.get_object()
        task_id = AlertEngine.escalate_state(state.pk, force=True)
        return Response({
            "success": True,
            "message": f"Escalation dispatched for alert state {state.pk}.",
            "task_id": str(task_id),
        }, status=status.HTTP_200_OK)


class AlertConfigViewSet(viewsets.ModelViewSet):
    """Rules and threshold configurations for automated alerts."""

    serializer_class = AlertConfigSerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset = AlertConfig.objects.select_related(
        "category",
        "template",
        "escalate_to",
    ).prefetch_related(
        "recipients",
        "target_sections",
        "target_groups",
        "target_treatment_plants",
    ).order_by("alert_type")


class AlertTemplateViewSet(viewsets.ModelViewSet):
    """Templates defining alert subject, body, and voiceover settings."""

    serializer_class = AlertTemplateSerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset = AlertTemplate.objects.all().order_by("name")


class AlertCategoryViewSet(viewsets.ModelViewSet):
    """Classification taxonomy for alert streams."""

    serializer_class = AlertCategorySerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset = AlertCategory.objects.select_related("parent").order_by("name")


class VoiceAlertViewSet(viewsets.ModelViewSet):
    """Persistent synthesized voice alerts."""

    serializer_class = VoiceAlertSerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset = VoiceAlert.objects.select_related(
        "alert_config",
        "alert_state",
        "speaker_user",
    ).order_by("-created_at")

    @action(detail=True, methods=["post"])
    def mark_played(self, request, pk=None):
        voice_alert = self.get_object()
        voice_alert.is_played = True
        voice_alert.play_count += 1
        voice_alert.save(update_fields=["is_played", "play_count"])
        return Response({
            "success": True,
            "is_played": True,
            "play_count": voice_alert.play_count,
        }, status=status.HTTP_200_OK)


class AlarmAcknowledgmentViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only audit trail of acknowledged alarms."""

    serializer_class = AlarmAcknowledgmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset = AlarmAcknowledgment.objects.select_related("user", "content_type").order_by("-timestamp")


class AlertLogViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only audit log of alert triggers and actions."""

    serializer_class = AlertLogSerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset = AlertLog.objects.select_related("alert", "content_type").order_by("-timestamp")


class UserAlertPreferenceViewSet(viewsets.ModelViewSet):
    """Per-user channel routing and notification preferences."""

    serializer_class = UserAlertPreferenceSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if SuperUserEngine.is_superuser(user):
            return UserAlertPreference.objects.select_related("user").order_by("user__username")
        return UserAlertPreference.objects.filter(user=user).select_related("user")

    @action(detail=False, methods=["get", "post", "patch"])
    def my_preferences(self, request):
        pref, _ = UserAlertPreference.objects.get_or_create(user=request.user)
        if request.method in ["POST", "PATCH"]:
            serializer = self.get_serializer(pref, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data, status=status.HTTP_200_OK)
        serializer = self.get_serializer(pref)
        return Response(serializer.data, status=status.HTTP_200_OK)


class VoiceSettingViewSet(viewsets.ModelViewSet):
    """Manage customizable TTS and notification voice profiles."""

    serializer_class = VoiceSettingSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = VoiceSetting.objects.select_related("user")
        if SuperUserEngine.is_superuser(user):
            return qs.order_by("-is_default", "user__username", "name")
        return qs.filter(Q(user=user) | Q(user__isnull=True, is_active=True))

    @action(detail=False, methods=["get"])
    def active(self, request):
        setting = VoiceSetting.get_active_for_user(request.user)
        if not setting:
            return Response(VoiceSetting.default_client_dict(), status=status.HTTP_200_OK)
        return Response(self.get_serializer(setting).data, status=status.HTTP_200_OK)


def _clamp_int(val, default, lo, hi):
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def _clamp_float(val, default, lo, hi):
    try:
        return max(lo, min(hi, float(val)))
    except (TypeError, ValueError):
        return default


@login_required
@require_GET
def voice_setting_preview(request):
    """Synthesize a live sample audio clip using query params or active VoiceSetting."""
    setting_id = (request.GET.get("setting_id") or "").strip()
    base = (
        VoiceSetting.objects.filter(pk=setting_id).first()
        if setting_id.isdecimal()
        else VoiceSetting.get_active_for_user(request.user)
    )
    preview_setting = VoiceSetting(
        name=(base.name if base else "Preview Voice"),
        engine_mode=request.GET.get("engine_mode") or (base.engine_mode if base else VoiceSetting.EngineMode.AUTO),
        language=request.GET.get("language") or (base.language if base else VoiceSetting.LanguageChoices.EN_GB),
        gtts_tld=request.GET.get("gtts_tld") or (base.gtts_tld if base else VoiceSetting.GTtsTldChoices.UK),
        voice_gender=request.GET.get("voice_gender") or (base.voice_gender if base else VoiceSetting.GenderChoices.FEMALE),
        voice_variant=request.GET.get("voice_variant") if "voice_variant" in request.GET else (base.voice_variant if base else ""),
        browser_voice_name=request.GET.get("browser_voice_name") or (base.browser_voice_name if base else ""),
        speaking_rate_wpm=_clamp_int(request.GET.get("speaking_rate_wpm"), base.speaking_rate_wpm if base else 160, 80, 300),
        pitch=_clamp_int(request.GET.get("pitch"), base.pitch if base else 50, 0, 99),
        word_gap_ms=_clamp_int(request.GET.get("word_gap_ms"), base.word_gap_ms if base else 1, 0, 20),
        volume=_clamp_float(request.GET.get("volume"), base.volume if base else 1.0, 0.0, 1.0),
        speech_prefix=request.GET.get("speech_prefix") if "speech_prefix" in request.GET else (base.speech_prefix if base else ""),
    )
    sample_text = (request.GET.get("text") or "").strip() or (
        "This is a sample notification from Nairobi Water Quality Assurance Lab."
    )
    audio_bytes, ext = synthesize_simple_tts(sample_text, voice_setting=preview_setting)
    if not audio_bytes:
        return HttpResponse(status=204)
    content_type = "audio/wav" if ext == "wav" else "audio/mpeg"
    resp = HttpResponse(audio_bytes, content_type=content_type)
    resp["Cache-Control"] = "no-store, max-age=0"
    return resp
