"""Cross-app Non-Compliance Aggregator & QAD Project Interlink Engine for WSP.

Unifies Water Quality & Water Quantity non-compliances / incidents across QC
(`Raw`, `Coagulated`, `Clarified`, `Treated`, `Filtered`, `Microbial`, `Heavy Metal`),
`Maintenance_Incident`, and native `wsp.WaterSafetyIncident` records, and builds live
deep links & record telemetry across all integrated NCWSC Django apps.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any, Dict, List

from django.apps import apps
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from .models_ops import WaterSafetyIncident
from .services import evaluate_frc_ph_threshold

logger = logging.getLogger(__name__)


def _safe_reverse(viewname: str, fallback: str = "#") -> str:
    try:
        return reverse(viewname)
    except NoReverseMatch:
        return fallback


def _safe_count(app_label: str, model_name: str) -> int:
    try:
        model = apps.get_model(app_label, model_name)
        return model.objects.count()
    except Exception:
        return 0


def _map_qc_facility_type(water_type: str) -> str:
    wt = (water_type or "").lower()
    if wt in ("raw",):
        return "catchments"
    if wt in ("microbial", "heavy_metal"):
        return "distribution"
    return "treatment_plant"


def aggregate_all_project_incidents(days_back: int = 120, top_n: int = 10) -> Dict[str, Any]:
    """Aggregate ALL non-compliance cases (QC + Filtered + Microbial + Heavy Metal),
    Maintenance Incidents (shutdowns/quantity), and native WSP Incidents.

    Returns top `top_n` most recent incidents plus full cross-app analytics:
    `total_incidents`, `resolved_pct`, `quality_pct`, `quantity_pct`, `facility_breakdown`,
    and `source_counts`.
    """
    unified: List[Dict[str, Any]] = []
    source_counts = {
        "wsp_native": 0,
        "qc_water_quality": 0,
        "maintenance_quantity": 0,
    }

    # 1. Native WSP WaterSafetyIncidents
    for i in WaterSafetyIncident.objects.all()[:150]:
        source_counts["wsp_native"] += 1
        unified.append({
            "id": i.id,
            "is_wsp_native": True,
            "source_app": "WSP Tracker",
            "source_url": _safe_reverse("wsp:dashboard", "/wsp/"),
            "code": i.incident_code,
            "category": i.category,
            "category_label": i.get_category_display(),
            "facility_type": i.facility_type,
            "facility_label": i.get_facility_type_display(),
            "location": i.location_name,
            "date": i.occurrence_date.isoformat(),
            "parameter": i.parameter_name or "--",
            "measured_value": float(i.measured_value) if i.measured_value is not None else None,
            "alert_zone": i.alert_zone,
            "regulator_report": i.regulator_report_required,
            "timeline": i.internal_report_timeline,
            "description": i.description,
            "impact": i.impact_summary,
            "steps_taken": i.steps_taken,
            "status": i.resolution_status,
            "status_label": i.get_resolution_status_display(),
            "recipients": i.alert_recipients,
            "escalated": i.escalated_to_executive,
            "alert_sent": bool(i.alert_sent_at),
        })

    # 2. All QC Non-Compliance Cases across TreatmentPlants & Water Types
    try:
        from qc.services.noncompliance import NONCOMPLIANCE_TYPES, load_noncompliance_cases
        from t.models import TreatmentPlant

        end_d = timezone.localdate()
        start_d = end_d - timedelta(days=days_back)
        qc_nc_url = _safe_reverse("qc:noncompliance", "/qc/quality_control/non-compliance/")
        plants = list(TreatmentPlant.objects.all()[:12])

        for plant in plants:
            for wt_key, wt_label in NONCOMPLIANCE_TYPES:
                cases = load_noncompliance_cases(
                    plant=plant,
                    start_date=start_d,
                    end_date=end_d,
                    water_type=wt_key,
                )
                for c in cases[:25]:
                    source_counts["qc_water_quality"] += 1
                    param = str(c.get("parameter") or wt_label)
                    obs = c.get("observed")
                    p_low = param.lower()
                    zone = "amber"
                    reg_req = False
                    if ("chlorine" in p_low or "frc" in p_low) and obs is not None:
                        ev = evaluate_frc_ph_threshold("FRC", float(obs))
                        zone = ev["zone"]
                        reg_req = ev["regulator_report"]
                    elif p_low == "ph" and obs is not None:
                        ev = evaluate_frc_ph_threshold("pH", float(obs))
                        zone = ev["zone"]
                        reg_req = ev["regulator_report"]
                    elif (c.get("risk_band") or "").lower() in ("critical", "high"):
                        zone = "red"
                        reg_req = True

                    status_raw = str(c.get("status") or "open").lower()
                    mapped_status = "resolved" if status_raw == "closed" else ("in_progress" if status_raw == "under_review" else "open")
                    source_url = (
                        _safe_reverse("microbial:dashboard", qc_nc_url) if wt_key == "microbial"
                        else _safe_reverse("heavy_metal:dashboard", qc_nc_url) if wt_key == "heavy_metal"
                        else _safe_reverse("filtered_water:dashboard", qc_nc_url) if wt_key == "filtered_water"
                        else qc_nc_url
                    )

                    unified.append({
                        "id": None,
                        "is_wsp_native": False,
                        "source_app": f"QC · {wt_label}",
                        "source_url": source_url,
                        "code": str(c.get("reference") or f"NC-{wt_key[:3].upper()}"),
                        "category": "water_quality",
                        "category_label": "Water Quality (NC)",
                        "facility_type": _map_qc_facility_type(wt_key),
                        "facility_label": wt_label,
                        "location": f"{plant.name} ({c.get('phase') or 'Main'})",
                        "date": str(c.get("date") or end_d.isoformat()),
                        "parameter": param,
                        "measured_value": obs,
                        "alert_zone": zone,
                        "regulator_report": reg_req,
                        "timeline": "Within 1 hour" if zone != "green" else "Not applicable",
                        "description": f"{param}: observed {obs} {c.get('unit', '')} (limit {c.get('minimum', '')}..{c.get('maximum', '')})".strip(),
                        "impact": c.get("root_cause") or c.get("causes") or f"QC limit deviation ({c.get('risk_band', 'Moderate')})",
                        "steps_taken": c.get("corrective_action") or c.get("preventive_action") or "Pending QC review",
                        "status": mapped_status,
                        "status_label": str(c.get("status_label") or status_raw.title()),
                        "recipients": "QAM, PM, TWC",
                        "escalated": int(c.get("escalation_level") or 0) > 0,
                        "alert_sent": False,
                    })
    except Exception as exc:
        logger.debug("QC non-compliance aggregation skipped: %s", exc)

    # 3. Maintenance Incidents (Shutdowns / Reactive Repairs -> Water Quantity)
    try:
        MaintenanceIncident = apps.get_model("Maintenance_Incident", "MaintenanceIncident")
        maint_url = "/Maintenance/"
        for m in MaintenanceIncident.objects.select_related("plant", "equipment").order_by("-created_at")[:50]:
            source_counts["maintenance_quantity"] += 1
            st_raw = str(m.status).lower()
            mapped_st = "resolved" if st_raw in ("resolved", "closed") else ("escalated" if st_raw == "escalated" else "open")
            sev_raw = str(m.severity).lower()
            zone = "red" if sev_raw == "critical" else ("amber" if sev_raw in ("high", "medium") else "green")
            unified.append({
                "id": None,
                "is_wsp_native": False,
                "source_app": "Maintenance Incident",
                "source_url": maint_url,
                "code": m.incident_no,
                "category": "water_quantity",
                "category_label": "Water Quantity / Shutdown",
                "facility_type": "treatment_plant" if m.plant else "transmission",
                "facility_label": m.get_incident_type_display(),
                "location": getattr(m.plant, "name", None) or getattr(m.equipment, "name", None) or "Plant / Network",
                "date": timezone.localtime(m.created_at).date().isoformat() if m.created_at else timezone.localdate().isoformat(),
                "parameter": m.get_incident_type_display(),
                "measured_value": None,
                "alert_zone": zone,
                "regulator_report": sev_raw == "critical",
                "timeline": "Within 1 hour" if sev_raw in ("critical", "high") else "Standard SLA",
                "description": f"{m.title}: {m.description[:140]}",
                "impact": f"Target: {m.target_type} · Severity: {m.get_severity_display()}",
                "steps_taken": f"Workflow Status: {m.get_status_display()}",
                "status": mapped_st,
                "status_label": m.get_status_display(),
                "recipients": "PM, OMM, TWC",
                "escalated": mapped_st == "escalated",
                "alert_sent": True,
            })
    except Exception as exc:
        logger.debug("MaintenanceIncident aggregation skipped: %s", exc)

    # Sort newest first across all sources
    unified.sort(key=lambda row: row.get("date") or "", reverse=True)
    total = len(unified)
    resolved = sum(1 for r in unified if r["status"] == "resolved")
    quality = sum(1 for r in unified if r["category"] == "water_quality")
    quantity = sum(1 for r in unified if r["category"] == "water_quantity")

    facility_labels = [
        ("reservoirs", "Reservoirs"),
        ("transmission", "Transmission Network"),
        ("distribution", "Distribution Network"),
        ("catchments", "Catchments"),
        ("treatment_plant", "Treatment Plants"),
    ]
    facility_breakdown = []
    for fkey, flabel in facility_labels:
        cnt = sum(1 for r in unified if r["facility_type"] == fkey)
        facility_breakdown.append({
            "key": fkey,
            "label": flabel,
            "count": cnt,
            "pct": round((cnt / total) * 100.0, 1) if total else 0.0,
        })

    return {
        "top_incidents": unified[:top_n],
        "total_incidents": total,
        "resolved_pct": round((resolved / total) * 100.0, 1) if total else 100.0,
        "quality_pct": round((quality / total) * 100.0, 1) if total else 0.0,
        "quantity_pct": round((quantity / total) * 100.0, 1) if total else 0.0,
        "facility_breakdown": facility_breakdown,
        "source_counts": source_counts,
    }


def build_project_interlink_matrix() -> List[Dict[str, Any]]:
    """Return structured cross-app links & live counts connecting WSP to every relevant QAD app."""
    return [
        {
            "domain": "Incidents, Non-Compliances & Alerts",
            "wsp_panel": "panel-incidents",
            "apps": [
                {"name": "QC Non-Compliance", "url": _safe_reverse("qc:noncompliance", "/qc/quality_control/non-compliance/"), "icon": "fa-triangle-exclamation", "count": _safe_count("qc", "NonConformity")},
                {"name": "Microbial", "url": _safe_reverse("microbial:dashboard", "/microbial/"), "icon": "fa-bacterium", "count": _safe_count("microbial", "MicrobialNonConformity")},
                {"name": "Heavy Metals", "url": _safe_reverse("heavy_metal:dashboard", "/heavy_metal/"), "icon": "fa-atom", "count": _safe_count("heavy_metal", "HeavyMetalNonConformity")},
                {"name": "Filtered Water", "url": _safe_reverse("filtered_water:dashboard", "/filtered_water/"), "icon": "fa-filter", "count": _safe_count("filtered_water", "FilteredWaterResults")},
                {"name": "Maintenance & Shutdowns", "url": "/Maintenance/", "icon": "fa-wrench", "count": _safe_count("Maintenance_Incident", "MaintenanceIncident")},
                {"name": "Live Alerts & Voice", "url": _safe_reverse("alerts:dashboard", "/alerts/"), "icon": "fa-bell", "count": _safe_count("alerts", "AlertNotification")},
            ],
        },
        {
            "domain": "Chemical Treatment & Process Optimization",
            "wsp_panel": "panel-chemicals",
            "apps": [
                {"name": "Jar Testing", "url": _safe_reverse("jartest:dashboard", "/jartest/"), "icon": "fa-flask-vial", "count": _safe_count("jartest", "JarTest")},
                {"name": "Chlorine Demand", "url": _safe_reverse("chlorinedemand:dashboard", "/chlorinedemand/"), "icon": "fa-droplet", "count": _safe_count("chlorinedemand", "ChlorineDemandTest")},
                {"name": "pH Adjustment", "url": _safe_reverse("PHadjustment:dashboard", "/PHadjustment/"), "icon": "fa-sliders", "count": _safe_count("PHadjustment", "PHAdjustmentTest")},
                {"name": "Chemical Concentration", "url": _safe_reverse("xmicalconcentration:dashboard", "/xmicalconcentration/"), "icon": "fa-vial-circle-check", "count": _safe_count("xmicalconcentration", "ChemicalConcentration")},
                {"name": "Filter Backwashing", "url": _safe_reverse("backwashing:dashboard", "/backwashing/"), "icon": "fa-arrows-rotate", "count": _safe_count("backwashing", "Backwash")},
                {"name": "Chemical Analysis (CA)", "url": _safe_reverse("ca:dashboard", "/ca/"), "icon": "fa-vials", "count": _safe_count("ca", "ChemicalAnalysisInput")},
            ],
        },
        {
            "domain": "Laboratory Equipment, Reagents & Calibration",
            "wsp_panel": "panel-lab",
            "apps": [
                {"name": "Lab Inventory & Reagents", "url": _safe_reverse("inventory:dashboard", "/inventory/"), "icon": "fa-boxes-stacked", "count": _safe_count("inventory", "Equipment") + _safe_count("inventory", "LaboratoryReagent")},
                {"name": "Instruments", "url": _safe_reverse("instruments:dashboard", "/instruments/"), "icon": "fa-microscope", "count": _safe_count("instruments", "Instrument")},
                {"name": "Standardization (QAC)", "url": _safe_reverse("standardization:dashboard", "/standardization/"), "icon": "fa-scale-balanced", "count": _safe_count("standardization", "StandardizationRecord")},
                {"name": "Central Laboratory", "url": _safe_reverse("central_lab:dashboard", "/central_lab/"), "icon": "fa-building-columns", "count": _safe_count("central_lab", "CentralLabSample")},
            ],
        },
        {
            "domain": "Catchments, Plants, Distribution & SCADA CCP",
            "wsp_panel": "panel-ct-ccp",
            "apps": [
                {"name": "Treatment Plants & Limits", "url": _safe_reverse("t:dashboard", "/t/"), "icon": "fa-industry", "count": _safe_count("t", "TreatmentPlant")},
                {"name": "QC SCADA Command", "url": _safe_reverse("qc:scada_dashboard", "/qc/scada/"), "icon": "fa-satellite-dish", "count": _safe_count("qc", "SamplingSchedule")},
                {"name": "Distribution (DESTW)", "url": _safe_reverse("destw:dashboard", "/destw/"), "icon": "fa-network-wired", "count": _safe_count("destw", "DistributionSample")},
                {"name": "Kikuyu / Kisumu (KSTW)", "url": _safe_reverse("kstw:dashboard", "/kstw/"), "icon": "fa-water", "count": None},
                {"name": "Quality Control Hub", "url": _safe_reverse("qc:dashboard", "/qc/"), "icon": "fa-chart-line", "count": _safe_count("qc", "QCAnalysis")},
                {"name": "Parameters & Limits", "url": _safe_reverse("parameters:dashboard", "/parameters/"), "icon": "fa-list-ol", "count": _safe_count("parameters", "PhysicoChemicalParameter")},
            ],
        },
        {
            "domain": "WSP Governance, Teams, Shifts & Audits",
            "wsp_panel": "panel-development",
            "apps": [
                {"name": "Shift Work Roster (SC)", "url": _safe_reverse("sc:dashboard", "/sc/"), "icon": "fa-user-clock", "count": _safe_count("sc", "WeeklyShiftTeam")},
                {"name": "Weekly Tasks", "url": _safe_reverse("weeklytasks:dashboard", "/weeklytasks/"), "icon": "fa-calendar-check", "count": _safe_count("weeklytasks", "WeeklyDutyTask")},
                {"name": "System Monitoring", "url": _safe_reverse("monitoring:dashboard", "/monitoring/"), "icon": "fa-heart-pulse", "count": None},
                {"name": "Audit Logs", "url": _safe_reverse("audit_logs:dashboard", "/audit_logs/"), "icon": "fa-file-shield", "count": None},
                {"name": "Company & Regions", "url": _safe_reverse("CompanyInfo:dashboard", "/CompanyInfo/"), "icon": "fa-building", "count": _safe_count("CompanyInfo", "RegionalInfo")},
            ],
        },
    ]
