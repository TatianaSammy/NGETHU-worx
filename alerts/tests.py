from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from alerts.models import VoiceAlert, VoiceSetting, synthesize_simple_tts

User = get_user_model()


class VoiceSettingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "NCWSC88001",
            "voice@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Voice",
            last_name="Tester",
            is_superuser=True,
            is_staff=True,
            is_active=True,
            must_change_password=False,
        )

    def test_voice_setting_resolution_and_validation(self):
        global_default = VoiceSetting.get_active_for_user()
        self.assertIsNotNone(global_default)
        self.assertTrue(global_default.is_default)
        self.assertEqual(global_default.engine_mode, VoiceSetting.EngineMode.OFFLINE_ESPEAK)
        self.assertEqual(global_default.language, VoiceSetting.LanguageChoices.EN_GB)
        self.assertEqual(global_default.voice_gender, VoiceSetting.GenderChoices.FEMALE)
        self.assertEqual(global_default.voice_variant, "f3")
        self.assertEqual(global_default.build_espeak_voice_spec(), "en-gb+f3")

        with patch("alerts.models._try_gtts_bounded") as mock_gtts:
            audio_bytes, ext = synthesize_simple_tts("Standard English offline alert test", voice_setting=global_default)
            mock_gtts.assert_not_called()
        self.assertEqual(ext, "wav")
        self.assertTrue(audio_bytes.startswith(b"RIFF"))

        user_pref = VoiceSetting.objects.create(
            name="Custom Personal Voice",
            user=self.user,
            engine_mode=VoiceSetting.EngineMode.OFFLINE_ESPEAK,
            language=VoiceSetting.LanguageChoices.EN_US,
            voice_gender=VoiceSetting.GenderChoices.MALE,
            voice_variant="m2",
            speaking_rate_wpm=140,
            pitch=35,
            word_gap_ms=2,
            volume=0.85,
            speech_prefix="Alert:",
            auto_voice_enabled=True,
            play_chime_before_voice=False,
        )
        self.assertEqual(VoiceSetting.get_active_for_user(self.user).pk, user_pref.pk)
        self.assertEqual(user_pref.build_espeak_voice_spec(), "en-us+m2")
        self.assertEqual(user_pref.build_spoken_text("Turbidity high"), "Alert: Turbidity high")
        client_cfg = user_pref.to_client_dict()
        self.assertEqual(client_cfg["speech_rate"], 0.88)
        self.assertEqual(client_cfg["speech_pitch"], 0.7)
        self.assertEqual(client_cfg["play_chime"], False)

        # User-specific override cannot be marked global default
        user_pref.is_default = True
        with self.assertRaises(ValidationError):
            user_pref.full_clean()

    def test_offline_synthesis_and_preview_endpoint(self):
        custom = VoiceSetting.objects.create(
            name="Offline Female Preview",
            user=self.user,
            engine_mode=VoiceSetting.EngineMode.OFFLINE_ESPEAK,
            language=VoiceSetting.LanguageChoices.EN_GB,
            voice_gender=VoiceSetting.GenderChoices.FEMALE,
            voice_variant="f3",
            speaking_rate_wpm=155,
            pitch=62,
            volume=0.9,
            speech_prefix="Attention:",
        )
        audio_bytes, ext = synthesize_simple_tts("Chlorine residual alert", voice_setting=custom)
        self.assertEqual(ext, "wav")
        self.assertTrue(audio_bytes.startswith(b"RIFF"))

        self.client.force_login(self.user)
        preview_res = self.client.get(
            "/alerts/voice-settings/preview/",
            {
                "engine_mode": "offline_espeak",
                "language": "en-gb",
                "voice_gender": "female",
                "voice_variant": "f4",
                "speaking_rate_wpm": "145",
                "pitch": "65",
                "volume": "0.8",
                "speech_prefix": "Notice:",
                "text": "Sample alert audio check.",
            },
        )
        self.assertEqual(preview_res.status_code, 200)
        self.assertEqual(preview_res["Content-Type"], "audio/wav")
        self.assertTrue(preview_res.content.startswith(b"RIFF"))

        feed_res = self.client.get("/accounts/notifications/")
        self.assertEqual(feed_res.status_code, 200)
        feed_data = feed_res.json()
        self.assertIn("voice_settings", feed_data)
        self.assertEqual(feed_data["voice_settings"]["name"], "Offline Female Preview")
        self.assertEqual(feed_data["voice_settings"]["voice_variant"], "f3")

        admin_res = self.client.get("/admin/alerts/voicesetting/")
        self.assertEqual(admin_res.status_code, 200)
        admin_add = self.client.get("/admin/alerts/voicesetting/add/")
        self.assertEqual(admin_add.status_code, 200)
        self.assertIn("Test Server Voice", admin_add.content.decode())

        dash_res = self.client.get("/alerts/")
        self.assertEqual(dash_res.status_code, 200)
        dash_html = dash_res.content.decode()
        self.assertIn("Persistent voice queue", dash_html)
        self.assertIn("/admin/alerts/voicealert/", dash_html)
        self.assertIn("/admin/alerts/voicesetting/", dash_html)

    def test_direct_media_voice_alert_serving(self):
        from alerts.models import VoiceAlert

        va = VoiceAlert.objects.exclude(audio_file="").order_by("-id").first()
        if va and va.audio_file:
            self.client.force_login(self.user)
            res = self.client.get(va.audio_file.url)
            self.assertEqual(res.status_code, 200)

    def test_single_offline_voice_feed_synchronously_populates_wav_url(self):
        sample_alerts = [
            {
                "id": "ca_workflow_alert_999999",
                "type": "ca_workflow_alert",
                "title": "Sample workflow alert",
                "message": "Chlorine batch check ready for review.",
                "acknowledged": False,
                "timestamp": "2026-12-04T06:00:00+03:00",
                "can_acknowledge": True,
            }
        ]
        self.client.force_login(self.user)
        created_audio_name = None
        try:
            with patch("ca.services.alerts_service.ChemicalAlertsService.get_user_alerts", return_value=sample_alerts):
                feed_res = self.client.get("/accounts/notifications/")
            self.assertEqual(feed_res.status_code, 200)
            payload = feed_res.json()
            self.assertEqual(payload["voice_settings"]["engine_mode"], "offline_espeak")
            self.assertEqual(payload["voice_settings"]["language"], "en-gb")
            self.assertEqual(len(payload["alerts"]), 1)
            alert = payload["alerts"][0]
            self.assertIsNotNone(alert["voice_url"])
            self.assertTrue(alert["voice_url"].endswith(".wav"))
            va = VoiceAlert.objects.filter(source_key="ca-workflow:999999").first()
            if va and va.audio_file:
                created_audio_name = va.audio_file.name
            media_res = self.client.get(alert["voice_url"])
            self.assertEqual(media_res.status_code, 200)
            audio_bytes = b"".join(media_res.streaming_content) if getattr(media_res, "streaming", False) else media_res.content
            self.assertTrue(audio_bytes.startswith(b"RIFF"))
        finally:
            if created_audio_name:
                VoiceAlert._meta.get_field("audio_file").storage.delete(created_audio_name)
