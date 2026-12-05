"""Comprehensive test suite for the WSP Operational Command & Compliance Suite."""

from __future__ import annotations

import json

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from wsp.models import Category, OperationalUnit, Survey
from wsp.models_ops import (
    CatchmentWQI,
    ChemicalDosageWorkOrder,
    ChemicalFlowLog,
    ComplianceMonitoringRecord,
    CustomerSurveyResponse,
    DisinfectionCTRecord,
    SanitarySurveyRecord,
    WSPAssessment,
    WSPComplaint,
    WaterSafetyIncident,
)
from wsp.services import (
    WSP_DEVELOPMENT_SECTIONS,
    calculate_chemical_dosage,
    calculate_ct_profile,
    calculate_weighted_wqi,
    compute_compliance_metrics,
    evaluate_frc_ph_threshold,
    score_implementation_kra,
    score_sanitary_survey,
    score_wsp_development_matrix,
)

User = get_user_model()


class WSPServicesDomainTests(TestCase):
    """Unit tests verifying exact regulatory thresholds and mathematical formulas."""

    def test_frc_threshold_zones_exact(self):
        red_lo = evaluate_frc_ph_threshold("FRC", 0.15)
        self.assertEqual(red_lo["zone"], "red_low")
        self.assertTrue(red_lo["regulator_report"])
        self.assertEqual(red_lo["recipients"], ["QAM", "PM", "TWC"])

        amber = evaluate_frc_ph_threshold("FRC", 0.35)
        self.assertEqual(amber["zone"], "amber")
        self.assertFalse(amber["regulator_report"])
        self.assertEqual(amber["internal_report_timeline"], "Within 1 hour")

        green = evaluate_frc_ph_threshold("FRC", 0.72)
        self.assertEqual(green["zone"], "green")
        self.assertFalse(green["regulator_report"])

        red_hi = evaluate_frc_ph_threshold("FRC", 1.25)
        self.assertEqual(red_hi["zone"], "red_high")
        self.assertTrue(red_hi["regulator_report"])

    def test_ph_threshold_zones_exact(self):
        self.assertEqual(evaluate_frc_ph_threshold("pH", 6.2)["zone"], "red")
        self.assertTrue(evaluate_frc_ph_threshold("pH", 8.8)["regulator_report"])
        self.assertEqual(evaluate_frc_ph_threshold("pH", 6.7)["zone"], "amber")
        self.assertEqual(evaluate_frc_ph_threshold("pH", 8.3)["zone"], "amber")
        self.assertEqual(evaluate_frc_ph_threshold("pH", 7.4)["zone"], "green")

    def test_chemical_dosage_formula_with_purity_correction(self):
        # 25 mg/L * 4000 m3/hr / 1000 = 100 kg/hr theoretical; @ 50% purity = 200 kg/hr actual
        res = calculate_chemical_dosage("alum", 25.0, 4000.0, purity_percent=50.0, pack_size_kg=50.0)
        self.assertAlmostEqual(res["theoretical_kg_hr"], 100.0, places=3)
        self.assertAlmostEqual(res["corrected_kg_hr"], 200.0, places=3)
        self.assertAlmostEqual(res["corrected_kg_day"], 4800.0, places=2)
        self.assertAlmostEqual(res["packs_per_day"], 96.0, places=2)

    def test_weighted_arithmetic_wqi_classification(self):
        res = calculate_weighted_wqi({
            "ph": 7.1,
            "turbidity": 1.0,
            "ecoli": 0.0,
            "iron": 0.03,
            "manganese": 0.01,
        })
        self.assertGreater(res["k_constant"], 0)
        self.assertLessEqual(res["wqi_score"], 25.0)
        self.assertEqual(res["rating"], "Excellent")

    def test_disinfection_ct_option1_vs_option2(self):
        opt1 = calculate_ct_profile(0.9, 7.2, 20.0, 6000.0, 100.0, 0.5, "option1")
        opt2 = calculate_ct_profile(0.9, 7.2, 20.0, 6000.0, 100.0, 0.5, "option2")
        self.assertAlmostEqual(opt1["tdt_min"], 60.0, places=2)
        self.assertAlmostEqual(opt1["t_contact_min"], 30.0, places=2)
        self.assertAlmostEqual(opt2["t_contact_min"], 25.5, places=2)
        self.assertTrue(opt1["compliant"])

    def test_wsp_development_12_sections_sum_to_100(self):
        total_wt = sum(s["weight_pct"] for s in WSP_DEVELOPMENT_SECTIONS)
        self.assertAlmostEqual(total_wt, 100.0, places=1)
        all_great = {
            s["code"]: {str(i): "great" for i in range(len(s["questions"]))}
            for s in WSP_DEVELOPMENT_SECTIONS
        }
        scored = score_wsp_development_matrix(all_great)
        self.assertAlmostEqual(scored["total_score"], 100.0, places=1)

    def test_implementation_sanitary_and_compliance_scorers(self):
        imp = score_implementation_kra({
            "stakeholder_pct": 80,
            "jar_test_pct": 90,
            "ph_adj_pct": 85,
            "cl_demand_pct": 85,
            "production_efficiency_pct": 90,
            "equipment_readiness_pct": 85,
            "short_term_improvement_pct": 80,
            "sop_erp_pct": 90,
        })
        self.assertEqual(imp["stakeholder_band"][0], "Green (>=75%)")
        self.assertEqual(imp["jar_band"][0], "Blue (>80%)")
        self.assertEqual(score_sanitary_survey(8)["band"], "red")
        self.assertEqual(score_sanitary_survey(12)["band"], "yellow")
        self.assertEqual(score_sanitary_survey(18)["band"], "green")

        comp = compute_compliance_metrics({"ecoli": 0, "ph": 7.3, "iron": 0.5})
        self.assertAlmostEqual(comp["compliance_pct"], 66.67, places=1)


class WSPDashboardAndAPITests(TestCase):
    """Integration tests covering dashboard, views, API endpoints, and legacy models."""

    def setUp(self):
        self.user, _ = User.objects.get_or_create(
            username="wsp_tester_user",
            defaults={
                "email": "wsp_tester@nairobiwater.co.ke",
                "is_staff": True,
                "is_superuser": True,
                "must_change_password": False,
            },
        )
        self.user.is_superuser = True
        self.user.must_change_password = False
        self.user.set_password("StrongPass!123")
        self.user.save()
        self.client = Client()
        self.client.force_login(self.user)

    def test_dashboard_view_and_json_endpoint_render_cleanly(self):
        resp = self.client.get(reverse("wsp:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "WSP Development")
        self.assertContains(resp, "Incident Tracker")

        api_resp = self.client.get(reverse("wsp:api-command-summary"))
        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertTrue(payload["ok"])
        self.assertIn("incidents", payload["data"])

    def test_incident_create_and_alert_workflow(self):
        resp = self.client.post(
            reverse("wsp:api-incident-create"),
            data=json.dumps({
                "category": "water_quality",
                "facility_type": "reservoirs",
                "location_name": "Kabete Reservoir",
                "parameter_name": "FRC",
                "measured_value": 0.14,
                "description": "Low outlet residual test",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        inc = WaterSafetyIncident.objects.get(pk=body["incident_id"])
        self.assertEqual(inc.alert_zone, "red_low")
        self.assertTrue(inc.regulator_report_required)

        escalate_resp = self.client.post(
            reverse("wsp:api-incident-alert", args=[inc.id]),
            data=json.dumps({"escalate": True}),
            content_type="application/json",
        )
        self.assertEqual(escalate_resp.status_code, 200)
        inc.refresh_from_db()
        self.assertEqual(inc.resolution_status, "escalated")

    def test_chemical_calculator_workorder_signoff_and_sheet(self):
        calc_resp = self.client.post(
            reverse("wsp:api-chemical-calculator"),
            data=json.dumps({
                "chemical_type": "powder_chlorine",
                "treatment_plant_name": "Ngethu",
                "optimum_dose_mg_l": 2.0,
                "plant_flow_m3_hr": 5000,
                "purity_percent": 65,
                "season": "rainy",
                "assigned_operator_name": "Operator One",
            }),
            content_type="application/json",
        )
        self.assertEqual(calc_resp.status_code, 200)
        wo_id = calc_resp.json()["calculation"]["work_order_id"]

        for act, expected in [
            ("operator_sign", "mixed"),
            ("supervisor_verify", "verified"),
            ("two_approve", "closed"),
        ]:
            tr = self.client.post(
                reverse("wsp:api-workorder-transition", args=[wo_id]),
                data=json.dumps({"action": act}),
                content_type="application/json",
            )
            self.assertEqual(tr.status_code, 200)
            self.assertEqual(tr.json()["stage"], expected)

        sheet_resp = self.client.get(reverse("wsp:workorder-sheet", args=[wo_id]))
        self.assertEqual(sheet_resp.status_code, 200)
        self.assertContains(sheet_resp, "Ngethu")

    def test_flow_wqi_ct_ccp_assessment_verification_and_public_survey(self):
        # Flow log & CSV export
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-flow-log"),
                data=json.dumps({"treatment_plant_name": "Sasumua", "flow_rate_l_hr": 95, "supervisor_confirmed": True}),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get(reverse("wsp:api-flow-export") + "?period=weekly").status_code, 200)

        # Catchment WQI
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-catchment-wqi"),
                data=json.dumps({"catchment_name": "Ruiru Dam", "ph": 7.1, "turbidity": 3.0}),
                content_type="application/json",
            ).status_code,
            200,
        )

        # Disinfection CT
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-disinfection-ct"),
                data=json.dumps({"treatment_plant_name": "Ngethu", "week_number": 12, "min_cl2_mg_l": 0.8}),
                content_type="application/json",
            ).status_code,
            200,
        )

        # CCP telemetry
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-ccp-readings"),
                data=json.dumps({"parameter_name": "Post-Filter Turbidity", "measured_value": 0.4}),
                content_type="application/json",
            ).status_code,
            200,
        )

        # Assessment + Sanitary + Compliance + Complaint
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-assessments"),
                data=json.dumps({"phase": "development", "operational_unit_name": "Ngethu"}),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-sanitary-survey"),
                data=json.dumps({"facility_name": "Gigiri Reservoir", "score": 17}),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-compliance-monitoring"),
                data=json.dumps({"location_group": "Boreholes", "location_name": "BH-01 Karen Hardy", "quarter": "Q2"}),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                reverse("wsp:api-complaints"),
                data=json.dumps({"region": "Northern", "nature_of_complaint": "Low pressure", "resampling_needed": "No"}),
                content_type="application/json",
            ).status_code,
            200,
        )

        # Public shareable customer survey (works even anonymous)
        anon = Client()
        pub_resp = anon.post(
            reverse("wsp:customer-survey-public"),
            data={"region_name": "Western", "survey_year": 2026, "taste_score": 5, "clarity_score": 5, "odor_score": 5, "reliability_score": 4, "overall_satisfaction": 5},
        )
        self.assertEqual(pub_resp.status_code, 200)
        self.assertTrue(CustomerSurveyResponse.objects.filter(region_name="Western").exists())

    def test_cross_app_noncompliance_unification_and_project_interlinks(self):
        from wsp.interlink import aggregate_all_project_incidents, build_project_interlink_matrix
        matrix = build_project_interlink_matrix()
        self.assertGreaterEqual(len(matrix), 5)
        domains = {d["domain"] for d in matrix}
        self.assertIn("Incidents, Non-Compliances & Alerts", domains)
        agg = aggregate_all_project_incidents(days_back=120, top_n=10)
        self.assertIn("top_incidents", agg)
        self.assertIn("source_counts", agg)
        self.assertIn("qc_water_quality", agg["source_counts"])
