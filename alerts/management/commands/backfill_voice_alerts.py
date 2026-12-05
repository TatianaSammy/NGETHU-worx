from django.core.management.base import BaseCommand

from alerts.models import AlertState, VoiceAlert


class Command(BaseCommand):
    help = "Generate persistent offline/online TTS audio files for active notifications missing audio."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=200,
            help="Maximum number of active VoiceAlert rows to backfill.",
        )

    def handle(self, *args, **options):
        limit = max(1, int(options["limit"] or 200))
        generated = 0
        skipped = 0
        failed = 0

        from ca.models import ChemicalWorkflowAlert

        # 1. Active CA workflow alerts missing ready audio
        ca_alerts = ChemicalWorkflowAlert.objects.filter(
            acknowledged_at__isnull=True,
        ).order_by("-created_at")[:limit]

        for ca_alert in ca_alerts:
            source_key = f"ca-workflow:{ca_alert.pk}"
            existing = VoiceAlert.objects.filter(source_key=source_key).first()
            if existing and existing.profile_audio_ready:
                skipped += 1
                continue
            voice_text = f"{ca_alert.title}. {ca_alert.message}".strip()
            va = VoiceAlert.generate_persistent_voice_alert(
                message=voice_text,
                title=ca_alert.title,
                source_key=source_key,
                alert_config=getattr(existing, "alert_config", None),
                speaker_user=ca_alert.recipient,
            )
            if va and va.profile_audio_ready:
                generated += 1
            else:
                failed += 1

        # 2. Active AlertState rows missing ready audio
        states = AlertState.objects.filter(
            state__in=(
                AlertState.StateChoices.QUEUED,
                AlertState.StateChoices.SENT,
                AlertState.StateChoices.ESCALATED,
            )
        ).select_related("alert_config").order_by("-updated_at")[:limit]

        for state in states:
            source_key = f"alert-state:{state.pk}"
            existing = VoiceAlert.objects.filter(
                alert_state=state,
            ).order_by("-created_at").first()
            if existing and existing.profile_audio_ready:
                skipped += 1
                continue
            body = state.message or f"Alert state {state.state} for {state.instance_ref}"
            title = state.title or (state.alert_config.alert_type if state.alert_config else "System Alert Notification")
            va = VoiceAlert.generate_persistent_voice_alert(
                message=body,
                title=title,
                alert_config=state.alert_config,
                alert_state=state,
                source_key=source_key,
            )
            if va and va.profile_audio_ready:
                generated += 1
            else:
                failed += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Voice backfill complete: generated={generated}, skipped={skipped}, failed={failed}"
            )
        )
