#accounts/authViews.py
import logging
from urllib.parse import urljoin

from django.conf import settings
from django.utils import timezone
from django.urls import reverse_lazy
from django.core.mail import EmailMultiAlternatives
from django.core.exceptions import ValidationError
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.contrib.auth import (authenticate, login as auth_login,logout as auth_logout, get_user_model, update_session_auth_hash,)
from core.models import SystemConfiguration
from django.core.exceptions import PermissionDenied, ImproperlyConfigured
from django.shortcuts import resolve_url
from django.views import View
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout, get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.password_validation import validate_password
from CompanyInfo.context_processors import company_context
from CompanyInfo.models import CompanyInfo
from .models import CustomUser
from .password_policy import apply_password_reset
from .utils import get_user_landing_url
from core.models import validate_pf_number, validate_mobile_number, validate_password_strength
from django.urls import reverse, reverse_lazy, NoReverseMatch
from django.contrib import messages
import logging


logger = logging.getLogger(__name__)
User = get_user_model()


def get_company_context(request=None):
    return company_context(request)

def get_config():
    from core.models import SystemConfiguration
    return SystemConfiguration.objects.get_or_create(pk=1)[0]


# =========================================================
# HELPERS
# =========================================================
def get_client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


def _password_version(user):
    value = getattr(user, "password_last_set", None)
    return value.isoformat() if value else ""


def _password_reset_email_branding(request=None):
    """Return compact company branding without embedding email attachments."""
    try:
        company = CompanyInfo.get_solo()
    except Exception:
        logger.exception("Could not load company branding for the password reset email")
        company = None
    company_name = (
        (company.name or "").strip()
        if company
        else ""
    ) or "Nairobi City Water & Sewerage Company"
    company_motto = (
        (company.motto or "").strip()
        if company
        else ""
    ) or "Enabling Quality Living"
    logo_url = ""
    if company and company.logo:
        try:
            logo_path = company.logo.url
            if logo_path.startswith(("https://", "http://")):
                logo_url = logo_path
            else:
                public_origin = getattr(settings, "PUBLIC_ORIGIN", "").strip().rstrip("/")
                if public_origin:
                    logo_url = urljoin(f"{public_origin}/", logo_path.lstrip("/"))
                elif request is not None:
                    logo_url = request.build_absolute_uri(logo_path)
        except Exception:
            logger.exception("Could not prepare the company logo URL for the password reset email")

    return {
        "company_name": company_name,
        "company_motto": company_motto,
        "company_logo_url": logo_url,
    }


# =========================================================
# CHECK USERNAME
# =========================================================


class CheckUsernameView(View):
    @method_decorator(csrf_exempt)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def post(self, request):
        username = request.POST.get("username", "").strip().upper()
        exists = CustomUser.objects.filter(username=username).exists()
        return JsonResponse({"exists": exists})



# =========================================================
# RESET PASSWORD REQUEST  (10-minute expiring signed token)
# =========================================================
class ResetPasswordRequestView(View):
    """
    Accepts AJAX POST with ``username``.
    Looks up the user, generates a signed token (10-min TTL),
    builds a reset URL, and dispatches an HTML email.
    """

    RESET_TOKEN_MAX_AGE = 600  # 10 minutes in seconds

    @method_decorator(csrf_exempt)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def post(self, request):
        username = request.POST.get("username", "").strip().upper()

        if not username:
            return JsonResponse(
                {"success": False, "message": "Enter a valid username."},
                status=400,
            )

        try:
            validate_pf_number(username)
        except ValidationError:
            return JsonResponse(
                {
                    "success": False,
                    "message": "Enter a valid username in the required format.",
                },
                status=400,
            )

        user = CustomUser.objects.filter(username=username).first()
        if not user:
            logger.info("Password reset requested for unknown username=%s", username)
            return JsonResponse(
                {"success": False, "message": "No account was found for that username."},
                status=404,
            )
        if not user.email:
            logger.warning("Password reset requested for user without email=%s", user.username)
            return JsonResponse(
                {
                    "success": False,
                    "message": "An account exists for this username, but it has no registered email address.",
                },
                status=409,
            )

        # ── Build signed token with timestamp ──
        from django.core.signing import TimestampSigner
        signer = TimestampSigner()
        token = signer.sign_object({
            "user_id": str(user.pk),
            "password_version": _password_version(user),
        }, compress=True)

        reset_path = reverse("accounts:password_reset_confirm", kwargs={"token": token})
        public_origin = getattr(settings, "PUBLIC_ORIGIN", "")
        if public_origin:
            reset_url = f"{public_origin.rstrip('/')}/{reset_path.lstrip('/')}"
        else:
            reset_url = request.build_absolute_uri(reset_path)

        # ── Render email ──
        from django.template.loader import render_to_string
        context = {
            "user": user,
            "reset_url": reset_url,
            "expiry_minutes": self.RESET_TOKEN_MAX_AGE // 60,
        }
        branding = _password_reset_email_branding(request)
        context.update(branding)
        html_message = render_to_string("accounts/emails/password_reset_email.html", context)
        plain_message = (
            f"Hello {user.get_full_name() or user.username},\n\n"
            "Use the Reset Password button in this email to choose a new password.\n"
            f"It expires in {self.RESET_TOKEN_MAX_AGE // 60} minutes.\n\n"
            "If you did not request this, ignore this message."
        )

        try:
            email = EmailMultiAlternatives(
                subject="Reset your NCWSC password",
                body=plain_message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[user.email],
            )
            email.attach_alternative(html_message, "text/html")
            sent_count = email.send(fail_silently=False)
            if not sent_count:
                raise RuntimeError("Email backend did not accept the reset message")
            logger.info("Password reset email sent for user=%s", user.username)
        except Exception as e:
            logger.error("Password reset email failed for user=%s: %s", user.username, e)
            return JsonResponse(
                {
                    "success": False,
                    "message": "Unable to send reset instructions right now. Try again later.",
                },
                status=503,
            )

        return JsonResponse(
            {
                "success": True,
                "message": "Account found. Password reset instructions have been sent to the registered email address.",
            }
        )


# =========================================================
# PASSWORD RESET CONFIRM  (token-validated form)
# =========================================================
class PasswordResetConfirmView(View):
    """
    GET  – Validates the signed token (10-min TTL), renders the new-password form.
    POST – Validates token again, applies the new password.
    """

    template_name = "accounts/password_reset_confirm.html"
    RESET_TOKEN_MAX_AGE = 600  # 10 minutes

    def _unsign_token(self, token):
        """Return (user_pk, password_version, error_message) tuple."""
        from django.core.signing import TimestampSigner, SignatureExpired, BadSignature
        signer = TimestampSigner()
        try:
            payload = signer.unsign_object(token, max_age=self.RESET_TOKEN_MAX_AGE)
            if not isinstance(payload, dict) or "user_id" not in payload:
                raise BadSignature("Invalid reset token payload")
            return str(payload["user_id"]), payload.get("password_version"), None
        except SignatureExpired:
            return None, None, "This password reset link has expired (10-minute limit). Please request a new one."
        except BadSignature:
            # Continue to accept reset emails issued just before this version,
            # but newly issued links are tied to the password version and are single-use.
            try:
                user_pk = signer.unsign(token, max_age=self.RESET_TOKEN_MAX_AGE)
                return str(user_pk), None, None
            except SignatureExpired:
                return None, None, "This password reset link has expired (10-minute limit). Please request a new one."
            except BadSignature:
                return None, None, "Invalid password reset link. Please request a new one."

    def get(self, request, token):
        user_pk, password_version, error = self._unsign_token(token)
        ctx = get_company_context(request)
        ctx["reset_min_password_length"] = max(12, int(SystemConfiguration.current().password_min_length or 0))
        if error:
            ctx["error"] = error
            ctx["token_valid"] = False
        else:
            user = CustomUser.objects.filter(pk=user_pk).first()
            if not user or (password_version is not None and password_version != _password_version(user)):
                ctx["error"] = "This password reset link has already been used. Request a new one."
                ctx["token_valid"] = False
            else:
                ctx["token_valid"] = True
                ctx["token"] = token
        return render(request, self.template_name, ctx)

    def post(self, request, token):
        user_pk, password_version, error = self._unsign_token(token)
        ctx = get_company_context(request)
        ctx["reset_min_password_length"] = max(12, int(SystemConfiguration.current().password_min_length or 0))

        if error:
            ctx["error"] = error
            ctx["token_valid"] = False
            return render(request, self.template_name, ctx)

        user = CustomUser.objects.filter(pk=user_pk).first()
        if not user:
            ctx["error"] = "User account not found."
            ctx["token_valid"] = False
            return render(request, self.template_name, ctx)

        new_password = request.POST.get("new_password", "")
        confirm_password = request.POST.get("confirm_password", "")

        if not new_password or not confirm_password:
            ctx["error"] = "Both password fields are required."
            ctx["token_valid"] = True
            ctx["token"] = token
            return render(request, self.template_name, ctx)

        if new_password != confirm_password:
            ctx["error"] = "Passwords do not match."
            ctx["token_valid"] = True
            ctx["token"] = token
            return render(request, self.template_name, ctx)

        try:
            apply_password_reset(user.pk, new_password, expected_password_version=password_version)
        except ValidationError as e:
            message = e.messages[0] if hasattr(e, "messages") else str(e)
            ctx["error"] = message
            link_used = "already been used" in message.casefold()
            ctx["token_valid"] = not link_used
            if not link_used:
                ctx["token"] = token
            return render(request, self.template_name, ctx)

        # apply_password_reset reloads and updates the user inside its atomic
        # transaction. Refresh the instance so login stores the new auth hash.
        user.refresh_from_db()
        logger.info("Password reset completed for user=%s from IP=%s", user.username, get_client_ip(request))
        if user.is_active:
            auth_login(
                request,
                user,
                backend="django.contrib.auth.backends.ModelBackend",
            )
            messages.success(request, "Your password has been reset successfully.")
            return redirect(get_user_landing_url(user))

        return redirect(f"{reverse('accounts:login')}?password_reset=success")


# =========================================================
# CHANGE PASSWORD
# =========================================================
# =========================================================
# CHANGE PASSWORD
# =========================================================
class ChangePasswordView(LoginRequiredMixin, View):
    template_name = "accounts/profile/change_password.html"

    def _must_change_password(self, user):
        checker = getattr(user, "require_password_change", None)
        return bool(checker()) if callable(checker) else bool(
            getattr(user, "must_change_password", False)
        )

    def _render_forced_change(self, request, context, status=200):
        return render(
            request,
            "accounts/forced_password_change.html",
            context,
            status=status,
        )

    def get(self, request):
        context = get_company_context(request)
        context["password_changed"] = False
        context["must_change_password"] = self._must_change_password(request.user)
        if context["must_change_password"]:
            return self._render_forced_change(request, context)
        return render(request, self.template_name, context)

    def post(self, request):
        user = request.user
        mandatory_change = self._must_change_password(user)
        old_password = request.POST.get("old_password", "").strip()
        new_password = (
            request.POST.get("new_password")
            or request.POST.get("new_password1")
            or ""
        ).strip()
        confirm_password = (
            request.POST.get("confirm_password")
            or request.POST.get("new_password2")
            or ""
        ).strip()

        context = get_company_context(request)
        context["password_changed"] = False
        context["must_change_password"] = mandatory_change

        def render_error(message):
            context["error"] = message
            if mandatory_change:
                return self._render_forced_change(request, context, status=400)
            return render(request, self.template_name, context, status=400)

        if not user.check_password(old_password):
            return render_error("Current password is incorrect.")
        if new_password != confirm_password:
            return render_error("Passwords do not match.")
        if user.check_password(new_password):
            return render_error(
                "New password cannot be the same as the current password."
            )

        try:
            validate_password(new_password, user)
            validate_password_strength(new_password)
        except ValidationError as e:
            return render_error(e.messages[0])

        user.set_password(new_password)
        user.must_change_password = False
        user.save(update_fields=[
            "password",
            "password_last_set",
            "must_change_password",
        ])
        update_session_auth_hash(request, user)

        logger.info(
            "Password changed by %s from IP %s",
            user.username,
            get_client_ip(request),
        )
        if mandatory_change:
            messages.success(request, "Your password has been updated. You may now continue.")
            return redirect(get_user_landing_url(user))

        context["success"] = "Password changed successfully."
        context["password_changed"] = True
        return render(request, self.template_name, context)


class SessionCheckView(View):
    """
    Report whether the current request still has an authenticated session.
    """

    def get(self, request):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return JsonResponse({"active": False, "reason": "unauthenticated"}, status=401)

        return JsonResponse({"active": True, "username": user.username})