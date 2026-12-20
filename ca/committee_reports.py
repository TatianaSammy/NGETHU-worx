from __future__ import annotations

from datetime import datetime

from django.http import HttpResponse
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import get_valid_filename
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.generic import TemplateView
from django.views import View

from .mixins import CaWanjalaMixin
from .models import ChemicalBatchInspection
from .services.committee_inspection_report import (
    build_committee_inspection_pdf,
    committee_inspection_report_context,
)


class CommitteeInspectionReportReviewView(LoginRequiredMixin, View):
    template_name = "ca/committee_inspection_review.html"

    def get_inspection(self):
        inspection = get_object_or_404(
            ChemicalBatchInspection.objects
            .select_related("batch", "batch__chemical", "batch__supplier", "batch__treatment_plant", "completed_by")
            .prefetch_related("committee_members", "samples", "report_votes"),
            pk=self.kwargs["inspection_pk"],
            batch_id=self.kwargs["pk"],
        )
        user = self.request.user
        if not user.is_superuser and getattr(user, "assigned_treatment_plant_id", None) != inspection.batch.treatment_plant_id:
            raise PermissionDenied("Access restricted: This record belongs to another treatment plant.")
        if not inspection.committee_members.filter(pk=user.pk).exists():
            raise PermissionDenied("Action restricted: Only committee members recorded present may review this report.")
        return inspection

    def get_context(self, inspection):
        sampling_history = []
        for stage in inspection.sampling_escalations or []:
            record = dict(stage)
            try:
                sampled_at = datetime.fromisoformat(str(record.get("completed_at", "")))
                record["completed_at_display"] = timezone.localtime(sampled_at).strftime("%d %b %Y %H:%M")
            except (TypeError, ValueError):
                record["completed_at_display"] = record.get("completed_at", "")
            sampling_history.append(record)
        return {
            "inspection": inspection,
            "batch": inspection.batch,
            "samples": inspection.samples.order_by("package_number"),
            "sampling_history": sampling_history,
            "votes": inspection.report_votes.select_related("member").order_by("created_at"),
            "my_vote": inspection.report_votes.filter(member=self.request.user).first(),
            "approvals": inspection.report_votes.filter(decision="APPROVE").count(),
            "rejections": inspection.report_votes.filter(decision="REJECT").count(),
            "present_count": inspection.committee_members.count(),
            "threshold": inspection.approval_threshold,
            "return_url": self.get_return_url(self.request),
        }

    def get_return_url(self, request):
        """Return to the originating same-site page, or the user's landing."""
        candidate = (
            request.POST.get("next")
            or request.GET.get("next")
            or request.META.get("HTTP_REFERER")
            or ""
        ).strip()
        if candidate and url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            from urllib.parse import urlsplit

            if urlsplit(candidate).path.rstrip("/") != request.path.rstrip("/"):
                return candidate

        from accounts.utils import get_user_landing_url

        return get_user_landing_url(request.user)

    def get(self, request, *args, **kwargs):
        inspection = self.get_inspection()
        return render(request, self.template_name, self.get_context(inspection))

    def post(self, request, *args, **kwargs):
        inspection = self.get_inspection()
        decision = request.POST.get("decision", "")
        remarks = request.POST.get("remarks", "").strip()
        attachment = request.FILES.get("attachment")
        if decision == "REJECT" and len(remarks) < 5:
            messages.error(request, "Add a brief reason to reject the report.")
            return render(request, self.template_name, self.get_context(inspection))
        try:
            from ca.services.committee_approval import record_inspection_report_vote

            result = record_inspection_report_vote(
                inspection=inspection,
                member=request.user,
                decision=decision,
                remarks=remarks,
                attachment=attachment,
            )
        except (ValidationError, PermissionDenied) as exc:
            messages.error(request, " ".join(getattr(exc, "messages", [str(exc)])))
            inspection.refresh_from_db()
            return render(request, self.template_name, self.get_context(inspection))

        if result["outcome"] == "approved":
            messages.success(request, "The committee approved the inspection report. The analysis request is now active.")
        elif result["outcome"] == "rejected":
            messages.warning(request, "The committee rejected the inspection report. Supply Chain has been notified.")
        else:
            messages.success(
                request,
                f"Vote recorded. {result['approvals']} of {result['threshold']} required approvals received.",
            )
        return redirect(self.get_return_url(request))


class CommitteeInspectionReportView(CaWanjalaMixin, TemplateView):
    template_name = "ca/committee_inspection_report.html"
    permission_required_view = "ca.reject_chemical_batch"

    def get_report_context(self):
        if not hasattr(self, "_committee_report_context"):
            from .views import _get_batch_or_404

            batch = _get_batch_or_404(
                self.request.user,
                self.kwargs["pk"],
                plant_id=self.get_scope_plant_id(),
            )
            inspection = get_object_or_404(
                ChemicalBatchInspection.objects
                .filter(batch=batch)
                .filter(
                    Q(status=ChemicalBatchInspection.Status.FAIL)
                    | Q(report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.REJECTED)
                )
                .select_related("completed_by", "reviewed_by")
                .prefetch_related("committee_members", "samples"),
                pk=self.kwargs["inspection_pk"],
            )
            self._committee_report_context = committee_inspection_report_context(batch, inspection)
        return self._committee_report_context

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_report_context())
        return context

    def get(self, request, *args, **kwargs):
        context = self.get_context_data()
        if request.GET.get("format", "").lower() == "pdf":
            pdf = build_committee_inspection_pdf(context["batch"], context["inspection"])
            response = HttpResponse(pdf, content_type="application/pdf")
            filename = f"committee-inspection-{get_valid_filename(context['batch'].sample_id)}.pdf"
            disposition = "attachment" if request.GET.get("download") == "1" else "inline"
            response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
            response["X-Content-Type-Options"] = "nosniff"
            return response
        return self.render_to_response(context)
