from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.utils import timezone
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.deprecation import MiddlewareMixin
import logging

# Custom User model
CustomUser = get_user_model()

# Configure logging
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.DEBUG)

class PasswordChangeMiddleware(MiddlewareMixin):
    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not user.is_authenticated:
            return None

        must_change = getattr(user, "require_password_change", None)
        if callable(must_change):
            must_change = must_change()
        if not must_change:
            return None

        match = getattr(request, "resolver_match", None)
        if match and match.view_name in {
            "accounts:change_password",
            "accounts:logout",
            "logout",
        }:
            return None

        static_url = getattr(settings, "STATIC_URL", "/static/")
        if static_url and request.path.startswith(static_url):
            return None

        logger.info("Forced password change required user=%s", user.username)
        if "application/json" in request.headers.get("Accept", "") or request.path.startswith("/api/"):
            return JsonResponse(
                {
                    "detail": "A password change is required before continuing.",
                    "password_change_required": True,
                    "password_change_url": reverse("accounts:change_password"),
                },
                status=403,
            )
        return redirect(reverse("accounts:change_password"))

    @staticmethod
    def is_password_expired(user):
        checker = getattr(user, "is_password_expired", None)
        if callable(checker):
            return bool(checker())
        password_last_set = getattr(user, "password_last_set", None)
        if not password_last_set:
            return False
        return timezone.now() > password_last_set + timezone.timedelta(days=30)
