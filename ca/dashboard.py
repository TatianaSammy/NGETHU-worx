from __future__ import annotations

from .mixins import CaWanjalaMixin
from .navigation import CA_ANALYTICS_DATA_PERMISSIONS, CA_DASHBOARD_DATA_PERMISSIONS

from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.utils import timezone
from django.views.generic import TemplateView

from .models import ChemicalBatch


# =====================================================================
# CHEMICAL ANALYSIS DASHBOARD API ENDPOINTS & EXPORTS
# =====================================================================

class _DashboardDataPermissionMixin:
    required_dashboard_data_permissions = ()

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not self.is_ca_superuser(request.user):
            if not all(
                request.user.has_perm(permission)
                for permission in self.required_dashboard_data_permissions
            ):
                raise PermissionDenied(
                    "Access restricted: Insufficient privileges for Chemical Analysis analytics data."
                )
        return super().dispatch(request, *args, **kwargs)


class ChemicalReportExportView(
    _DashboardDataPermissionMixin,
    CaWanjalaMixin,
    TemplateView,
):
    """
    Exports customized chemical assurance reports (Weekly, Monthly,
    Quarterly, Semi-Annually, Annual) in PDF, XLSX, DOCX, CSV, or JSON format.
    Fully implements WanjalaMixin plant scoping.
    """
    permission_required_view = "ca.view_chemicalbatch"
    required_dashboard_data_permissions = CA_DASHBOARD_DATA_PERMISSIONS

    def get(self, request, *args, **kwargs):
        from .services.custom_reports import ChemicalReportGenerator
        from .models import ChemicalBatch

        plant_context = self.get_plant_context()
        batches = ChemicalBatch.objects.all()
        if not self.is_ca_superuser() and plant_context.get("plant"):
            batches = batches.filter(treatment_plant=plant_context["plant"])
        elif plant_context.get("plant"):
            batches = batches.filter(treatment_plant=plant_context["plant"])

        period_type = request.GET.get("period", "monthly")
        year = int(request.GET.get("year", timezone.now().year))
        period_idx = int(request.GET.get("idx", 1))
        chemical_id = request.GET.get("chem", "")
        supplier_id = request.GET.get("supp", "")
        fmt = request.GET.get("format", "pdf").lower()

        data = ChemicalReportGenerator.generate_report_data(
            batches_qs=batches,
            period_type=period_type,
            year=year,
            period_index=period_idx,
            chemical_id=chemical_id,
            supplier_id=supplier_id,
            plant_name=plant_context.get("plant_name", "All Treatment Plants"),
        )

        if fmt == "xlsx" or fmt == "excel":
            return ChemicalReportGenerator.export_excel(data)
        elif fmt == "docx" or fmt == "word":
            return ChemicalReportGenerator.export_docx(data)
        elif fmt == "csv":
            return ChemicalReportGenerator.export_csv(data)
        elif fmt == "json":
            return ChemicalReportGenerator.export_json(data)
        else:
            return ChemicalReportGenerator.export_pdf(data)


class ChemicalReportPreviewView(
    _DashboardDataPermissionMixin,
    CaWanjalaMixin,
    TemplateView,
):
    """
    Returns JSON preview data for customized reports.
    """
    permission_required_view = "ca.view_chemicalbatch"
    required_dashboard_data_permissions = CA_DASHBOARD_DATA_PERMISSIONS

    def get(self, request, *args, **kwargs):
        from .services.custom_reports import ChemicalReportGenerator
        from .models import ChemicalBatch

        plant_context = self.get_plant_context()
        batches = ChemicalBatch.objects.all()
        if not self.is_ca_superuser() and plant_context.get("plant"):
            batches = batches.filter(treatment_plant=plant_context["plant"])
        elif plant_context.get("plant"):
            batches = batches.filter(treatment_plant=plant_context["plant"])

        period_type = request.GET.get("period", "monthly")
        year = int(request.GET.get("year", timezone.now().year))
        period_idx = int(request.GET.get("idx", 1))
        chemical_id = request.GET.get("chem", "")
        supplier_id = request.GET.get("supp", "")

        data = ChemicalReportGenerator.generate_report_data(
            batches_qs=batches,
            period_type=period_type,
            year=year,
            period_index=period_idx,
            chemical_id=chemical_id,
            supplier_id=supplier_id,
            plant_name=plant_context.get("plant_name", "All Treatment Plants"),
        )
        return JsonResponse(data, safe=False)


class ChemicalAnalyticsDataView(
    _DashboardDataPermissionMixin,
    CaWanjalaMixin,
    TemplateView,
):
    """
    Asynchronous API endpoint recalculating analytics charts (SPC, Forecast,
    IsolationForest Anomaly Detection, Supplier Distribution, Correlation Heatmap).
    """
    permission_required_view = "ca.view_chemicalbatch"
    required_dashboard_data_permissions = CA_ANALYTICS_DATA_PERMISSIONS

    def get(self, request, *args, **kwargs):
        from .services.advanced_analytics import ChemicalAnalyticsEngine
        from .models import ChemicalBatch

        plant_context = self.get_plant_context()
        batches = ChemicalBatch.objects.all()
        if not self.is_ca_superuser() and plant_context.get("plant"):
            batches = batches.filter(treatment_plant=plant_context["plant"])
        elif plant_context.get("plant"):
            batches = batches.filter(treatment_plant=plant_context["plant"])

        chem_id = request.GET.get("chem", "")
        param = request.GET.get("param", "")
        days = int(request.GET.get("days", 30))
        mode = request.GET.get("mode", "spc")

        analytics = ChemicalAnalyticsEngine.compute_analytics(
            batches_qs=batches,
            chemical_id=chem_id,
            parameter_name=param,
            horizon_days=days,
            mode=mode,
        )
        analytics["status"] = "ok"
        return JsonResponse(analytics, safe=False)


class ChemicalNotificationsView(CaWanjalaMixin, TemplateView):
    """
    Returns JSON list of notifications channelled through alerts app
    for the topbar notification bell and dashboard alarm stream.
    """

    def get(self, request, *args, **kwargs):
        # Keep the legacy CA route as an alias of the shared, plant-scoped feed.
        from accounts.views_notifications import DashboardNotificationsView

        return DashboardNotificationsView.as_view()(request, *args, **kwargs)


class ChemicalNotificationAckView(CaWanjalaMixin, TemplateView):
    """
    Acknowledges an alert channeled through the alerts app.
    """

    def post(self, request, *args, **kwargs):
        # Acknowledgment permissions and plant checks have one canonical path.
        from accounts.views_notifications import DashboardNotificationAckView

        alert_id = kwargs.get("pk") or request.POST.get("alert_id") or request.GET.get("alert_id")
        return DashboardNotificationAckView.as_view()(
            request,
            alert_id=str(alert_id or ""),
        )
