from __future__ import annotations

import re
import threading

from django.contrib import messages
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.deprecation import MiddlewareMixin


_user = threading.local()


def get_current_user():
    return getattr(_user, "value", None)


class CurrentUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        _user.value = getattr(request, "user", None)
        try:
            response = self.get_response(request)
        finally:
            _user.value = None
        return response


class CompletedWorkflowTaskRedirectMiddleware(MiddlewareMixin):
    path_pattern = re.compile(
        r"^/ca/workflow/(?P<process_pk>\d+)/(?P<node>[^/]+)/(?P<task_pk>\d+)/execute/?$"
    )

    def process_request(self, request):
        if request.method not in {"GET", "HEAD", "POST"} or not request.user.is_authenticated:
            return None

        match = self.path_pattern.match(request.path_info)
        if match is None:
            return None

        from ca.models import ChemicalAnalysisProcess
        from core.engine.super_user import SuperUserEngine
        from viewflow.workflow.models import Task

        process_pk = int(match.group("process_pk"))
        task_pk = int(match.group("task_pk"))
        task = Task.objects.filter(
            pk=task_pk,
            process_id=process_pk,
            status="DONE",
        ).first()
        if task is None or getattr(task.flow_task, "name", None) != match.group("node"):
            return None

        process = (
            ChemicalAnalysisProcess.objects
            .select_related("batch")
            .filter(pk=process_pk, batch__isnull=False)
            .first()
        )
        if process is None or process.batch is None:
            messages.info(
                request,
                "This workflow task has already been completed.",
            )
            return HttpResponseRedirect(reverse("ca:dashboard"))

        user = request.user
        is_ca_superuser = SuperUserEngine.is_superuser(user)
        assigned_plant_id = getattr(user, "assigned_treatment_plant_id", None)
        if not is_ca_superuser and assigned_plant_id != process.batch.treatment_plant_id:
            messages.warning(
                request,
                "This workflow task was already completed and belongs to another treatment plant.",
            )
            return HttpResponseRedirect(reverse("ca:dashboard"))

        from ca.workflow_ui import next_stage_key

        messages.info(
            request,
            "This workflow task was already completed. The batch has advanced; continue from its current step.",
        )
        query = request.GET.copy()
        query["stage"] = next_stage_key(process)
        destination = reverse("ca:batch-detail", kwargs={"pk": process.batch_id})
        return HttpResponseRedirect(f"{destination}?{query.urlencode()}")
