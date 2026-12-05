"""Small read-only client for the in-cluster Kubernetes API."""
from __future__ import annotations

import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
RESOURCE_PATHS = {
    "pods": "/api/v1/namespaces/{namespace}/pods",
    "services": "/api/v1/namespaces/{namespace}/services",
    "deployments": "/apis/apps/v1/namespaces/{namespace}/deployments",
    "statefulsets": "/apis/apps/v1/namespaces/{namespace}/statefulsets",
    "jobs": "/apis/batch/v1/namespaces/{namespace}/jobs",
}


class KubernetesAPIError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def current_namespace() -> str:
    namespace = os.environ.get("POD_NAMESPACE") or os.environ.get("K8S_NAMESPACE")
    if not namespace:
        try:
            namespace = (SERVICE_ACCOUNT_DIR / "namespace").read_text(encoding="utf-8").strip()
        except OSError:
            namespace = "qad"
    return namespace if re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", namespace) else "qad"


class InClusterKubernetesClient:
    """Read Kubernetes resources using the web pod's namespace-scoped identity."""

    def __init__(self, timeout: float = 3.0):
        self.timeout = timeout

    @property
    def namespace(self) -> str:
        return current_namespace()

    def is_configured(self) -> bool:
        return bool(
            os.environ.get("KUBERNETES_SERVICE_HOST")
            and (SERVICE_ACCOUNT_DIR / "token").is_file()
            and (SERVICE_ACCOUNT_DIR / "ca.crt").is_file()
        )

    def _credentials(self) -> tuple[str, ssl.SSLContext]:
        host = os.environ.get("KUBERNETES_SERVICE_HOST", "").strip()
        token_path = SERVICE_ACCOUNT_DIR / "token"
        ca_path = SERVICE_ACCOUNT_DIR / "ca.crt"
        if not host or not token_path.is_file() or not ca_path.is_file():
            raise KubernetesAPIError(
                "In-cluster API credentials are unavailable; check the web pod service-account token mount."
            )
        try:
            token = token_path.read_text(encoding="utf-8").strip()
            context = ssl.create_default_context(cafile=str(ca_path))
        except OSError as exc:
            raise KubernetesAPIError("Unable to read in-cluster API credentials.") from exc
        if not token:
            raise KubernetesAPIError("The in-cluster service-account token is empty.")
        return token, context

    def _request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        token, context = self._credentials()
        host = os.environ["KUBERNETES_SERVICE_HOST"].strip("[]")
        port = os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS") or os.environ.get("KUBERNETES_SERVICE_PORT") or "443"
        query = urllib.parse.urlencode(params or {})
        url = f"https://{host}:{port}{path}"
        if query:
            url = f"{url}?{query}"
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=context) as response:
                payload = response.read()
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8"))
                message = body.get("message") or body.get("reason") or "Kubernetes API request failed."
            except Exception:
                message = "Kubernetes API request failed."
            if exc.code == 403:
                message = "Kubernetes RBAC denied this read request; check the qad monitoring Role."
            raise KubernetesAPIError(message, exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise KubernetesAPIError("The Kubernetes API is unreachable from this pod.") from exc

        try:
            return json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise KubernetesAPIError("The Kubernetes API returned an invalid response.") from exc

    def list_resources(
        self,
        resource: str,
        namespace: str | None = None,
        *,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        if resource not in RESOURCE_PATHS:
            raise KubernetesAPIError("Unsupported Kubernetes resource.", 400)
        requested_namespace = namespace or self.namespace
        if requested_namespace != self.namespace:
            raise KubernetesAPIError("Monitoring is limited to the application namespace.", 403)
        path = RESOURCE_PATHS[resource].format(namespace=urllib.parse.quote(requested_namespace, safe=""))
        result = self._request(path, {"limit": max(1, min(int(limit), 500))})
        items = result.get("items", []) if isinstance(result, dict) else []
        return items if isinstance(items, list) else []

    def pod_logs(
        self,
        pod_name: str,
        namespace: str | None = None,
        *,
        container: str = "",
        tail_lines: int = 150,
    ) -> str:
        requested_namespace = namespace or self.namespace
        if requested_namespace != self.namespace:
            raise KubernetesAPIError("Monitoring is limited to the application namespace.", 403)
        if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", pod_name):
            raise KubernetesAPIError("Invalid pod name.", 400)
        path = (
            f"/api/v1/namespaces/{urllib.parse.quote(requested_namespace, safe='')}"
            f"/pods/{urllib.parse.quote(pod_name, safe='')}/log"
        )
        token, context = self._credentials()
        host = os.environ["KUBERNETES_SERVICE_HOST"].strip("[]")
        port = os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS") or os.environ.get("KUBERNETES_SERVICE_PORT") or "443"
        params = {"tailLines": max(1, min(int(tail_lines), 500)), "timestamps": "true"}
        if container:
            params["container"] = container
        url = f"https://{host}:{port}{path}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=context) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise KubernetesAPIError(
                    "Kubernetes RBAC denied pod log access; check the qad monitoring Role.", 403
                ) from exc
            if exc.code == 404:
                raise KubernetesAPIError("The pod or requested container no longer exists.", 404) from exc
            raise KubernetesAPIError("Kubernetes could not return these pod logs.", exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise KubernetesAPIError("The Kubernetes API is unreachable from this pod.") from exc


kubernetes_client = InClusterKubernetesClient()
