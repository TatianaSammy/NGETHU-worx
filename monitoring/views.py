# monitoring/views.py
"""
Next-generation server & infrastructure monitoring dashboard views for QAD.
Provides REST JSON endpoints consumed by the frontend dashboard,
plus the main HTML template view with real-time telemetry streaming.
"""
from __future__ import annotations

import datetime
import logging
import os
import platform
import shutil
import socket
import time
from typing import Any, Dict

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from .kubernetes_client import KubernetesAPIError, current_namespace, kubernetes_client

logger = logging.getLogger(__name__)

class MonitoringAccessMixin(LoginRequiredMixin):
    """Restrict infrastructure details to staff and superusers."""

    login_url = "/login/"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not (request.user.is_staff or request.user.is_superuser):
            raise PermissionDenied("Self monitoring requires staff or superuser access.")
        return super().dispatch(request, *args, **kwargs)


def _read_cgroup_text(*paths: str) -> str | None:
    for path in paths:
        try:
            return open(path, "r", encoding="utf-8").read().strip()
        except OSError:
            continue
    return None


def _cgroup_limits() -> tuple[int, int | None, float]:
    """Return pod memory usage/limit and CPU quota in cores from cgroup v1 or v2."""
    memory_current = _read_cgroup_text(
        "/sys/fs/cgroup/memory.current",
        "/sys/fs/cgroup/memory/memory.usage_in_bytes",
    )
    memory_limit = _read_cgroup_text(
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    )
    try:
        memory_used_bytes = max(0, int(memory_current)) if memory_current else 0
    except ValueError:
        memory_used_bytes = 0
    try:
        parsed_memory_limit = int(memory_limit) if memory_limit and memory_limit != "max" else None
        if parsed_memory_limit and parsed_memory_limit >= 1 << 60:
            parsed_memory_limit = None
    except ValueError:
        parsed_memory_limit = None

    cpu_limit = max(1, os.cpu_count() or 1)
    cpu_max = _read_cgroup_text("/sys/fs/cgroup/cpu.max")
    if cpu_max:
        parts = cpu_max.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                cpu_limit = max(0.01, int(parts[0]) / int(parts[1]))
            except (ValueError, ZeroDivisionError):
                pass
    else:
        quota = _read_cgroup_text("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
        period = _read_cgroup_text("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
        if quota and period:
            try:
                if int(quota) > 0:
                    cpu_limit = max(0.01, int(quota) / int(period))
            except (ValueError, ZeroDivisionError):
                pass
    return memory_used_bytes, parsed_memory_limit, cpu_limit


def _pod_resource_metrics() -> dict[str, Any]:
    """Report this web pod's cgroup usage, not the Kubernetes node's host metrics."""
    cpu_stats = _read_cgroup_text("/sys/fs/cgroup/cpu.stat")
    cpu_usage_usec = None
    if cpu_stats:
        for line in cpu_stats.splitlines():
            key, _, value = line.partition(" ")
            if key == "usage_usec":
                try:
                    cpu_usage_usec = int(value)
                except ValueError:
                    pass
                break
    if cpu_usage_usec is None:
        cpu_usage_ns = _read_cgroup_text("/sys/fs/cgroup/cpuacct/cpuacct.usage")
        try:
            cpu_usage_usec = int(cpu_usage_ns) // 1000 if cpu_usage_ns else None
        except ValueError:
            cpu_usage_usec = None

    memory_used, memory_limit, cpu_limit = _cgroup_limits()
    now = time.monotonic()
    cpu_percent = 0.0
    if cpu_usage_usec is not None:
        sample = {"at": now, "usage": cpu_usage_usec}
        previous = None
        pod_identity = os.environ.get("POD_NAME") or socket.gethostname()
        sample_key = f"monitoring:cgroup_cpu_sample:{pod_identity}"
        try:
            previous = cache.get(sample_key)
            cache.set(sample_key, sample, timeout=60)
        except Exception:
            previous = getattr(_pod_resource_metrics, "_previous_sample", None)
            _pod_resource_metrics._previous_sample = sample
        if previous and cpu_usage_usec >= previous.get("usage", 0):
            elapsed = now - previous.get("at", now)
            if elapsed > 0:
                cpu_percent = min(
                    100.0,
                    max(0.0, (cpu_usage_usec - previous["usage"]) / (elapsed * 1_000_000 * cpu_limit) * 100),
                )

    memory_total = memory_limit or 0
    memory_percent = round(memory_used / memory_total * 100, 1) if memory_total else 0.0
    return {
        "cpu_percent": round(cpu_percent, 1),
        "cpu_limit_cores": round(cpu_limit, 2),
        "memory_used_bytes": memory_used,
        "memory_limit_bytes": memory_total,
        "memory_percent": memory_percent,
    }


def _kubernetes_summary(*, use_cache: bool = True) -> dict[str, Any]:
    cache_key = f"monitoring:k8s-summary:{current_namespace()}"
    if use_cache:
        try:
            cached = cache.get(cache_key)
            if cached is not None:
                return cached
        except Exception:
            pass

    deployments = kubernetes_client.list_resources("deployments")
    statefulsets = kubernetes_client.list_resources("statefulsets")
    pods = kubernetes_client.list_resources("pods")
    workloads = []
    for kind, items in (("Deployment", deployments), ("StatefulSet", statefulsets)):
        for item in items:
            spec = item.get("spec") or {}
            status = item.get("status") or {}
            desired = int(spec.get("replicas", 1) or 0)
            ready = int(status.get("readyReplicas", 0) or 0)
            workloads.append({"kind": kind, "desired": desired, "ready": ready})

    desired_total = sum(item["desired"] for item in workloads)
    ready_total = sum(item["ready"] for item in workloads)
    summary = {
        "namespace": current_namespace(),
        "workloads": len(workloads),
        "desired_replicas": desired_total,
        "ready_replicas": ready_total,
        "running_pods": sum(1 for pod in pods if (pod.get("status") or {}).get("phase") == "Running"),
        "total_pods": len(pods),
        "status": "healthy" if workloads and ready_total >= desired_total else "warning",
    }
    try:
        cache.set(cache_key, summary, timeout=10)
    except Exception:
        pass
    return summary


# ─────────────────────────────────────────────────────────────────────────────
# Main dashboard view
# ─────────────────────────────────────────────────────────────────────────────

class MonitoringDashboardView(MonitoringAccessMixin, TemplateView):
    template_name = "monitoring/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user

        # User display role
        if user.is_superuser:
            user_role = "System Administrator"
        elif user.is_staff:
            user_role = "Staff Officer"
        else:
            first_group = user.groups.first()
            user_role = first_group.name if first_group else "Infrastructure Operator"

        # Landing URL for universal redirect
        landing_url = "/"
        try:
            from accounts.utils import get_user_landing_url
            landing_url = get_user_landing_url(user)
        except Exception:
            landing_url = "/"

        ctx["user_role"] = user_role
        ctx["landing_url"] = landing_url
        ctx["k8s_available"] = kubernetes_client.is_configured()
        ctx["k8s_namespace"] = current_namespace()
        ctx["hostname"] = socket.gethostname()
        ctx["now"] = timezone.now()
        return ctx


# ─────────────────────────────────────────────────────────────────────────────
# API: Realtime Telemetry Wave (High-Frequency 1s-5s Poller)
# ─────────────────────────────────────────────────────────────────────────────

class RealtimeTelemetryAPI(MonitoringAccessMixin, View):
    """Real-time telemetry for the web pod and its backing services."""

    def get(self, request):
        now = timezone.now()
        resources = _pod_resource_metrics()
        data: Dict[str, Any] = {
            "ok": True,
            "timestamp": now.strftime("%H:%M:%S"),
            "iso": now.isoformat(),
            "cpu": resources["cpu_percent"],
            "mem_percent": resources["memory_percent"],
            "mem_used_mb": round(resources["memory_used_bytes"] / (1024 * 1024), 1),
            "mem_total_mb": round(resources["memory_limit_bytes"] / (1024 * 1024), 1),
        }

        # PostgreSQL Live Pool & Stats
        try:
            from django.db import connection
            with connection.cursor() as cur:
                cur.execute("""
                    SELECT numbackends, xact_commit, xact_rollback, blks_read, blks_hit,
                           ROUND(blks_hit::numeric / NULLIF(blks_hit + blks_read, 0) * 100, 2) AS hit_ratio
                    FROM pg_stat_database WHERE datname = current_database();
                """)
                row = cur.fetchone()
                if row:
                    data["db"] = {
                        "backends": row[0] or 0,
                        "commits": row[1] or 0,
                        "rollbacks": row[2] or 0,
                        "hit_ratio": float(row[5] or 99.5),
                        "status": "healthy",
                    }
                else:
                    data["db"] = {"backends": 0, "status": "connected"}
        except Exception as exc:
            logger.warning("Monitoring PostgreSQL telemetry failed: %s", exc)
            data["db"] = {"backends": 0, "status": "error"}

        # Redis Live Metrics
        try:
            import redis
            r_host = os.environ.get("REDIS_HOST", "redis")
            r_port = int(os.environ.get("REDIS_PORT", 6379))
            r = redis.Redis(host=r_host, port=r_port, socket_timeout=1)
            r_info = r.info()
            keyspace_hits = r_info.get("keyspace_hits", 0)
            keyspace_misses = r_info.get("keyspace_misses", 0)
            total_lookups = keyspace_hits + keyspace_misses
            hit_rate = round((keyspace_hits / total_lookups) * 100, 1) if total_lookups else 100.0

            data["redis"] = {
                "used_memory_human": r_info.get("used_memory_human", "0M"),
                "used_memory_bytes": r_info.get("used_memory", 0),
                "connected_clients": r_info.get("connected_clients", 0),
                "ops_per_sec": r_info.get("instantaneous_ops_per_sec", 0),
                "hit_rate": hit_rate,
                "status": "healthy",
            }
        except Exception as exc:
            logger.warning("Monitoring Redis telemetry failed: %s", exc)
            data["redis"] = {"connected_clients": 0, "ops_per_sec": 0, "status": "error"}

        # Kubernetes workload summary (cached for ten seconds).
        try:
            summary = _kubernetes_summary()
            data["workloads"] = {
                **summary,
                "status": "ok" if summary["status"] == "healthy" else "warn",
            }
        except KubernetesAPIError as exc:
            data["workloads"] = {
                "status": "unavailable",
                "namespace": current_namespace(),
                "error": str(exc),
            }

        return JsonResponse(data)


# ─────────────────────────────────────────────────────────────────────────────
# API: System Metrics (Detailed)
# ─────────────────────────────────────────────────────────────────────────────

class SystemMetricsAPI(MonitoringAccessMixin, View):
    """Detailed metrics for the Django pod and its mounted media volume."""

    def get(self, request):
        resources = _pod_resource_metrics()
        from django.conf import settings

        storage_path = getattr(settings, "MEDIA_ROOT", "") or "/"
        if not os.path.isdir(storage_path):
            storage_path = "/"
        disk = shutil.disk_usage(storage_path)
        memory_total = resources["memory_limit_bytes"]
        memory_used = resources["memory_used_bytes"]
        memory_available = max(0, memory_total - memory_used) if memory_total else 0

        uptime_seconds = None
        pod_name = os.environ.get("POD_NAME", socket.gethostname())
        try:
            pod = next(
                item for item in kubernetes_client.list_resources("pods")
                if (item.get("metadata") or {}).get("name") == pod_name
            )
            started_at = (pod.get("status") or {}).get("startTime")
            if started_at:
                started = datetime.datetime.fromisoformat(started_at.replace("Z", "+00:00"))
                uptime_seconds = max(0, int((timezone.now() - started).total_seconds()))
        except (KubernetesAPIError, StopIteration, ValueError, TypeError):
            pass

        return JsonResponse({
            "ok": True,
            "cpu": resources["cpu_percent"],
            "cpu_cores": [],
            "cpu_count": resources["cpu_limit_cores"],
            "load": [],
            "memory": {
                "total": memory_total,
                "available": memory_available,
                "used": memory_used,
                "percent": resources["memory_percent"],
            },
            "disk": {
                "path": storage_path,
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
                "percent": round(disk.used / disk.total * 100, 1) if disk.total else 0,
            },
            "uptime_seconds": uptime_seconds,
            "platform": "Kubernetes application pod" if kubernetes_client.is_configured() else platform.system(),
            "hostname": pod_name,
            "namespace": current_namespace(),
            "top_processes": [],
            "timestamp": timezone.now().isoformat(),
        })


# ─────────────────────────────────────────────────────────────────────────────
# API: Kubernetes Workloads and Pod Logs
# ─────────────────────────────────────────────────────────────────────────────

class KubernetesAPI(MonitoringAccessMixin, View):
    def get(self, request):
        resource = request.GET.get("resource", "pods").strip()
        namespace = request.GET.get("namespace", current_namespace()).strip()
        allowed_resources = {"pods", "services", "deployments", "statefulsets", "jobs"}
        if resource not in allowed_resources:
            return JsonResponse({"ok": False, "error": "Unsupported Kubernetes resource.", "items": []}, status=400)
        try:
            objects = kubernetes_client.list_resources(resource, namespace)
        except KubernetesAPIError as exc:
            status_code = exc.status_code if exc.status_code in {400, 403} else 503
            return JsonResponse({"ok": False, "error": str(exc), "items": []}, status=status_code)

        items = []
        for item in objects:
            metadata = item.get("metadata") or {}
            spec = item.get("spec") or {}
            status = item.get("status") or {}
            kind = item.get("kind") or resource[:-1].title()
            desired = int(spec.get("replicas", 1) or 0)
            ready_replicas = int(status.get("readyReplicas", 0) or 0)

            if resource == "pods":
                phase = status.get("phase") or "Unknown"
                ready = _k8s_ready(status)
                ready_text = "Ready" if ready else "Not ready"
                node = spec.get("nodeName") or "—"
                containers = spec.get("containers") or []
                container_statuses = status.get("containerStatuses") or []
                desired = len(containers)
                ready_replicas = sum(1 for container in container_statuses if container.get("ready"))
            elif resource in {"deployments", "statefulsets"}:
                ready = ready_replicas >= desired
                phase = "Ready" if ready else "Progressing"
                ready_text = f"{ready_replicas}/{desired}"
                node = kind
                containers = spec.get("template", {}).get("spec", {}).get("containers", [])
            elif resource == "services":
                service_type = spec.get("type", "ClusterIP")
                phase = service_type
                ready = True
                ready_text = service_type
                node = spec.get("clusterIP") or "—"
                containers = []
            else:
                succeeded = int(status.get("succeeded", 0) or 0)
                failed = int(status.get("failed", 0) or 0)
                completions = int(spec.get("completions", 1) or 0)
                ready = succeeded >= completions and failed == 0
                phase = "Complete" if ready else ("Failed" if failed else "Running")
                ready_text = f"{succeeded}/{completions} complete"
                node = kind
                containers = spec.get("template", {}).get("spec", {}).get("containers", [])

            items.append({
                "kind": kind,
                "name": metadata.get("name", "—"),
                "namespace": metadata.get("namespace", namespace),
                "phase": phase,
                "ready": ready,
                "ready_text": ready_text,
                "age": metadata.get("creationTimestamp"),
                "restarts": _k8s_restarts(status),
                "node": node,
                "image": _k8s_images({"containers": containers}),
                "containers": [container.get("name") for container in containers if container.get("name")],
                "desired": desired,
            })
        return JsonResponse({"ok": True, "items": items, "resource": resource, "namespace": namespace})


class KubernetesPodLogsAPI(MonitoringAccessMixin, View):
    def get(self, request):
        pod_name = request.GET.get("pod", "").strip()
        container = request.GET.get("container", "").strip()
        try:
            tail_lines = max(1, min(int(request.GET.get("tail", "150")), 500))
        except (TypeError, ValueError):
            tail_lines = 150
        try:
            logs = kubernetes_client.pod_logs(
                pod_name,
                request.GET.get("namespace", current_namespace()).strip(),
                container=container,
                tail_lines=tail_lines,
            )
        except KubernetesAPIError as exc:
            status_code = exc.status_code if exc.status_code in {400, 403, 404} else 503
            return JsonResponse({"ok": False, "error": str(exc)}, status=status_code)
        return JsonResponse({"ok": True, "pod": pod_name, "container": container, "logs": logs})


def _k8s_ready(status: dict) -> bool:
    for cond in status.get("conditions", []):
        if cond.get("type") == "Ready":
            return cond.get("status") == "True"
    return False


def _k8s_restarts(status: dict) -> int:
    total = 0
    for cs in status.get("containerStatuses", []):
        total += cs.get("restartCount", 0)
    return total


def _k8s_images(spec: dict) -> list:
    return [c.get("image", "") for c in spec.get("containers", [])]


# ─────────────────────────────────────────────────────────────────────────────
# API: Security Audit & Threat Intelligence
# ─────────────────────────────────────────────────────────────────────────────

class SecurityAuditAPI(MonitoringAccessMixin, View):
    def get(self, request):
        risks = []
        score = 100

        # Kubernetes Services publish endpoints outside the cluster as NodePort
        # or LoadBalancer resources. Database/cache ports must stay internal.
        try:
            for service in kubernetes_client.list_resources("services"):
                spec = service.get("spec") or {}
                service_type = spec.get("type", "ClusterIP")
                exposed_ports = [
                    port.get("port")
                    for port in spec.get("ports") or []
                    if port.get("port") in {5432, 6379, 15432, 16379, 27017}
                ]
                if service_type in {"NodePort", "LoadBalancer"} and exposed_ports:
                    name = (service.get("metadata") or {}).get("name", "unnamed service")
                    risks.append({
                        "severity": "CRITICAL",
                        "category": "Kubernetes Network",
                        "title": f"Service '{name}' externally exposes a database/cache port",
                        "detail": f"{service_type} service publishes port(s) {', '.join(map(str, exposed_ports))}.",
                        "recommendation": "Keep PostgreSQL and Redis Services ClusterIP-only and restrict access with namespace network policies.",
                    })
                    score -= 20
        except KubernetesAPIError as exc:
            risks.append({
                "severity": "WARNING",
                "category": "Kubernetes Monitoring",
                "title": "Service exposure could not be inspected",
                "detail": str(exc),
                "recommendation": "Restore the web service-account read access to Services in the qad namespace.",
            })
            score -= 5

        # 2. Failed login attempts from audit log
        try:
            from core.models import AuditLogEntry
            from django.utils import timezone as tz
            from datetime import timedelta
            cutoff = tz.now() - timedelta(hours=1)
            failed = AuditLogEntry.objects.filter(
                action="LOGIN",
                description__icontains="fail",
                timestamp__gte=cutoff,
            ).count()
            if failed >= 10:
                risks.append({
                    "severity": "HIGH",
                    "category": "Authentication",
                    "title": f"{failed} failed login attempts in the last hour",
                    "detail": "High frequency of login failures detected — possible credential stuffing or brute force.",
                    "recommendation": "Inspect origin IP addresses, activate IP rate-limiting, and review lockout policies.",
                })
                score -= 15
        except Exception:
            pass

        # 3. Locked accounts
        try:
            from accounts.models import CustomUser
            locked = CustomUser.objects.filter(is_locked=True, is_active=True).count()
            if locked:
                risks.append({
                    "severity": "MEDIUM",
                    "category": "Identity",
                    "title": f"{locked} user account(s) currently locked",
                    "detail": "Accounts locked due to repeated authentication failures or administrative action.",
                    "recommendation": "Audit accounts in User Management to verify legitimate operator access.",
                })
                score -= 5 * min(locked, 4)
        except Exception:
            pass

        # 4. Django configuration checks
        from django.conf import settings
        if getattr(settings, "DEBUG", False):
            risks.append({
                "severity": "CRITICAL",
                "category": "Django Core",
                "title": "DEBUG mode is active in application environment",
                "detail": "DEBUG=True leaks stack traces, environment secrets, and sensitive queries.",
                "recommendation": "Disable DEBUG mode immediately in production deployment.",
            })
            score -= 25

        secret = getattr(settings, "SECRET_KEY", "")
        if len(secret) < 50:
            risks.append({
                "severity": "HIGH",
                "category": "Cryptographic",
                "title": "SECRET_KEY entropy is substandard (< 50 chars)",
                "detail": "Short or default secret keys weaken session cookies and CSRF tokens.",
                "recommendation": "Generate a 64-character high-entropy secret in .env.",
            })
            score -= 15

        allowed = getattr(settings, "ALLOWED_HOSTS", [])
        if "*" in allowed:
            risks.append({
                "severity": "HIGH",
                "category": "Network Routing",
                "title": "ALLOWED_HOSTS includes wildcard '*'",
                "detail": "Allows host header injection and cache poisoning attacks.",
                "recommendation": "Enumerate strict FQDNs and internal service names.",
            })
            score -= 10

        # 5. Superuser count audit
        try:
            from accounts.models import CustomUser
            su_count = CustomUser.objects.filter(is_superuser=True, is_active=True).count()
            if su_count > 3:
                risks.append({
                    "severity": "LOW",
                    "category": "Privilege Access",
                    "title": f"{su_count} active superusers registered",
                    "detail": "High proportion of superusers expands administrative attack surface.",
                    "recommendation": "Delegate granular role-based permissions instead of global superuser status.",
                })
                score -= 5
        except Exception:
            pass

        score = max(0, min(100, score))
        grade = "A+" if score >= 95 else "A" if score >= 88 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "F"

        return JsonResponse({
            "ok": True,
            "score": score,
            "grade": grade,
            "risks": risks,
            "risk_count": len(risks),
            "critical": sum(1 for r in risks if r["severity"] == "CRITICAL"),
            "high": sum(1 for r in risks if r["severity"] == "HIGH"),
            "medium": sum(1 for r in risks if r["severity"] == "MEDIUM"),
            "low": sum(1 for r in risks if r["severity"] == "LOW"),
            "timestamp": timezone.now().isoformat(),
        })


# ─────────────────────────────────────────────────────────────────────────────
# API: Django App & Infrastructure Health
# ─────────────────────────────────────────────────────────────────────────────

class AppHealthAPI(MonitoringAccessMixin, View):
    def get(self, request):
        checks = []

        # 1. PostgreSQL Database
        try:
            from django.db import connection
            with connection.cursor() as cur:
                cur.execute("SELECT version();")
                ver = cur.fetchone()[0].split()[1]
            checks.append({
                "name": "PostgreSQL Database",
                "status": "healthy",
                "detail": f"v{ver} · Responsive",
                "icon": "🗄️",
            })
        except Exception as exc:
            checks.append({"name": "PostgreSQL Database", "status": "error", "detail": str(exc), "icon": "🗄️"})

        # 2. Redis Cache & Broker
        try:
            import redis
            r_host = os.environ.get("REDIS_HOST", "redis")
            r_port = int(os.environ.get("REDIS_PORT", 6379))
            r = redis.Redis(host=r_host, port=r_port, socket_timeout=2)
            r_info = r.info()
            checks.append({
                "name": "Redis Memory Engine",
                "status": "healthy",
                "detail": f"{r_info.get('used_memory_human')} · {r_info.get('connected_clients')} clients",
                "icon": "⚡",
            })
        except Exception as exc:
            checks.append({"name": "Redis Memory Engine", "status": "error", "detail": str(exc), "icon": "⚡"})

        # 3. Kubernetes application workloads
        try:
            summary = _kubernetes_summary()
            checks.append({
                "name": "Kubernetes Workloads",
                "status": "healthy" if summary["status"] == "healthy" else "warning",
                "detail": (
                    f"{summary['ready_replicas']}/{summary['desired_replicas']} replicas ready · "
                    f"{summary['running_pods']}/{summary['total_pods']} pods running "
                    f"in namespace {summary['namespace']}"
                ),
                "icon": "☸️",
            })
        except KubernetesAPIError as exc:
            checks.append({
                "name": "Kubernetes Workloads",
                "status": "warning",
                "detail": str(exc),
                "icon": "☸️",
            })

        # 4. Celery Task Queue
        try:
            from qad.celery import app as celery_app
            insp = celery_app.control.inspect(timeout=1.5)
            active = insp.active()
            worker_count = sum(1 for workers in (active or {}).values() if workers is not None)
            if worker_count > 0:
                checks.append({
                    "name": "Celery Distributed Fleet",
                    "status": "healthy",
                    "detail": f"{worker_count} active workers registered",
                    "icon": "⚙️",
                })
            else:
                checks.append({
                    "name": "Celery Distributed Fleet",
                    "status": "warning",
                    "detail": "Inspect timed out; Redis broker running",
                    "icon": "⚙️",
                })
        except Exception as exc:
            checks.append({"name": "Celery Distributed Fleet", "status": "warning", "detail": str(exc), "icon": "⚙️"})

        # 5. Django Channels Layer
        try:
            from channels.layers import get_channel_layer
            layer = get_channel_layer()
            if layer:
                checks.append({
                    "name": "Channels ASGI Layer",
                    "status": "healthy",
                    "detail": "WebSocket layer operational",
                    "icon": "🔌",
                })
            else:
                checks.append({"name": "Channels ASGI Layer", "status": "none", "detail": "Not configured", "icon": "🔌"})
        except Exception as exc:
            checks.append({"name": "Channels ASGI Layer", "status": "error", "detail": str(exc), "icon": "🔌"})

        # 6. Database Migrations Status
        try:
            from django.db.migrations.executor import MigrationExecutor
            from django.db import connection
            executor = MigrationExecutor(connection)
            targets = executor.loader.graph.leaf_nodes()
            unapplied = executor.migration_plan(targets)
            if unapplied:
                checks.append({
                    "name": "Schema Migrations",
                    "status": "warning",
                    "detail": f"{len(unapplied)} pending migration(s)",
                    "icon": "📦",
                })
            else:
                checks.append({
                    "name": "Schema Migrations",
                    "status": "healthy",
                    "detail": "All schemas up to date",
                    "icon": "📦",
                })
        except Exception as exc:
            checks.append({"name": "Schema Migrations", "status": "error", "detail": str(exc), "icon": "📦"})

        # 7. Media & Storage
        try:
            from django.conf import settings
            media_root = getattr(settings, "MEDIA_ROOT", "")
            if media_root and os.path.exists(media_root):
                usage = shutil.disk_usage(media_root)
                free_gb = round(usage.free / (1024**3), 1)
                checks.append({
                    "name": "Media Volume Storage",
                    "status": "healthy",
                    "detail": f"{free_gb} GB free space",
                    "icon": "💾",
                })
            else:
                checks.append({"name": "Media Volume Storage", "status": "healthy", "detail": "Storage accessible", "icon": "💾"})
        except Exception as exc:
            checks.append({"name": "Media Volume Storage", "status": "error", "detail": str(exc), "icon": "💾"})

        return JsonResponse({"ok": True, "checks": checks, "count": len(checks)})


# ─────────────────────────────────────────────────────────────────────────────
# API: Daily Operations Report
# ─────────────────────────────────────────────────────────────────────────────

class DailyReportAPI(MonitoringAccessMixin, View):
    def get(self, request):
        now = timezone.now()
        yesterday = now - datetime.timedelta(days=1)

        try:
            from core.models import AuditLogEntry
            logins_24h = AuditLogEntry.objects.filter(
                action="LOGIN",
                timestamp__gte=yesterday,
            ).exclude(description__icontains="fail").count()

            failed_logins_24h = AuditLogEntry.objects.filter(
                action="LOGIN",
                timestamp__gte=yesterday,
                description__icontains="fail",
            ).count()
        except Exception:
            logins_24h = 0
            failed_logins_24h = 0

        try:
            from accounts.models import CustomUser
            active_users = CustomUser.objects.filter(is_active=True).count()
            locked_users = CustomUser.objects.filter(is_locked=True).count()
        except Exception:
            active_users = 0
            locked_users = 0

        # Kubernetes workload readiness summary
        try:
            workload_summary = _kubernetes_summary()
        except KubernetesAPIError:
            workload_summary = None

        # Automated alerts
        alerts = []
        if failed_logins_24h > 20:
            alerts.append({"level": "CRITICAL", "msg": f"Elevated failed logins: {failed_logins_24h} in past 24h."})
        if locked_users > 0:
            alerts.append({"level": "WARNING", "msg": f"{locked_users} account(s) currently locked in directory."})
        if workload_summary and workload_summary["status"] != "healthy":
            alerts.append({
                "level": "WARNING",
                "msg": (
                    f"Kubernetes namespace {workload_summary['namespace']} has "
                    f"{workload_summary['ready_replicas']}/{workload_summary['desired_replicas']} "
                    "workload replicas ready."
                ),
            })
        elif workload_summary is None:
            alerts.append({"level": "WARNING", "msg": "Kubernetes workload readiness could not be inspected."})
        if not alerts:
            alerts.append({"level": "INFO", "msg": "All core subsystems and security metrics nominal over the past 24 hours."})

        return JsonResponse({
            "ok": True,
            "period": f"{yesterday.strftime('%Y-%m-%d %H:%M')} to {now.strftime('%Y-%m-%d %H:%M')}",
            "stats": {
                "successful_logins": logins_24h,
                "failed_logins": failed_logins_24h,
                "active_users": active_users,
                "locked_users": locked_users,
                "workloads_ready": workload_summary["ready_replicas"] if workload_summary else None,
                "workloads_total": workload_summary["desired_replicas"] if workload_summary else None,
                "pods_running": workload_summary["running_pods"] if workload_summary else None,
                "pods_total": workload_summary["total_pods"] if workload_summary else None,
            },
            "alerts": alerts,
            "generated_at": now.isoformat(),
        })
