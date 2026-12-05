from django.urls import path
from .ViewDashboard import DashboardView
from . import views_ops
from core.views import (NAMUBUYA, fields_schema, registry_router)

app_name = "wsp"

urlpatterns = [
    # ---------------- Dashboard ----------------
    path("", DashboardView.as_view(), name="dashboard"),

    # ---------------- WSP Command Suite APIs & Printable Views (must precede catch-all routes) ----------------
    path("api/command-summary/", views_ops.wsp_command_summary_api, name="api-command-summary"),
    path("api/threshold-check/", views_ops.frc_ph_check_api, name="api-threshold-check"),
    path("api/incidents/", views_ops.incident_create_api, name="api-incident-create"),
    path("api/incidents/<int:pk>/alert/", views_ops.incident_alert_update_api, name="api-incident-alert"),
    path("api/chemical-calculator/", views_ops.chemical_calculator_api, name="api-chemical-calculator"),
    path("api/work-orders/<int:pk>/transition/", views_ops.work_order_transition_api, name="api-workorder-transition"),
    path("workorders/<int:pk>/sheet/", views_ops.work_order_sheet_view, name="workorder-sheet"),
    path("api/flow-logs/", views_ops.chemical_flow_log_api, name="api-flow-log"),
    path("api/flow-logs/email-shift-report/", views_ops.shift_flow_email_api, name="api-flow-email"),
    path("api/flow-logs/export/", views_ops.flow_logs_export_csv, name="api-flow-export"),
    path("api/lab-status/", views_ops.lab_status_api, name="api-lab-status"),
    path("api/catchment-wqi/", views_ops.catchment_wqi_api, name="api-catchment-wqi"),
    path("api/osh/", views_ops.osh_api, name="api-osh"),
    path("api/disinfection-ct/", views_ops.ct_profile_api, name="api-disinfection-ct"),
    path("api/ccp-readings/", views_ops.ccp_telemetry_api, name="api-ccp-readings"),
    path("api/optimization-reminder/", views_ops.weekly_optimization_reminder_api, name="api-optimization-reminder"),
    path("api/assessments/", views_ops.assessment_save_api, name="api-assessments"),
    path("api/sanitary-survey/", views_ops.sanitary_survey_api, name="api-sanitary-survey"),
    path("api/compliance-monitoring/", views_ops.compliance_monitoring_api, name="api-compliance-monitoring"),
    path("api/complaints/", views_ops.complaint_api, name="api-complaints"),
    path("customer-survey/", views_ops.customer_survey_public_view, name="customer-survey-public"),

    # ---------------- Dynamic Registry Catch-alls ----------------
    path("<str:model>/<str:action>/", NAMUBUYA.as_view(), name="registry-list"),
    path("<str:model>/<str:pk>/<str:action>/", NAMUBUYA.as_view(), name="registry-object"),
    path("<str:app_label>/<str:model_name>/schema/", fields_schema, name="fields_schema"),
    path("<str:app_label>/<str:model>/<str:action>/", registry_router, name="registry_router"),
    path("<str:app_label>/<str:model>/<str:pk>/<str:action>/", registry_router, name="registry_router_object"),
]
