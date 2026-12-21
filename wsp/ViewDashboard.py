"""
wsp/ViewDashboard.py — Ultra-Advanced Water Safety Plan (WSP) Command & Compliance Cockpit
Integrates all core WSP taxonomy/survey models (`Category`, `ThematicArea`, `ThematicGroup`,
`OperationalUnit`, `Survey`, `Question`, `Option`, `Response`, `ResponseHistory`,
`DashboardWidgetLayout`, `CeleryTaskMetric`) with the 7-tool NCWSC Operational Suite.
"""

from __future__ import annotations

import json
import logging

from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Avg
from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.views import View

from core.mixins import WanjalaMixin
from core.registry import registry

from .models import (
    Category,
    CeleryTaskMetric,
    DashboardWidgetLayout,
    OperationalUnit,
    Option,
    Question,
    Response,
    ResponseHistory,
    Survey,
    ThematicArea,
    ThematicGroup,
)
from .views_ops import build_wsp_command_state

logger = logging.getLogger(__name__)


class DashboardView(WanjalaMixin, View):
    template_name = "wsp/dashboard.html"
    app_label = "wsp"

    def get(self, request):
        if (r := self.process_request(request)):
            return r
        self.check_idle_timeout()

        wants_json = (
            "application/json" in request.headers.get("Accept", "")
            or request.GET.get("format") == "json"
        )
        context = self.get_context(request)
        if wants_json:
            return JsonResponse(context.get("dashboard_json_payload", {}), safe=False)

        return HttpResponse(
            render_to_string(self.template_name, context, request=request)
        )

    def get_context(self, request):
        surveys = Survey.objects.all().select_related("unit")
        total_surveys = surveys.count()
        categories = Category.objects.all()
        thematic_areas = ThematicArea.objects.all()
        thematic_groups = ThematicGroup.objects.all()
        units = OperationalUnit.objects.all()
        questions_count = Question.objects.count()
        options_count = Option.objects.count()
        responses = Response.objects.all()
        total_responses = responses.count()
        history_count = ResponseHistory.objects.count()
        widget_count = DashboardWidgetLayout.objects.count()
        task_metrics = list(
            CeleryTaskMetric.objects.values("name", "status", "runtime", "timestamp", "worker")[:8]
        )

        # Overall average score
        avg_score_agg = surveys.aggregate(avg=Avg("average_score"))["avg"] or 0.0
        avg_wsp_index = round(float(avg_score_agg), 1)

        # Average completion rate across surveys
        comp_rates = [s.completion_rate for s in surveys[:50]]
        avg_comp_rate = round(sum(comp_rates) / len(comp_rates), 1) if comp_rates else 0.0

        # Full Operational Command Suite state
        ops_state = build_wsp_command_state(request=request, seed_if_needed=True)
        ops_kpis = ops_state["kpis"]

        kpis = [
            {"key": "dev_score", "label": "WSP Dev Score", "value": f"{ops_kpis['dev_score']:.1f}%", "icon": "fa-clipboard-check", "color": "cyan"},
            {"key": "compliance_pct", "label": "Compliance", "value": f"{ops_kpis['compliance_pct']:.1f}%", "icon": "fa-shield-halved", "color": "emerald"},
            {"key": "total_incidents", "label": "Total Incidents", "value": f"{ops_kpis['total_incidents']}", "icon": "fa-triangle-exclamation", "color": "amber"},
            {"key": "resolved_pct", "label": "Resolved Rate", "value": f"{ops_kpis['resolved_pct']:.0f}%", "icon": "fa-check-double", "color": "emerald"},
            {"key": "work_orders_active", "label": "Active Work Orders", "value": ops_kpis["work_orders_active"], "icon": "fa-flask", "color": "blue"},
            {"key": "ccp_breaches", "label": "CCP Breaches", "value": ops_kpis["ccp_breaches"], "icon": "fa-wave-square", "color": "red" if ops_kpis["ccp_breaches"] else "emerald"},
        ]

        # Category scores
        cat_labels = []
        cat_scores = []
        for cat in categories[:8]:
            cat_labels.append(cat.name)
            cat_scores.append(round(float(cat.average_score() or 0.0), 1))

        # Recent surveys feed
        recent_surveys = []
        for s in surveys.order_by("-created_at")[:10]:
            recent_surveys.append({
                "id": str(s.id),
                "name": s.name,
                "unit": str(s.unit),
                "score": f"{float(s.average_score):.1f}%",
                "completion": f"{s.completion_rate:.0f}%",
                "status": s.get_status_display(),
                "date": s.created_at.strftime("%Y-%m-%d"),
            })

        # Unit catalog (combine DB OperationalUnit + Plant names)
        operational_units_db = [
            {"id": str(u.id), "slug": u.slug, "name": u.name, "meta": u.meta or {}}
            for u in units[:30]
        ]

        model_telemetry = {
            "categories": categories.count(),
            "thematic_areas": thematic_areas.count(),
            "thematic_groups": thematic_groups.count(),
            "operational_units": units.count(),
            "surveys": total_surveys,
            "questions": questions_count,
            "options": options_count,
            "responses": total_responses,
            "response_history": history_count,
            "widgets": widget_count,
            "safety_index": avg_wsp_index,
            "mean_completion": avg_comp_rate,
            "task_metrics": task_metrics,
            "operational_units_db": operational_units_db,
        }

        charts_payload = {
            "categories": {
                "labels": cat_labels,
                "data": cat_scores,
            },
            "survey_scores": {
                "labels": [s["name"][:16] for s in recent_surveys[:6]],
                "data": [float(s["score"].replace("%", "")) for s in recent_surveys[:6]],
            },
            "ops_state": ops_state,
            "model_telemetry": model_telemetry,
        }

        try:
            entries = registry.for_app(self.app_label) or []
        except Exception:
            entries = []

        return {
            "dashboard_title": "WSP Operational Command",
            "dashboard_subtitle": "NCWSC Risk Audits, Chemical Dosing, WQI, CT & SCADA Verification",
            "dashboard_icon": "shield-halved",
            "header_app_label": "WSP Command",
            "app_groups": registry.sidebar(self.app_label, request=self.request) if entries else [],
            "kpis": kpis,
            "ops": ops_state,
            "model_telemetry": model_telemetry,
            "recent_surveys": recent_surveys,
            "charts_json": json.dumps(charts_payload, cls=DjangoJSONEncoder, default=str),
            "dashboard_json_payload": charts_payload,
        }
