import logging
import re
from django.shortcuts import render, redirect
from django.conf import settings
from django.contrib.auth import authenticate, login as auth_login, get_user_model
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from django.middleware.csrf import get_token
from django.views import View
from django.http import JsonResponse
from django.urls import reverse
from .utils import get_user_landing_url


logger = logging.getLogger(__name__)
User = get_user_model()


@method_decorator(ensure_csrf_cookie, name="dispatch")
class LoginView(View):
    template_name = "accounts/login.html"

    max_failed_attempts = getattr(settings, "MAX_FAILED_LOGIN_ATTEMPTS", 5)

    def dispatch(self, request, *args, **kwargs):
        self.group_map = self._load_group_map()
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        get_token(request)  # 🔥 FORCE CSRF COOKIE

        if request.user.is_authenticated:
            if self._password_change_required(request.user):
                return redirect("accounts:change_password")
            return redirect(get_user_landing_url(request.user))

        reason = request.GET.get("reason", "")
        error_msg = ""
        feedback_level = "info"
        if reason == "logged_out":
            error_msg = "Your session has ended. Sign in again to continue."
        elif request.GET.get("password_reset") == "success":
            error_msg = "Your password has been reset. Sign in with your new password."
            feedback_level = "success"

        min_username_length, min_password_length = self._credential_thresholds()

        response = render(request, self.template_name, {
            "error": error_msg,
            "feedback_level": feedback_level,
            "login_min_username_length": min_username_length,
            "login_min_password_length": min_password_length,
            "login_username_pattern": self._username_pattern(),
        })
        return self._disable_login_caching(response)

    def post(self, request):
        is_ajax = self._is_ajax(request)

        username = (request.POST.get("username") or "").strip().upper()
        password = request.POST.get("password") or ""

        min_username_length, min_password_length = self._credential_thresholds()
        if not re.fullmatch(self._username_pattern(), username):
            return self._fail(request, username, "Invalid username", is_ajax, severity="warning")

        if (
            len(username) < min_username_length
            or len(username) > 10
            or len(password) < min_password_length
        ):
            return self._fail(
                request,
                username,
                "Enter a complete username and a password that meets the configured minimum length.",
                is_ajax,
                severity="warning",
            )

        user = authenticate(request, username=username, password=password)

        if user is None:
            return self._handle_failed_login(request, username, is_ajax)

        validation_error = self._validate_user(user)
        if validation_error:
            return self._fail(
                request, username, validation_error, is_ajax, severity="warning"
            )

        auth_login(request, user)
        self._initialize_session(request, user)

        request.session.save()

        password_change_required = self._password_change_required(user)
        redirect_url = (
            reverse("accounts:change_password")
            if password_change_required
            else get_user_landing_url(user)
        )

        logger.info(
            "LOGIN_SUCCESS user=%s ip=%s groups=%s",
            username,
            self._ip(request),
            self._validated_group_names,
        )

        if is_ajax:
            response = JsonResponse({
                "success": True,
                "redirect": redirect_url,
                "password_change_required": password_change_required,
            })
            return self._disable_login_caching(response)

        return self._disable_login_caching(redirect(redirect_url))

    @staticmethod
    def _password_change_required(user):
        checker = getattr(user, "require_password_change", None)
        return bool(checker()) if callable(checker) else bool(
            getattr(user, "must_change_password", False)
        )

    @staticmethod
    def _credential_thresholds():
        from core.models import SystemConfiguration

        config = SystemConfiguration.current()
        username_length = len(config.pf_prefix or "") + int(config.pf_length or 0)
        return max(1, username_length), max(8, int(config.password_min_length or 0))

    @staticmethod
    def _username_pattern():
        import re
        from core.models import SystemConfiguration

        config = SystemConfiguration.current()
        prefix = re.escape((config.pf_prefix or "").strip().upper())
        digits = max(1, int(config.pf_length or 0))
        return rf"^{prefix}\d{{{digits}}}$"

    def _initialize_session(self, request, user):
        request.session.set_expiry(settings.SESSION_COOKIE_AGE)
        request.session.update({
            "user_id": user.pk,
            "username": user.username,
            "login_ts": timezone.now().timestamp(),
            "primary_group": self._primary_group(user),
        })
        user.failed_login_attempts = 0
        user.is_locked = False
        user.save(update_fields=["failed_login_attempts", "is_locked"])


    def _handle_failed_login(self, request, username, is_ajax):
        error = "Invalid credentials"

        try:
            user = User.objects.get(username=username)

            user.increment_failed_login_attempts()

            if user.failed_login_attempts >= self.max_failed_attempts:
                user.is_locked = True
                user.save(update_fields=["is_locked"])
                error = "Account locked due to repeated attempts"

        except User.DoesNotExist:
            pass

        logger.warning("LOGIN_FAILED user=%s ip=%s", username, self._ip(request))

        return self._fail(request, username, error, is_ajax)

    def _validate_user(self, user):
        if user is None:
            return "Authentication failed"

        try:
            if getattr(user, "is_locked", False):
                logger.warning(
                    "VALIDATION_LOCKED user=%s",
                    user.username,
                )
                return "Account locked"

            if not user.is_active:
                logger.warning(
                    "VALIDATION_INACTIVE user=%s",
                    user.username,
                )
                return "Account inactive"

            if self._password_change_required(user):
                logger.info("VALIDATION_PASSWORD_CHANGE_REQUIRED user=%s", user.username)
                self._validated_group_names = self._groups(user)
                return None

            groups = self._groups(user)
            self._validated_group_names = groups

            if user.is_superuser:
                logger.info(
                    "VALIDATION_SUPERUSER user=%s",
                    user.username,
                )
                return None

            if not groups:
                logger.warning(
                    "VALIDATION_NO_GROUPS user=%s",
                    user.username,
                )
                return "No group assigned"

            matched_groups = [
                g for g in groups
                if g in self.group_map
            ]

            if not matched_groups:
                logger.warning(
                    "VALIDATION_NO_MAPPING user=%s groups=%s",
                    user.username,
                    groups,
                )
                return "No dashboard mapping found"

            logger.info(
                "VALIDATION_SUCCESS user=%s groups=%s",
                user.username,
                matched_groups,
            )

            return None

        except Exception as exc:
            logger.exception(
                "VALIDATION_ERROR user=%s error=%s",
                getattr(user, "username", "unknown"),
                exc,
            )
            return "Unable to validate account"

    def _groups(self, user):
        try:
            groups = [
                str(name).strip().upper()
                for name in user.groups.values_list(
                    "name",
                    flat=True,
                )
            ]

            return sorted(
                list(set(groups))
            )

        except Exception as exc:
            logger.exception(
                "GROUP_FETCH_ERROR user=%s error=%s",
                getattr(
                    user,
                    "username",
                    "unknown",
                ),
                exc,
            )
            return []

    def _primary_group(self, user):
        groups = getattr(self, "_validated_group_names", None)
        if groups is None:
            groups = self._groups(user)

        return (
            groups[0]
            if groups
            else "GENERAL"
        )

    def _load_group_map(self):
        raw = getattr(
            settings,
            "LOGIN_GROUP_REDIRECT_MAP",
            {},
        ) or {}

        normalized = {}

        for group, target in raw.items():
            group_key = (
                str(group)
                .strip()
                .upper()
            )

            target_value = (
                str(target).strip()
                if target
                else ""
            )

            if not target_value:
                logger.warning(
                    "GROUP_MAPPING_SKIPPED group=%s",
                    group_key,
                )
                continue

            normalized[group_key] = target_value

        logger.info(
            "GROUP_MAPPINGS_LOADED count=%s",
            len(normalized),
        )

        return normalized

    def _fail(self, request, username, error, is_ajax, severity="error"):
        error_text = str(error)
        severity = severity if severity in {"error", "warning", "info"} else "error"

        logger.warning(
            "LOGIN_ERROR user=%s ip=%s error=%s",
            username,
            self._ip(request),
            error_text,
        )

        payload = {
            "success": False,
            "error": error_text,
            "severity": severity,
            "timestamp": timezone.now().isoformat(),
        }

        if is_ajax:
            response = JsonResponse(
                payload,
                status=403,
            )
            return self._disable_login_caching(response)

        min_username_length, min_password_length = self._credential_thresholds()
        response = render(
            request,
            self.template_name,
            {
                "username": "",
                "error": error_text,
                "feedback_level": severity,
                "login_min_username_length": min_username_length,
                "login_min_password_length": min_password_length,
                "login_username_pattern": self._username_pattern(),
            },
            status=403,
        )
        return self._disable_login_caching(response)

    @staticmethod
    def _disable_login_caching(response):
        response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        return response

    def _is_ajax(self, request):
        return (
                request.headers.get(
                    "X-Requested-With"
                )
                == "XMLHttpRequest"
        )

    def _ip(self, request):
        xff = request.META.get(
            "HTTP_X_FORWARDED_FOR"
        )

        if xff:
            return (
                xff.split(",")[0]
                .strip()
            )

        x_real_ip = request.META.get(
            "HTTP_X_REAL_IP"
        )

        if x_real_ip:
            return x_real_ip.strip()

        return (
                request.META.get(
                    "REMOTE_ADDR"
                )
                or "unknown"
        )
