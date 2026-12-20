import json
import time
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import resolve_url
from django.template.loader import get_template
from django.utils.deprecation import MiddlewareMixin
from django.utils.http import url_has_allowed_host_and_scheme
from asgiref.sync import iscoroutinefunction, markcoroutinefunction

from core.engine.superuser_authorization import (
    bind_request_user,
    reset_request_user,
)


class PersistentSessionMiddleware(MiddlewareMixin):
    """Apply the configured long session lifetime to authenticated sessions."""

    def process_request(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            request.session.set_expiry(settings.SESSION_COOKIE_AGE)


class SuperuserAuthorizationContextMiddleware:
    """Scope elevated permissions and hard-delete behavior to one request."""

    def __init__(self, get_response):
        self.get_response = get_response
        self._is_async = iscoroutinefunction(get_response)
        if self._is_async:
            markcoroutinefunction(self)

    def __call__(self, request):
        if self._is_async:
            return self.__acall__(request)
        return self.__scall__(request)

    def _bind(self, request):
        token = bind_request_user(getattr(request, "user", None))
        user = getattr(request, "user", None)
        path_parts = [
            part.casefold()
            for part in request.path_info.strip("/").split("/")
            if part
        ]
        deletion_markers = {"delete", "remove", "purge", "destroy", "erase"}
        deletion_intent = (
            request.method.upper() == "DELETE"
            or any(
                part == marker or part.startswith((marker + "-", marker + "_"))
                for part in path_parts
                for marker in deletion_markers
            )
        )
        if (
            deletion_intent
            and getattr(user, "is_authenticated", False)
            and not (
                getattr(user, "is_active", False)
                and getattr(user, "is_superuser", False)
            )
        ):
            from django.http import HttpResponseForbidden

            return token, HttpResponseForbidden(
                "Only an active superuser can delete records."
            )
        return token, None

    def __scall__(self, request):
        token, denied = self._bind(request)
        try:
            if denied is not None:
                return denied
            return self.get_response(request)
        finally:
            reset_request_user(token)

    async def __acall__(self, request):
        token, denied = self._bind(request)
        try:
            if denied is not None:
                return denied
            return await self.get_response(request)
        finally:
            reset_request_user(token)


class AnonymousForbiddenRedirectMiddleware:
    """Send anonymous users to login when a protected endpoint returns 403."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code != 403:
            return response

        user = getattr(request, "user", None)
        if user is None or user.is_authenticated:
            return response

        login_url = resolve_url(settings.LOGIN_URL)
        if request.path_info in {login_url, "/login/"}:
            return response

        return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)


PERMISSION_POPUP_DURATION_MS = 5000


def normalize_permission_message(raw_message):
    """Ensure every permission message reads concisely in an executive register."""
    text = str(raw_message or "").strip()
    if not text:
        return "Access restricted: Insufficient privileges for this operation."
    return text


def permission_fallback_url(request):
    path = getattr(request, "path_info", "") or ""
    if path.startswith("/ca/"):
        return "/ca/"
    return "/"


class PermissionDeniedPopupMiddleware(MiddlewareMixin):
    """Replace full-window 403 error walls with a 54-second executive popup alert."""

    duration_ms = PERMISSION_POPUP_DURATION_MS
    title = "Authorization Required"

    @staticmethod
    def _wants_json(request):
        requested_with = request.headers.get("X-Requested-With", "")
        if requested_with.lower() == "xmlhttprequest":
            return True
        accept = (request.headers.get("Accept") or "").lower()
        if "application/json" in accept:
            json_pos = accept.find("application/json")
            html_pos = accept.find("text/html")
            if html_pos == -1 or json_pos < html_pos:
                return True
        path = getattr(request, "path_info", "") or ""
        return path.startswith("/api/") or "/api/" in path

    @staticmethod
    def _safe_referer(request):
        referer = (request.META.get("HTTP_REFERER") or "").strip()
        if not referer:
            return None
        if not url_has_allowed_host_and_scheme(
            referer,
            allowed_hosts={request.get_host()},
            require_https=False,
        ):
            return None
        parsed = urlsplit(referer)
        referer_target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        if not referer_target or referer_target == request.get_full_path():
            return None
        session = getattr(request, "session", None)
        if session is not None:
            guard = session.get("_qad_perm_redirect_guard")
            now = time.time()
            if (
                isinstance(guard, dict)
                and guard.get("target") == referer_target
                and now - float(guard.get("ts", 0)) < 3.0
            ):
                return None
            session["_qad_perm_redirect_guard"] = {"target": referer_target, "ts": now}
        return referer

    @classmethod
    def _queue_session_popup(cls, request, message, title=None):
        session = getattr(request, "session", None)
        if session is None:
            return False
        queue = list(session.get("_qad_permission_popups") or [])
        payload = {
            "title": title or cls.title,
            "message": normalize_permission_message(message),
            "duration_ms": cls.duration_ms,
        }
        if not any(item.get("message") == payload["message"] for item in queue if isinstance(item, dict)):
            queue.append(payload)
        session["_qad_permission_popups"] = queue[-5:]
        return True

    @classmethod
    def render_denied_html_response(cls, request, message, *, status=403, title=None):
        clean_message = normalize_permission_message(message)
        popup_title = title or cls.title
        popups = [
            {
                "title": popup_title,
                "message": clean_message,
                "duration_ms": cls.duration_ms,
            }
        ]
        html = get_template("403.html").render(
            {
                "permission_title": popup_title,
                "permission_message": clean_message,
                "fallback_url": permission_fallback_url(request),
                "qad_permission_popups": popups,
            }
        )
        response = HttpResponse(html, status=status)
        response._qad_perm_popup_handled = True
        return response

    @classmethod
    def _build_denied_response(cls, request, message, *, title=None):
        clean_message = normalize_permission_message(message)
        popup_title = title or cls.title
        if cls._wants_json(request):
            response = JsonResponse(
                {
                    "success": False,
                    "error": clean_message,
                    "message": clean_message,
                    "title": popup_title,
                    "code": "permission_denied",
                    "duration_ms": cls.duration_ms,
                },
                status=403,
            )
            response._qad_perm_popup_handled = True
            return response

        referer = cls._safe_referer(request)
        if referer and cls._queue_session_popup(request, clean_message, title=popup_title):
            response = HttpResponseRedirect(referer)
            response._qad_perm_popup_handled = True
            return response

        return cls.render_denied_html_response(
            request,
            clean_message,
            status=403,
            title=popup_title,
        )

    def process_exception(self, request, exception):
        if not isinstance(exception, PermissionDenied):
            return None
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        return self._build_denied_response(request, str(exception))

    def process_response(self, request, response):
        status_code = getattr(response, "status_code", None)
        if status_code is not None and status_code < 300:
            session = getattr(request, "session", None)
            if session is not None and "_qad_perm_redirect_guard" in session:
                session.pop("_qad_perm_redirect_guard", None)
        if status_code != 403:
            return response
        if getattr(response, "_qad_perm_popup_handled", False):
            return response
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return response

        content_type = (response.get("Content-Type") or "").lower()
        if "application/json" in content_type:
            try:
                payload = json.loads(response.content.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = {}
            if isinstance(payload, dict):
                raw_msg = payload.get("message") or payload.get("error") or payload.get("detail")
                msg = normalize_permission_message(raw_msg)
                payload.setdefault("success", False)
                payload.setdefault("code", "permission_denied")
                payload.setdefault("title", self.title)
                payload["message"] = msg
                payload.setdefault("error", msg)
                payload["duration_ms"] = self.duration_ms
                patched = JsonResponse(payload, status=403)
                patched._qad_perm_popup_handled = True
                return patched
            return response

        return self._build_denied_response(
            request,
            "Access restricted: Insufficient privileges for this operation.",
        )


class SingleDeviceSessionMiddleware:
    """Deprecated compatibility middleware; concurrent sessions are allowed."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)


class NetworkOnlyResponseMiddleware:
    """Keep dynamic application responses out of browser and intermediary caches."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        static_prefix = getattr(settings, "STATIC_URL", "/static/")
        if static_prefix and request.path_info.startswith(static_prefix):
            return response

        response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        return response

