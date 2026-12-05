"""Operational API endpoints, work-order sheets, and public customer survey for WSP."""

from __future__ import annotations

import csv
from datetime import date, timedelta
from decimal import Decimal
import json
import logging
from typing import Any, Dict

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum, Avg, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models_ops import (
    CCPTelemetryReading,
    CatchmentWQI,
    ChemicalDosageWorkOrder,
    ChemicalFlowLog,
    ChemicalMSDS,
    ComplianceMonitoringRecord,
    CustomerSurveyResponse,
    DisinfectionCTRecord,
    OSHBriefing,
    OSHIncident,
    SanitarySurveyRecord,
    WSPAssessment,
    WSPChemicalStock,
    WSPComplaint,
    WSPEquipmentStatus,
    WaterSafetyIncident,
)
from .services import (
    COMPLIANCE_LOCATIONS,
    DEPARTMENT_UNITS,
    NAIROBI_RESERVOIRS,
    OPERATIONAL_UNIT_CATEGORIES,
    QUARTER_LABELS,
    WSP_DEVELOPMENT_SECTIONS,
    calculate_chemical_dosage,
    calculate_ct_profile,
    calculate_weighted_wqi,
    compute_compliance_metrics,
    evaluate_frc_ph_threshold,
    score_implementation_kra,
    score_sanitary_survey,
    score_wsp_development_matrix,
    seed_wsp_reference_data,
)
from .tasks import (
    _dispatch_wsp_websocket_alert,
    check_equipment_calibration_alerts,
    send_shift_chemical_flow_report,
    send_weekly_optimization_reminder,
)
from .interlink import (
    aggregate_all_project_incidents,
    build_project_interlink_matrix,
)

logger = logging.getLogger(__name__)


def _parse_json_body(request) -> Dict[str, Any]:
    """Parse request payload safely from JSON or form-encoded POST."""
    if request.content_type and "application/json" in request.content_type:
        try:
            return json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return {}
    return dict(request.POST.items())


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val)) if val not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _get_latest_lab_doses() -> Dict[str, Any]:
    """Pull latest established doses from JarTest, ChlorineDemandTest, and PHAdjustmentTest."""
    latest = {
        "alum_dose_mg_l": 25.0,
        "alum_ref": "Default baseline",
        "chlorine_dose_mg_l": 2.2,
        "chlorine_ref": "Default baseline",
        "ph_adj_ml": 12.0,
        "ph_adj_ref": "Default baseline",
        "optimization_counts": {"jar": 0, "chlorine": 0, "ph_adj": 0},
    }
    try:
        from jartest.models import JarTest
        jt = JarTest.objects.order_by("-created_at").first()
        if jt and getattr(jt, "established_dosage_mg_per_l", None) is not None:
            latest["alum_dose_mg_l"] = float(jt.established_dosage_mg_per_l)
            latest["alum_ref"] = f"JarTest #{jt.pk}"
        latest["optimization_counts"]["jar"] = JarTest.objects.count()
    except Exception:
        pass
    try:
        from chlorinedemand.models import ChlorineDemandTest
        cd = ChlorineDemandTest.objects.order_by("-created_at").first()
        if cd and getattr(cd, "established_dosage_mg_per_l", None) is not None:
            latest["chlorine_dose_mg_l"] = float(cd.established_dosage_mg_per_l)
            latest["chlorine_ref"] = f"ChlorineDemand #{cd.pk}"
        latest["optimization_counts"]["chlorine"] = ChlorineDemandTest.objects.count()
    except Exception:
        pass
    try:
        from PHadjustment.models import PHAdjustmentTest
        ph = PHAdjustmentTest.objects.order_by("-created_at").first()
        if ph and getattr(ph, "established_dosage_ml", None) is not None:
            latest["ph_adj_ml"] = float(ph.established_dosage_ml)
            latest["ph_adj_ref"] = f"PHAdjustment #{ph.pk}"
        latest["optimization_counts"]["ph_adj"] = PHAdjustmentTest.objects.count()
    except Exception:
        pass
    return latest


def build_wsp_command_state(request=None, seed_if_needed: bool = True) -> Dict[str, Any]:
    """Assemble full operational payload consumed by DashboardView and live refresh API."""
    if seed_if_needed:
        user = getattr(request, "user", None)
        seed_user = user if getattr(user, "is_authenticated", False) else None
        seed_wsp_reference_data(created_by=seed_user)

    # 1. Unified Incidents & ALL Project Non-Compliances (Top 10 + Analytics)
    inc_agg = aggregate_all_project_incidents(days_back=120, top_n=10)
    top_incidents = inc_agg["top_incidents"]
    facility_breakdown = inc_agg["facility_breakdown"]
    total_inc = inc_agg["total_incidents"]
    resolved_pct = inc_agg["resolved_pct"]
    quality_pct = inc_agg["quality_pct"]
    quantity_pct = inc_agg["quantity_pct"]
    incident_source_counts = inc_agg["source_counts"]

    # 2. Chemical Work Orders + Rainy vs Dry Consumption
    wos = ChemicalDosageWorkOrder.objects.all()[:20]
    work_orders_list = [
        {
            "id": w.id,
            "work_order_no": w.work_order_no,
            "plant": w.treatment_plant_name,
            "phase": w.plant_phase,
            "chemical": w.chemical_type,
            "chemical_label": w.get_chemical_type_display(),
            "season": w.season,
            "dose": float(w.optimum_dose_mg_l),
            "flow": float(w.plant_flow_m3_hr),
            "purity": float(w.purity_percent),
            "theoretical_kg_hr": float(w.theoretical_kg_hr),
            "corrected_kg_hr": float(w.corrected_kg_hr),
            "corrected_kg_day": float(w.corrected_kg_day),
            "packs_per_day": float(w.packs_per_day),
            "pack_unit": w.pack_unit,
            "stage": w.stage,
            "stage_label": w.get_stage_display(),
            "operator": w.assigned_operator_name,
            "recorded_at": w.recorded_at.strftime("%Y-%m-%d %H:%M"),
            "sheet_url": reverse("wsp:workorder-sheet", args=[w.id]),
        }
        for w in wos
    ]

    season_stats = {}
    for chem_key, chem_label in ChemicalDosageWorkOrder.CHEMICAL_CHOICES:
        rainy_kg = (
            ChemicalDosageWorkOrder.objects.filter(chemical_type=chem_key, season="rainy")
            .aggregate(s=Sum("corrected_kg_day"))["s"]
            or 0
        )
        dry_kg = (
            ChemicalDosageWorkOrder.objects.filter(chemical_type=chem_key, season="dry")
            .aggregate(s=Sum("corrected_kg_day"))["s"]
            or 0
        )
        season_stats[chem_label] = {
            "rainy": round(float(rainy_kg), 2),
            "dry": round(float(dry_kg), 2),
        }

    # 3. Chemical Flow Rate Logs
    flow_logs = [
        {
            "id": f.id,
            "plant": f.treatment_plant_name,
            "chemical": f.get_chemical_type_display(),
            "date": f.log_date.isoformat(),
            "hour": f"{f.hour_slot:02d}:00",
            "hour_num": f.hour_slot,
            "shift": f.shift_name,
            "method": f.get_measurement_method_display(),
            "flow_rate": float(f.flow_rate_l_hr),
            "target_rate": float(f.target_rate_l_hr) if f.target_rate_l_hr else None,
            "confirmed": f.supervisor_confirmed,
            "remarks": f.remarks,
        }
        for f in ChemicalFlowLog.objects.all()[:24]
    ]

    # 4. Lab Equipment & Chemical Stock (including live inventory integration counts)
    equip_rows = [
        {
            "id": e.id,
            "name": e.equipment_name,
            "serial": e.serial_number,
            "location": e.current_lab_location,
            "status": e.status,
            "status_label": e.get_status_display(),
            "servicing_company": e.servicing_company,
            "next_calibration": e.next_calibration_date.isoformat() if e.next_calibration_date else "--",
            "qac_failure": e.qac_failure_flag,
            "chemist": e.responsible_chemist,
            "movement_history": e.movement_history,
        }
        for e in WSPEquipmentStatus.objects.all()[:30]
    ]
    # Also surface inventory.Equipment items if WSP table is small
    inv_equip_count = 0
    inv_reagent_count = 0
    try:
        from inventory.models import Equipment, LaboratoryReagent
        inv_equip_count = Equipment.objects.count()
        inv_reagent_count = LaboratoryReagent.objects.count()
    except Exception:
        pass

    stock_rows = [
        {
            "id": s.id,
            "name": s.chemical_name,
            "location": s.lab_location,
            "unit": s.unit_container,
            "current": s.current_count,
            "ideal": s.ideal_count,
            "low_stock": s.is_low_stock,
            "expiry": s.expiry_date.isoformat() if s.expiry_date else "--",
            "chemist": s.responsible_chemist,
        }
        for s in WSPChemicalStock.objects.all()[:30]
    ]

    # 5. Catchment WQI (latest per catchment + recent history)
    wqi_rows = [
        {
            "id": r.id,
            "catchment": r.catchment_name,
            "month": r.month.strftime("%Y-%m"),
            "ph": r.ph,
            "turbidity": r.turbidity,
            "ecoli": r.ecoli,
            "wqi_score": float(r.wqi_score),
            "rating": r.rating_band,
            "k_constant": float(r.k_constant),
        }
        for r in CatchmentWQI.objects.all()[:25]
    ]

    # 6. OSH & MSDS
    msds_rows = [
        {
            "id": m.id,
            "code": m.chemical_code,
            "name": m.chemical_name,
            "hazard": m.hazard_class,
            "un": m.un_number,
            "ppe": m.ppe_required,
            "handling": m.handling_protocol,
            "first_aid": m.first_aid_steps,
            "evacuation": m.emergency_evacuation,
        }
        for m in ChemicalMSDS.objects.all()
    ]
    osh_incidents = [
        {
            "id": o.id,
            "date": o.incident_date.isoformat(),
            "facility": o.facility_name,
            "chemical": o.chemical_involved,
            "hazard": o.injury_or_hazard,
            "severity": o.get_severity_display(),
            "action": o.corrective_action,
            "alert_sent": o.alert_sent,
        }
        for o in OSHIncident.objects.all()[:15]
    ]
    osh_briefings = [
        {
            "id": b.id,
            "title": b.title,
            "section": b.target_section,
            "summary": b.summary,
            "shared_at": b.shared_at.strftime("%Y-%m-%d %H:%M"),
        }
        for b in OSHBriefing.objects.all()[:10]
    ]

    # 7. Disinfection CT (52 weeks) & CCP Telemetry
    ct_rows = [
        {
            "id": c.id,
            "plant": c.treatment_plant_name,
            "year": c.year,
            "week": c.week_number,
            "cl2": float(c.min_cl2_mg_l),
            "ph": float(c.max_ph),
            "temp": float(c.min_temp_c),
            "vol": float(c.reservoir_volume_m3),
            "flow": float(c.peak_flow_m3_min),
            "bf": float(c.baffling_factor),
            "tdt": float(c.tdt_min),
            "t_contact": float(c.t_contact_min),
            "ct_calc": float(c.ct_calculated),
            "ct_req": float(c.ct_required),
            "compliant": c.compliant,
        }
        for c in DisinfectionCTRecord.objects.order_by("year", "week_number")[:52]
    ]

    ccp_rows = [
        {
            "id": p.id,
            "plant": p.plant_name,
            "parameter": p.parameter_name,
            "unit": p.unit,
            "value": float(p.measured_value),
            "op_min": float(p.operational_min),
            "op_max": float(p.operational_max),
            "cr_min": float(p.critical_min),
            "cr_max": float(p.critical_max),
            "status": p.status,
            "source": p.source_tag,
            "recorded_at": p.recorded_at.strftime("%Y-%m-%d %H:%M"),
        }
        for p in CCPTelemetryReading.objects.all()[:18]
    ]

    # 8. WSP Assessments (Development + Implementation + Repository)
    latest_dev = WSPAssessment.objects.filter(phase="development").first()
    latest_imp = WSPAssessment.objects.filter(phase="implementation").first()
    assessments_list = [
        {
            "id": str(a.id),
            "phase": a.phase,
            "phase_label": a.get_phase_display(),
            "unit_category": a.unit_category,
            "department": a.department,
            "unit_name": a.operational_unit_name,
            "station_head": a.station_head_name,
            "owner": a.business_process_owner,
            "period_from": a.period_from.isoformat() if a.period_from else "",
            "period_to": a.period_to.isoformat() if a.period_to else "",
            "total_score": float(a.total_score),
            "section_scores": a.section_scores,
            "updated_at": a.updated_at.strftime("%Y-%m-%d %H:%M"),
        }
        for a in WSPAssessment.objects.all()[:20]
    ]

    # 9. Verification: Sanitary Surveys, Compliance, Customer Survey, Complaints
    sanitary_rows = [
        {
            "id": s.id,
            "facility": s.facility_name,
            "code": s.facility_code,
            "category": s.facility_category,
            "year": s.survey_year,
            "lat": float(s.latitude),
            "lon": float(s.longitude),
            "score": s.score,
            "band": s.risk_band,
            "covers": s.has_intact_covers,
            "fence": s.has_intact_fence,
            "findings": s.findings,
        }
        for s in SanitarySurveyRecord.objects.all()[:40]
    ]

    compliance_rows = [
        {
            "id": c.id,
            "group": c.location_group,
            "location": c.location_name,
            "year": c.year,
            "quarter": c.quarter,
            "ecoli": c.ecoli,
            "total_coliforms": c.total_coliforms,
            "ph": c.ph,
            "do": c.do,
            "alkalinity": c.alkalinity,
            "hardness": c.total_hardness,
            "iron": c.iron,
            "manganese": c.manganese,
            "lead": c.lead,
            "mercury": c.mercury,
            "aluminium": c.aluminium,
            "compliance_pct": float(c.compliance_pct),
            "performance_pct": float(c.performance_pct),
        }
        for c in ComplianceMonitoringRecord.objects.all()[:40]
    ]

    customer_agg = list(
        CustomerSurveyResponse.objects.values("survey_year")
        .annotate(
            total=Count("id"),
            avg_overall=Avg("overall_satisfaction"),
            avg_clarity=Avg("clarity_score"),
            avg_taste=Avg("taste_score"),
        )
        .order_by("survey_year")
    )

    complaints_list = [
        {
            "id": cmp.id,
            "period": cmp.period_label,
            "region": cmp.region,
            "nature": cmp.nature_of_complaint,
            "findings": cmp.findings_overview,
            "status": cmp.resolution_status,
            "wq_after": cmp.water_quality_status_after,
            "resampling": cmp.resampling_needed,
            "recommendation": cmp.recommendation_to_rtc,
            "created_at": cmp.created_at.strftime("%Y-%m-%d"),
        }
        for cmp in WSPComplaint.objects.all()[:20]
    ]

    dev_default_matrix = latest_dev.section_scores if (latest_dev and latest_dev.section_scores) else score_wsp_development_matrix({})["sections"]
    imp_default_spider = score_implementation_kra(latest_imp.implementation_data if latest_imp else {})

    avg_comp = round(
        sum(r["compliance_pct"] for r in compliance_rows) / len(compliance_rows), 1
    ) if compliance_rows else 100.0
    interlink_matrix = build_project_interlink_matrix()

    survey_share_url = reverse("wsp:customer-survey-public")
    if request is not None:
        try:
            survey_share_url = request.build_absolute_uri(survey_share_url)
        except Exception:
            pass

    return {
        "kpis": {
            "total_incidents": total_inc,
            "resolved_pct": resolved_pct,
            "quality_pct": quality_pct,
            "quantity_pct": quantity_pct,
            "qc_nc_count": incident_source_counts["qc_water_quality"],
            "maint_inc_count": incident_source_counts["maintenance_quantity"],
            "wsp_inc_count": incident_source_counts["wsp_native"],
            "dev_score": float(latest_dev.total_score) if latest_dev else 0.0,
            "imp_score": imp_default_spider["overall_pct"],
            "compliance_pct": avg_comp,
            "work_orders_active": ChemicalDosageWorkOrder.objects.exclude(stage="closed").count(),
            "inv_equip_count": inv_equip_count,
            "inv_reagent_count": inv_reagent_count,
            "qac_failures": sum(1 for e in equip_rows if e["qac_failure"]),
            "low_stock_count": sum(1 for s in stock_rows if s["low_stock"]),
            "ccp_breaches": sum(1 for p in ccp_rows if p["status"] != "normal"),
        },
        "catalogs": {
            "unit_categories": OPERATIONAL_UNIT_CATEGORIES,
            "department_units": DEPARTMENT_UNITS,
            "compliance_locations": COMPLIANCE_LOCATIONS,
            "quarters": QUARTER_LABELS,
            "reservoirs": NAIROBI_RESERVOIRS,
            "dev_sections": WSP_DEVELOPMENT_SECTIONS,
        },
        "latest_lab_doses": _get_latest_lab_doses(),
        "incidents": top_incidents,
        "incident_facility_breakdown": facility_breakdown,
        "incident_source_counts": incident_source_counts,
        "interlink_matrix": interlink_matrix,
        "work_orders": work_orders_list,
        "season_consumption": season_stats,
        "flow_logs": flow_logs,
        "equipment_list": equip_rows,
        "stock_list": stock_rows,
        "catchment_wqi": wqi_rows,
        "msds_library": msds_rows,
        "osh_incidents": osh_incidents,
        "osh_briefings": osh_briefings,
        "ct_profile": ct_rows,
        "ccp_readings": ccp_rows,
        "assessments": assessments_list,
        "dev_sections_scores": dev_default_matrix,
        "imp_spider": imp_default_spider,
        "sanitary_surveys": sanitary_rows,
        "compliance_records": compliance_rows,
        "customer_survey_summary": customer_agg,
        "customer_survey_share_url": survey_share_url,
        "complaints": complaints_list,
    }


@login_required
@require_GET
def wsp_command_summary_api(request):
    """Return full live JSON snapshot of the WSP Operational Command dashboard."""
    return JsonResponse({"ok": True, "data": build_wsp_command_state(request=request, seed_if_needed=False)})


@login_required
@require_POST
def frc_ph_check_api(request):
    """Evaluate FRC (mg/L) or pH reading against NCWSC threshold tables."""
    data = _parse_json_body(request)
    param = data.get("parameter", "FRC")
    value = _safe_float(data.get("value"), 0.7)
    result = evaluate_frc_ph_threshold(param, value)
    return JsonResponse({"ok": True, "evaluation": result})


@login_required
@require_POST
def incident_create_api(request):
    """Log a new Water Safety Incident and auto-evaluate FRC/pH alert rules."""
    data = _parse_json_body(request)
    category = data.get("category", "water_quality")
    param = (data.get("parameter_name") or "").strip()
    measured_raw = data.get("measured_value")

    zone = data.get("alert_zone", "green")
    reg_req = bool(data.get("regulator_report_required", False))
    timeline = data.get("internal_report_timeline", "Not applicable")
    recipients = data.get("alert_recipients", "QAM, PM, TWC")

    eval_info = None
    if param.lower() in ("frc", "ph") and measured_raw not in (None, ""):
        eval_info = evaluate_frc_ph_threshold(param, _safe_float(measured_raw))
        zone = eval_info["zone"]
        reg_req = eval_info["regulator_report"]
        timeline = eval_info["internal_report_timeline"]
        if eval_info["recipients"]:
            recipients = ", ".join(eval_info["recipients"])

    inc = WaterSafetyIncident.objects.create(
        category=category,
        facility_type=data.get("facility_type", "reservoirs"),
        location_name=data.get("location_name", "Gigiri Reservoir"),
        occurrence_date=data.get("occurrence_date") or timezone.localdate(),
        parameter_name=param,
        measured_value=Decimal(str(_safe_float(measured_raw))) if measured_raw not in (None, "") else None,
        alert_zone=zone,
        regulator_report_required=reg_req,
        internal_report_timeline=timeline,
        description=data.get("description", "Operational observation logged."),
        impact_summary=data.get("impact_summary", ""),
        steps_taken=data.get("steps_taken", ""),
        resolution_status=data.get("resolution_status", "open"),
        alert_recipients=recipients,
        reported_by=request.user,
    )

    if zone in ("amber", "red", "red_low", "red_high"):
        _dispatch_wsp_websocket_alert(
            title=f"WSP {zone.upper()} Alert: {inc.location_name}",
            message=f"{inc.incident_code}: {inc.description} -> Notify {recipients}",
            priority="critical" if "red" in zone else "high",
        )
        inc.alert_sent_at = timezone.now()
        inc.save(update_fields=["alert_sent_at"])

    return JsonResponse({
        "ok": True,
        "incident_id": inc.id,
        "incident_code": inc.incident_code,
        "evaluation": eval_info,
    })


@login_required
@require_POST
def incident_alert_update_api(request, pk: int):
    """Send/escalate alert or update resolution status on an existing Water Safety Incident."""
    inc = get_object_or_404(WaterSafetyIncident, pk=pk)
    data = _parse_json_body(request)
    if "resolution_status" in data and data["resolution_status"]:
        inc.resolution_status = data["resolution_status"]
    if "steps_taken" in data and data["steps_taken"]:
        inc.steps_taken = data["steps_taken"]
    escalate = bool(data.get("escalate", False))
    if escalate:
        inc.escalated_to_executive = True
        inc.resolution_status = "escalated"

    target_group = "TD, MD (Escalated)" if escalate else inc.alert_recipients
    inc.alert_sent_at = timezone.now()
    inc.save()
    _dispatch_wsp_websocket_alert(
        title=f"WSP Alert Dispatch ({inc.incident_code})",
        message=f"[{inc.location_name}] Sent to {target_group}: {inc.description}",
        priority="critical" if escalate else "high",
    )
    return JsonResponse({"ok": True, "incident_code": inc.incident_code, "status": inc.resolution_status})


@login_required
@require_POST
def chemical_calculator_api(request):
    """Calculate chemical dosage & optionally persist a ChemicalDosageWorkOrder."""
    data = _parse_json_body(request)
    chem = data.get("chemical_type", "alum")
    dose = _safe_float(data.get("optimum_dose_mg_l"), 25.0)
    flow = _safe_float(data.get("plant_flow_m3_hr"), 1000.0)
    purity = _safe_float(data.get("purity_percent"), None) if data.get("purity_percent") not in (None, "") else None
    calc = calculate_chemical_dosage(chem, dose, flow, purity_percent=purity)

    if str(data.get("create_work_order", "true")).lower() in ("1", "true", "yes"):
        wo = ChemicalDosageWorkOrder.objects.create(
            treatment_plant_name=data.get("treatment_plant_name", "Ngethu"),
            plant_phase=data.get("plant_phase", "Phase I / II"),
            chemical_type=calc["chemical_type"],
            season=data.get("season", "rainy"),
            optimum_dose_mg_l=Decimal(str(calc["optimum_dose_mg_l"])),
            plant_flow_m3_hr=Decimal(str(calc["plant_flow_m3_hr"])),
            purity_percent=Decimal(str(calc["purity_percent"])),
            theoretical_kg_hr=Decimal(str(calc["theoretical_kg_hr"])),
            corrected_kg_hr=Decimal(str(calc["corrected_kg_hr"])),
            corrected_kg_day=Decimal(str(calc["corrected_kg_day"])),
            pack_unit=calc["pack_unit"],
            packs_per_day=Decimal(str(calc["packs_per_day"])),
            lab_test_reference=data.get("lab_test_reference", ""),
            assigned_operator_name=data.get("assigned_operator_name", ""),
            stage="delegated" if data.get("assigned_operator_name") else "generated",
            delegated_by=request.user,
            notes=data.get("notes", ""),
        )
        calc["work_order_id"] = wo.id
        calc["work_order_no"] = wo.work_order_no
        calc["sheet_url"] = reverse("wsp:workorder-sheet", args=[wo.id])

    return JsonResponse({"ok": True, "calculation": calc})


@login_required
@require_POST
def work_order_transition_api(request, pk: int):
    """Advance work order lifecycle: delegated -> mixed (Operator sign) -> verified (Supervisor) -> closed (TWO)."""
    wo = get_object_or_404(ChemicalDosageWorkOrder, pk=pk)
    data = _parse_json_body(request)
    action = (data.get("action") or "").strip().lower()
    now = timezone.now()

    if action == "delegate":
        wo.assigned_operator_name = data.get("operator_name") or wo.assigned_operator_name or request.user.get_username()
        wo.delegated_by = request.user
        wo.stage = "delegated"
    elif action == "operator_sign":
        wo.operator_signature = data.get("signature") or request.user.get_full_name() or request.user.get_username()
        wo.operator_signed_at = now
        wo.stage = "mixed"
    elif action == "supervisor_verify":
        wo.supervisor_verified_by = request.user
        wo.supervisor_verified_at = now
        wo.stage = "verified"
    elif action == "two_approve":
        wo.two_approved_by = request.user
        wo.two_approved_at = now
        wo.stage = "closed"

    wo.save()
    return JsonResponse({"ok": True, "stage": wo.stage, "stage_label": wo.get_stage_display()})


@login_required
@require_GET
def work_order_sheet_view(request, pk: int):
    """Render printable/downloadable delegation & mixing work order sheet."""
    wo = get_object_or_404(ChemicalDosageWorkOrder, pk=pk)
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{wo.work_order_no}.csv"'
        writer = csv.writer(resp)
        writer.writerow(["Work Order", "Plant", "Phase", "Chemical", "Dose (mg/L)", "Flow (m3/hr)", "Purity (%)", "Theoretical kg/hr", "Corrected kg/hr", "Daily kg", "Packs/Day", "Stage", "Operator", "Signed At"])
        writer.writerow([
            wo.work_order_no, wo.treatment_plant_name, wo.plant_phase, wo.get_chemical_type_display(),
            wo.optimum_dose_mg_l, wo.plant_flow_m3_hr, wo.purity_percent, wo.theoretical_kg_hr,
            wo.corrected_kg_hr, wo.corrected_kg_day, f"{wo.packs_per_day} {wo.pack_unit}",
            wo.get_stage_display(), wo.assigned_operator_name, wo.operator_signed_at or "",
        ])
        return resp
    return render(request, "wsp/workorder_sheet.html", {"wo": wo})


@login_required
@require_POST
def chemical_flow_log_api(request):
    """Log hourly chemical flow rate & handle 2-hourly supervisor confirmation."""
    data = _parse_json_body(request)
    log = ChemicalFlowLog.objects.create(
        treatment_plant_name=data.get("treatment_plant_name", "Ngethu"),
        chemical_type=data.get("chemical_type", "alum"),
        log_date=data.get("log_date") or timezone.localdate(),
        hour_slot=max(0, min(23, _safe_int(data.get("hour_slot"), timezone.localtime().hour))),
        shift_name=data.get("shift_name", "Day"),
        measurement_method=data.get("measurement_method", "flow_meter"),
        flow_rate_l_hr=Decimal(str(_safe_float(data.get("flow_rate_l_hr"), 120.0))),
        target_rate_l_hr=Decimal(str(_safe_float(data.get("target_rate_l_hr"), 120.0))),
        supervisor_confirmed=bool(data.get("supervisor_confirmed", False)),
        confirmed_by=request.user if data.get("supervisor_confirmed") else None,
        confirmed_at=timezone.now() if data.get("supervisor_confirmed") else None,
        operator=request.user,
        remarks=data.get("remarks", ""),
    )
    return JsonResponse({"ok": True, "flow_log_id": log.id})


@login_required
@require_POST
def shift_flow_email_api(request):
    """Trigger immediate shift chemical flow rate email & notification summary."""
    data = _parse_json_body(request)
    plant = data.get("treatment_plant_name", "Ngethu")
    shift = data.get("shift_name", "Day")
    email = (data.get("recipient_email") or "").strip()
    recipients = [email] if email else None
    result = send_shift_chemical_flow_report(treatment_plant=plant, shift_name=shift, recipients=recipients)
    return JsonResponse({"ok": True, "report": result})


@login_required
@require_GET
def flow_logs_export_csv(request):
    """Download weekly or monthly chemical flow report as CSV."""
    period = request.GET.get("period", "weekly")
    days = 30 if period == "monthly" else 7
    since = timezone.localdate() - timedelta(days=days)
    qs = ChemicalFlowLog.objects.filter(log_date__gte=since).order_by("-log_date", "-hour_slot")
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="wsp_chemical_flow_{period}.csv"'
    writer = csv.writer(resp)
    writer.writerow(["Date", "Hour", "Plant", "Shift", "Chemical", "Method", "Flow Rate (L/hr)", "Target (L/hr)", "2-Hr Supervisor Confirmed", "Remarks"])
    for row in qs:
        writer.writerow([
            row.log_date, f"{row.hour_slot:02d}:00", row.treatment_plant_name, row.shift_name,
            row.get_chemical_type_display(), row.get_measurement_method_display(),
            row.flow_rate_l_hr, row.target_rate_l_hr or "", row.supervisor_confirmed, row.remarks,
        ])
    return resp


@login_required
@require_POST
def lab_status_api(request):
    """Create or update lab equipment status, reagent stock count, or fire QAC/stock alert."""
    data = _parse_json_body(request)
    kind = data.get("kind", "equipment")
    if kind == "equipment":
        eq = WSPEquipmentStatus.objects.create(
            equipment_name=data.get("equipment_name", "HACH 2100Q Turbidimeter"),
            serial_number=data.get("serial_number", ""),
            current_lab_location=data.get("current_lab_location", "Central Laboratory"),
            movement_history=data.get("movement_history", ""),
            status=data.get("status", "operational"),
            servicing_company=data.get("servicing_company", ""),
            last_calibration_date=data.get("last_calibration_date") or None,
            next_calibration_date=data.get("next_calibration_date") or None,
            qac_failure_flag=bool(data.get("qac_failure_flag", False)),
            responsible_chemist=data.get("responsible_chemist", request.user.get_username()),
        )
        if eq.qac_failure_flag or eq.status != "operational":
            _dispatch_wsp_websocket_alert(
                title=f"Lab Equipment Alert: {eq.equipment_name}",
                message=f"Location: {eq.current_lab_location} | Status: {eq.get_status_display()} | QAC Failure: {eq.qac_failure_flag}",
                priority="high",
            )
        return JsonResponse({"ok": True, "equipment_id": eq.id})

    if kind == "stock":
        st = WSPChemicalStock.objects.create(
            chemical_name=data.get("chemical_name", "DPD No. 1 Free Chlorine Tablets"),
            lab_location=data.get("lab_location", "Central Laboratory"),
            unit_container=data.get("unit_container", "bottles"),
            current_count=max(0, _safe_int(data.get("current_count"), 4)),
            ideal_count=max(1, _safe_int(data.get("ideal_count"), 10)),
            expiry_date=data.get("expiry_date") or None,
            responsible_chemist=data.get("responsible_chemist", request.user.get_username()),
        )
        if st.is_low_stock:
            _dispatch_wsp_websocket_alert(
                title=f"Low Lab Stock: {st.chemical_name}",
                message=f"Only {st.current_count}/{st.ideal_count} {st.unit_container} remaining at {st.lab_location}.",
                priority="high",
            )
        return JsonResponse({"ok": True, "stock_id": st.id, "low_stock": st.is_low_stock})

    summary = check_equipment_calibration_alerts()
    return JsonResponse({"ok": True, "alert_summary": summary})


@login_required
@require_POST
def catchment_wqi_api(request):
    """Calculate Weighted Arithmetic WQI and save monthly catchment record."""
    data = _parse_json_body(request)
    params = {
        "ph": _safe_float(data.get("ph"), 7.2),
        "turbidity": _safe_float(data.get("turbidity"), 2.5),
        "ecoli": _safe_float(data.get("ecoli"), 0.0),
        "tds": _safe_float(data.get("tds"), 140.0),
        "iron": _safe_float(data.get("iron"), 0.1),
        "manganese": _safe_float(data.get("manganese"), 0.03),
        "nitrate": _safe_float(data.get("nitrate"), 3.5),
        "do": _safe_float(data.get("dissolved_oxygen"), 7.8),
        "color": _safe_float(data.get("color_tcu"), 8.0),
        "conductivity": _safe_float(data.get("conductivity"), 210.0),
    }
    res = calculate_weighted_wqi(params)
    rec = CatchmentWQI.objects.create(
        catchment_name=data.get("catchment_name", "Ndakaini"),
        month=data.get("month") or timezone.localdate().replace(day=1),
        ph=params["ph"],
        turbidity=params["turbidity"],
        ecoli=params["ecoli"],
        tds=params["tds"],
        iron=params["iron"],
        manganese=params["manganese"],
        nitrate=params["nitrate"],
        dissolved_oxygen=params["do"],
        color_tcu=params["color"],
        conductivity=params["conductivity"],
        wqi_score=Decimal(str(res["wqi_score"])),
        rating_band=res["rating"],
        k_constant=Decimal(str(res["k_constant"])),
        calculation_breakdown=res["breakdown"],
        recorded_by=request.user,
    )
    return JsonResponse({"ok": True, "wqi_id": rec.id, "wqi": res})


@login_required
@require_POST
def osh_api(request):
    """Log OSH incident (and dispatch safety alert) or share Section Head OSH Briefing."""
    data = _parse_json_body(request)
    kind = data.get("kind", "incident")
    if kind == "briefing":
        br = OSHBriefing.objects.create(
            title=data.get("title", "Chlorine Handling & Emergency Evacuation Briefing"),
            target_section=data.get("target_section", "Production & Laboratory"),
            summary=data.get("summary", ""),
            attachment=request.FILES.get("attachment") if hasattr(request, "FILES") else None,
            shared_by=request.user,
        )
        _dispatch_wsp_websocket_alert(
            title=f"OSH Briefing Shared: {br.target_section}",
            message=br.title,
            priority="medium",
        )
        return JsonResponse({"ok": True, "briefing_id": br.id})

    osh = OSHIncident.objects.create(
        incident_date=data.get("incident_date") or timezone.localdate(),
        facility_name=data.get("facility_name", "Ngethu Chlorination House"),
        chemical_involved=data.get("chemical_involved", "Powder Chlorine"),
        injury_or_hazard=data.get("injury_or_hazard", "Eye irritation / dust exposure"),
        severity=data.get("severity", "minor"),
        corrective_action=data.get("corrective_action", "Eyewash 20 min + PPE verification"),
        reported_by=request.user,
        alert_sent=True,
    )
    _dispatch_wsp_websocket_alert(
        title=f"OSH Safety Alert ({osh.get_severity_display()})",
        message=f"{osh.facility_name}: {osh.injury_or_hazard} (Chemical: {osh.chemical_involved})",
        priority="critical" if osh.severity == "severe" else "high",
    )
    return JsonResponse({"ok": True, "osh_id": osh.id})


@login_required
@require_POST
def ct_profile_api(request):
    """Calculate Option 1/Option 2 52-week CT profile vs EPA CT required and save."""
    data = _parse_json_body(request)
    min_cl2 = _safe_float(data.get("min_cl2_mg_l"), 0.8)
    max_ph = _safe_float(data.get("max_ph"), 7.4)
    min_temp = _safe_float(data.get("min_temp_c"), 18.0)
    vol = _safe_float(data.get("reservoir_volume_m3"), 6500.0)
    flow = _safe_float(data.get("peak_flow_m3_min"), 145.0)
    bf = _safe_float(data.get("baffling_factor"), 0.5)
    mode = data.get("option_mode", "option1")

    res = calculate_ct_profile(min_cl2, max_ph, min_temp, vol, flow, bf, mode)
    rec, _ = DisinfectionCTRecord.objects.update_or_create(
        treatment_plant_name=data.get("treatment_plant_name", "Ngethu"),
        year=_safe_int(data.get("year"), timezone.localdate().year),
        week_number=max(1, min(52, _safe_int(data.get("week_number"), 1))),
        defaults={
            "min_cl2_mg_l": Decimal(str(min_cl2)),
            "max_ph": Decimal(str(max_ph)),
            "min_temp_c": Decimal(str(min_temp)),
            "reservoir_volume_m3": Decimal(str(vol)),
            "peak_flow_m3_min": Decimal(str(flow)),
            "baffling_factor": Decimal(str(bf)),
            "option_mode": mode,
            "tdt_min": Decimal(str(res["tdt_min"])),
            "t_contact_min": Decimal(str(res["t_contact_min"])),
            "ct_calculated": Decimal(str(res["ct_calculated"])),
            "ct_required": Decimal(str(res["ct_required"])),
            "compliant": res["compliant"],
            "recorded_by": request.user,
        },
    )
    return JsonResponse({"ok": True, "ct_id": rec.id, "ct": res})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def ccp_telemetry_api(request):
    """SCADA JSON ingestion & CCP operational/critical limit evaluation."""
    if request.method == "GET":
        rows = [
            {
                "plant": p.plant_name,
                "parameter": p.parameter_name,
                "unit": p.unit,
                "value": float(p.measured_value),
                "status": p.status,
                "source": p.source_tag,
                "recorded_at": p.recorded_at.isoformat(),
            }
            for p in CCPTelemetryReading.objects.all()[:20]
        ]
        return JsonResponse({"ok": True, "readings": rows})

    if not request.user.is_authenticated:
        # Allow token header for automated SCADA PLC posts if configured, else require session auth
        if not request.headers.get("X-SCADA-Token"):
            return JsonResponse({"ok": False, "error": "Authentication or X-SCADA-Token required"}, status=401)

    data = _parse_json_body(request)
    val = _safe_float(data.get("measured_value"), 0.65)
    op_min = _safe_float(data.get("operational_min"), 0.5)
    op_max = _safe_float(data.get("operational_max"), 1.0)
    cr_min = _safe_float(data.get("critical_min"), 0.2)
    cr_max = _safe_float(data.get("critical_max"), 1.2)

    status = "normal"
    if val < cr_min or val > cr_max:
        status = "critical"
    elif val < op_min or val > op_max:
        status = "warning"

    rec = CCPTelemetryReading.objects.create(
        plant_name=data.get("plant_name", "Ngethu"),
        parameter_name=data.get("parameter_name", "FRC (Treated Reservoir)"),
        unit=data.get("unit", "mg/L"),
        measured_value=Decimal(str(val)),
        operational_min=Decimal(str(op_min)),
        operational_max=Decimal(str(op_max)),
        critical_min=Decimal(str(cr_min)),
        critical_max=Decimal(str(cr_max)),
        status=status,
        source_tag=data.get("source_tag", "SCADA-API"),
    )
    if status != "normal":
        _dispatch_wsp_websocket_alert(
            title=f"CCP {status.upper()}: {rec.plant_name}",
            message=f"{rec.parameter_name} = {val} {rec.unit} (Critical: {cr_min}..{cr_max})",
            priority="critical" if status == "critical" else "high",
        )
    return JsonResponse({"ok": True, "ccp_id": rec.id, "status": status})


@login_required
@require_POST
def weekly_optimization_reminder_api(request):
    """Send immediate weekly Process Optimization reminder to Chemists."""
    res = send_weekly_optimization_reminder()
    return JsonResponse({"ok": True, "reminder": res})


@login_required
@require_POST
def assessment_save_api(request):
    """Save WSP Development 12-section matrix, Implementation KRA, or Repository upload."""
    data = _parse_json_body(request)
    phase = data.get("phase", "development")

    matrix_raw = data.get("matrix_responses", {})
    if isinstance(matrix_raw, str):
        try:
            matrix_raw = json.loads(matrix_raw)
        except ValueError:
            matrix_raw = {}

    imp_raw = data.get("implementation_data", {})
    if isinstance(imp_raw, str):
        try:
            imp_raw = json.loads(imp_raw)
        except ValueError:
            imp_raw = {}

    section_scores = []
    total_score = 0.0
    if phase == "development":
        scored = score_wsp_development_matrix(matrix_raw)
        section_scores = scored["sections"]
        total_score = scored["total_score"]
    elif phase == "implementation":
        imp_scored = score_implementation_kra(imp_raw)
        total_score = imp_scored["overall_pct"]
        section_scores = [imp_scored]

    obj = WSPAssessment.objects.create(
        phase=phase,
        unit_category=data.get("unit_category", "treatment_plant"),
        department=data.get("department", "Production"),
        operational_unit_name=data.get("operational_unit_name", "Ngethu"),
        station_head_name=data.get("station_head_name", ""),
        business_process_owner=data.get("business_process_owner", ""),
        period_from=data.get("period_from") or None,
        period_to=data.get("period_to") or None,
        matrix_responses=matrix_raw,
        section_scores=section_scores,
        implementation_data=imp_raw,
        total_score=Decimal(str(total_score)),
        evidence_file=request.FILES.get("evidence_file") if hasattr(request, "FILES") else None,
        notes=data.get("notes", ""),
        assessor=request.user,
    )
    return JsonResponse({
        "ok": True,
        "assessment_id": str(obj.id),
        "total_score": total_score,
        "section_scores": section_scores,
    })


@login_required
@require_POST
def sanitary_survey_api(request):
    """Create/update Sanitary Survey score (<10 Red, 10-15 Yellow, >15 Green)."""
    data = _parse_json_body(request)
    score_val = max(0, min(20, _safe_int(data.get("score"), 16)))
    band = score_sanitary_survey(score_val)
    rec = SanitarySurveyRecord.objects.create(
        facility_name=data.get("facility_name", "Gigiri Reservoir"),
        facility_code=data.get("facility_code", "RES-GIG"),
        facility_category=data.get("facility_category", "reservoir"),
        survey_year=_safe_int(data.get("survey_year"), timezone.localdate().year),
        latitude=Decimal(str(_safe_float(data.get("latitude"), -1.2367))),
        longitude=Decimal(str(_safe_float(data.get("longitude"), 36.8012))),
        score=score_val,
        risk_band=band["band"],
        has_intact_covers=str(data.get("has_intact_covers", "true")).lower() in ("1", "true", "yes"),
        has_intact_fence=str(data.get("has_intact_fence", "true")).lower() in ("1", "true", "yes"),
        findings=data.get("findings", ""),
        assessor=request.user,
    )
    return JsonResponse({"ok": True, "survey_id": rec.id, "band": band})


@login_required
@require_POST
def compliance_monitoring_api(request):
    """Save Quarterly Compliance record and auto-calculate % compliance & % performance."""
    data = _parse_json_body(request)
    payload = {
        "ecoli": _safe_float(data.get("ecoli"), 0.0),
        "total_coliforms": _safe_float(data.get("total_coliforms"), 0.0),
        "ph": _safe_float(data.get("ph"), 7.2),
        "do": _safe_float(data.get("do"), 7.0),
        "alkalinity": _safe_float(data.get("alkalinity"), 85.0),
        "total_hardness": _safe_float(data.get("total_hardness"), 98.0),
        "iron": _safe_float(data.get("iron"), 0.05),
        "manganese": _safe_float(data.get("manganese"), 0.02),
        "lead": _safe_float(data.get("lead"), 0.0),
        "mercury": _safe_float(data.get("mercury"), 0.0),
        "aluminium": _safe_float(data.get("aluminium"), 0.04),
    }
    metrics = compute_compliance_metrics(payload)
    rec, _ = ComplianceMonitoringRecord.objects.update_or_create(
        location_group=data.get("location_group", "Treatment Plants"),
        location_name=data.get("location_name", "Ngethu"),
        year=_safe_int(data.get("year"), timezone.localdate().year),
        quarter=data.get("quarter", "Q1"),
        defaults={
            **payload,
            "compliance_pct": Decimal(str(metrics["compliance_pct"])),
            "performance_pct": Decimal(str(metrics["performance_pct"])),
            "recorded_by": request.user,
        },
    )
    return JsonResponse({"ok": True, "compliance_id": rec.id, "metrics": metrics})


@login_required
@require_POST
def complaint_api(request):
    """Log or update Water Quality Complaint Tracking record."""
    data = _parse_json_body(request)
    obj = WSPComplaint.objects.create(
        period_label=data.get("period_label", f"{timezone.localdate().year} Q4"),
        region=data.get("region", "Northern"),
        nature_of_complaint=data.get("nature_of_complaint", "Low chlorine / turbidity"),
        findings_overview=data.get("findings_overview", ""),
        resolution_status=data.get("resolution_status", "open"),
        water_quality_status_after=data.get("water_quality_status_after", "Pending verification"),
        resampling_needed=data.get("resampling_needed", "Yes"),
        recommendation_to_rtc=data.get("recommendation_to_rtc", ""),
        logged_by=request.user,
    )
    return JsonResponse({"ok": True, "complaint_id": obj.id})


@require_http_methods(["GET", "POST"])
def customer_survey_public_view(request):
    """Shareable public Customer Water Quality Satisfaction Survey form."""
    submitted = False
    if request.method == "POST":
        data = _parse_json_body(request)
        CustomerSurveyResponse.objects.create(
            region_name=data.get("region_name", "Northern"),
            survey_year=_safe_int(data.get("survey_year"), timezone.localdate().year),
            respondent_name=data.get("respondent_name", "Anonymous Customer"),
            taste_score=max(1, min(5, _safe_int(data.get("taste_score"), 4))),
            clarity_score=max(1, min(5, _safe_int(data.get("clarity_score"), 4))),
            odor_score=max(1, min(5, _safe_int(data.get("odor_score"), 4))),
            reliability_score=max(1, min(5, _safe_int(data.get("reliability_score"), 4))),
            overall_satisfaction=max(1, min(5, _safe_int(data.get("overall_satisfaction"), 4))),
            comments=data.get("comments", ""),
        )
        if "application/json" in (request.content_type or ""):
            return JsonResponse({"ok": True, "message": "Thank you for submitting your water quality feedback."})
        submitted = True

    return render(
        request,
        "wsp/customer_survey_public.html",
        {
            "submitted": submitted,
            "regions": COMPLIANCE_LOCATIONS["Distribution Regions"],
            "years": [2024, 2025, 2026, 2027, 2028],
        },
    )
