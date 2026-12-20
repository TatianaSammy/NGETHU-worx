"""Tests for account-scoped authentication and Axes lockout isolation."""

from __future__ import annotations

from axes.conf import settings as axes_settings
from axes.models import AccessAttempt
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from accounts.utils import axes_normalize_username, lockout_response
from core.models import SystemConfiguration


User = get_user_model()


class AccountOnlyAxesIsolationTests(TestCase):
    """Ensure lockouts apply strictly per username and never per workstation/IP."""

    SHARED_WORKSTATION_IP = "10.244.1.88"
    TEST_PASSWORD = "QadTestPassword!2026"

    def setUp(self) -> None:
        super().setUp()
        domain = (SystemConfiguration.current().email_domain or "nairobiwater.co.ke").lower()
        AccessAttempt.objects.filter(
            username__in=["NCWSC99001", "NCWSC99002"]
        ).delete()
        self.user_a = User.objects.create_user(
            username="NCWSC99001",
            email=f"ncwsc99001@{domain}",
            password=self.TEST_PASSWORD,
            email_verified=True,
            is_active=True,
        )
        self.user_b = User.objects.create_user(
            username="NCWSC99002",
            email=f"ncwsc99002@{domain}",
            password=self.TEST_PASSWORD,
            email_verified=True,
            is_active=True,
        )
        group = Group.objects.order_by("id").first() or Group.objects.create(name="ANALYST")
        self.user_a.groups.add(group)
        self.user_b.groups.add(group)

    def tearDown(self) -> None:
        AccessAttempt.objects.filter(
            username__in=["NCWSC99001", "NCWSC99002"]
        ).delete()
        super().tearDown()

    def test_axes_configured_for_username_only_never_ip(self) -> None:
        self.assertEqual(list(axes_settings.AXES_LOCKOUT_PARAMETERS), ["username"])
        self.assertNotIn("ip_address", axes_settings.AXES_LOCKOUT_PARAMETERS)
        self.assertTrue(axes_settings.AXES_RESET_ON_SUCCESS)
        self.assertTrue(axes_settings.AXES_NEVER_LOCKOUT_GET)
        self.assertEqual(
            axes_settings.AXES_USERNAME_CALLABLE,
            "accounts.utils.axes_normalize_username",
        )
        self.assertEqual(
            axes_settings.AXES_LOCKOUT_CALLABLE,
            "accounts.utils.lockout_response",
        )

    def test_axes_normalize_username_and_lockout_response(self) -> None:
        rf = RequestFactory()
        req_ajax = rf.post(
            "/accounts/login/",
            {"username": "  ncwsc99001 "},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(
            axes_normalize_username(req_ajax, {"username": " ncwsc99001 "}),
            "NCWSC99001",
        )

        ajax_resp = lockout_response(req_ajax, credentials={"username": "ncwsc99001"})
        self.assertEqual(ajax_resp.status_code, 429)
        self.assertEqual(ajax_resp["Content-Type"], "application/json")

        req_html = rf.post("/accounts/login/", {"username": "ncwsc99001"})
        html_resp = lockout_response(req_html, credentials={"username": "ncwsc99001"})
        self.assertEqual(html_resp.status_code, 429)
        self.assertIn("NCWSC99001", html_resp.content.decode("utf-8"))

    def test_failed_logins_lock_only_target_account_never_shared_workstation_ip(self) -> None:
        login_url = reverse("accounts:login")
        client = Client()
        shared_headers = {
            "REMOTE_ADDR": self.SHARED_WORKSTATION_IP,
            "HTTP_X_FORWARDED_FOR": self.SHARED_WORKSTATION_IP,
            "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
        }

        limit = int(axes_settings.AXES_FAILURE_LIMIT)
        for idx in range(limit):
            # Mix case to confirm username normalization tracks one user record.
            attempted_username = "ncwsc99001" if idx % 2 == 0 else "NCWSC99001"
            resp = client.post(
                login_url,
                {"username": attempted_username, "password": "WrongPassword!999"},
                **shared_headers,
            )
            self.assertIn(resp.status_code, (401, 403, 429))

        # Target account is now locked even with the correct password.
        locked_resp = client.post(
            login_url,
            {"username": "NCWSC99001", "password": self.TEST_PASSWORD},
            **shared_headers,
        )
        self.assertEqual(locked_resp.status_code, 429)
        locked_payload = locked_resp.json()
        self.assertFalse(locked_payload["success"])
        self.assertEqual(locked_payload["code"], "account_locked")
        self.assertEqual(locked_payload["locked_username"], "NCWSC99001")

        # GET login page from the same shared IP must never be locked.
        get_resp = client.get(
            login_url,
            REMOTE_ADDR=self.SHARED_WORKSTATION_IP,
            HTTP_X_FORWARDED_FOR=self.SHARED_WORKSTATION_IP,
        )
        self.assertEqual(get_resp.status_code, 200)

        # A colleague on the exact same shared IP logs in cleanly after 1 bad attempt + 1 good attempt.
        bad_b = client.post(
            login_url,
            {"username": "NCWSC99002", "password": "WrongPassword!999"},
            **shared_headers,
        )
        self.assertEqual(bad_b.status_code, 403)
        self.assertTrue(AccessAttempt.objects.filter(username="NCWSC99002").exists())

        good_b = client.post(
            login_url,
            {"username": "NCWSC99002", "password": self.TEST_PASSWORD},
            **shared_headers,
        )
        self.assertEqual(good_b.status_code, 200)
        good_payload = good_b.json()
        self.assertTrue(good_payload["success"])

        # Successful login clears AccessAttempt for User B, while User A stays isolated.
        self.assertFalse(AccessAttempt.objects.filter(username="NCWSC99002").exists())
