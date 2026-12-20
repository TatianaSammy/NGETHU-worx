from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from analysis_methods.models import ChemicalAnalysisMethod
from ca.analyst_eligibility import ANALYST_PERMISSION_CODENAMES
from ca.assay_procedures import (
    ALUMINIUM_SULPHATE_PH_METHOD_NAME,
    PAC_PH_METHOD_NAME,
    ph_method_matches_chemical,
    ph_procedure_for_chemical,
)
from ca.models import (
    Chemical,
    ChemicalAnalysisInput,
    ChemicalAnalysisProcess,
    ChemicalAnalysisRequest,
    ChemicalBatch,
    ChemicalBatchInspection,
    ChemicalLocation,
    ChemicalSpecification,
    ChemicalWorkflowAlert,
    Supplier,
)
from ca.services.alerts_service import ChemicalAlertsService
from core.models import Section
from sc.models import (
    AnnualLeave,
    MonthlyDutyRoster,
    Shift,
    ShiftAssignment,
    ShiftSectionRequirement,
    ShiftSupervisor,
)
from t.models import TreatmentPlant

User = get_user_model()


def _create_shift_assignment(*, staff, shift, target_date, roster, supervisor=None):
    return ShiftAssignment.create_assignment(staff=staff, shift=shift, date=target_date,
        duty_roster=roster, supervisor=supervisor)




def _roster_test_analysts(*, plant, lab, analysts, shift_name="Active Test Shift"):
    now_local = timezone.localtime()
    start_hour = (now_local.hour // 8) * 8
    end_hour = (start_hour + 8) % 24
    shift, _ = Shift.objects.get_or_create(
        name=shift_name,
        treatment_plant=plant,
        defaults={"start_time": time(start_hour, 0), "end_time": time(end_hour, 0)},
    )
    ShiftSectionRequirement.objects.get_or_create(
        shift=shift,
        section=lab,
        defaults={
            "weekday_required": 1,
            "weekend_required": 1,
            "holiday_required": 1,
            "minimum_required": 1,
            "maximum_allowed": 5,
        },
    )
    today = timezone.localdate()
    roster, _ = MonthlyDutyRoster.objects.get_or_create(
        treatment_plant=plant,
        month=today.month,
        year=today.year,
    )
    supervisor = analysts[0]
    for staff in analysts:
        _create_shift_assignment(
            staff=staff,
            shift=shift,
            target_date=today,
            roster=roster,
            supervisor=supervisor,
        )


class AnalystAssignmentShiftNotificationTests(TestCase):
    """Verify persistent shift/section/plant-scoped notifications on analyst assignment."""

    def setUp(self):
        self.plant_a = TreatmentPlant.objects.create(name="Plant Alpha Test", code="PAT")
        self.plant_b = TreatmentPlant.objects.create(name="Plant Beta Test", code="PBT")

        self.lab_a = Section.objects.create(code="PAT-LAB", name="Laboratory", treatment_plant=self.plant_a, is_active=True)
        self.ops_a = Section.objects.create(code="PAT-OPS", name="Operations", treatment_plant=self.plant_a, is_active=True)
        self.lab_b = Section.objects.create(code="PBT-LAB", name="Laboratory", treatment_plant=self.plant_b, is_active=True)

        analyst_perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(*ANALYST_PERMISSION_CODENAMES, "view_chemicalbatch", "view_chemicalanalysisrequest"),
            )
        )
        manager_perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=("create_analysis_request", "view_chemicalbatch", "view_chemicalanalysisrequest"),
            )
        )

        self.manager = User.objects.create_user(
            "NCWSC91001",
            "mgr_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Manager",
            last_name="Alpha",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )
        self.manager.user_permissions.add(*manager_perms)

        self.analyst_1 = User.objects.create_user(
            "NCWSC91002",
            "an1_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Alice",
            last_name="Analyst",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )
        self.analyst_1.user_permissions.add(*analyst_perms)

        self.analyst_2 = User.objects.create_user(
            "NCWSC91003",
            "an2_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Bob",
            last_name="Reassigned",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )
        self.analyst_2.user_permissions.add(*analyst_perms)

        self.lab_peer_same_shift = User.objects.create_user(
            "NCWSC91004",
            "peer1_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Carol",
            last_name="ShiftPeer",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )
        self.lab_peer_same_shift.user_permissions.add(*analyst_perms)

        self.lab_supervisor = User.objects.create_user(
            "NCWSC91005",
            "sup1_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Dan",
            last_name="ShiftSup",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )

        self.lab_peer_absent = User.objects.create_user(
            "NCWSC91006",
            "abs1_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Eve",
            last_name="Absent",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )

        self.lab_peer_leave = User.objects.create_user(
            "NCWSC91007",
            "lve1_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Frank",
            last_name="OnLeave",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )

        self.lab_peer_other_shift = User.objects.create_user(
            "NCWSC91008",
            "oths_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Grace",
            last_name="Afternoon",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )

        self.ops_same_shift = User.objects.create_user(
            "NCWSC91009",
            "ops1_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Henry",
            last_name="Ops",
            assigned_treatment_plant=self.plant_a,
            section=self.ops_a,
            is_active=True,
        )

        self.plant_b_analyst = User.objects.create_user(
            "NCWSC91010",
            "pltb_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Ivy",
            last_name="PlantB",
            assigned_treatment_plant=self.plant_b,
            section=self.lab_b,
            is_active=True,
        )
        self.plant_b_analyst.user_permissions.add(*analyst_perms)

        self.shift_morning = Shift.objects.create(
            name="Morning Shift Test",
            treatment_plant=self.plant_a,
            start_time=time(6, 0),
            end_time=time(14, 0),
        )
        self.shift_afternoon = Shift.objects.create(
            name="Afternoon Shift Test",
            treatment_plant=self.plant_a,
            start_time=time(14, 0),
            end_time=time(22, 0),
        )
        self.shift_b_morning = Shift.objects.create(
            name="Morning Shift Beta",
            treatment_plant=self.plant_b,
            start_time=time(6, 0),
            end_time=time(14, 0),
        )
        for sec in (self.lab_a, self.ops_a):
            ShiftSectionRequirement.objects.create(
                shift=self.shift_morning,
                section=sec,
                weekday_required=5,
                weekend_required=5,
                holiday_required=5,
                minimum_required=1,
                maximum_allowed=10,
            )
        ShiftSectionRequirement.objects.create(
            shift=self.shift_afternoon,
            section=self.lab_a,
            weekday_required=3,
            weekend_required=3,
            holiday_required=3,
            minimum_required=1,
            maximum_allowed=10,
        )
        ShiftSectionRequirement.objects.create(
            shift=self.shift_b_morning,
            section=self.lab_b,
            weekday_required=2,
            weekend_required=2,
            holiday_required=2,
            minimum_required=1,
            maximum_allowed=5,
        )

        self.today = timezone.localdate()
        self.morning_now = timezone.make_aware(
            datetime.combine(self.today, time(10, 0)),
            timezone.get_current_timezone(),
        )
        self.roster_a, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=self.plant_a,
            month=self.today.month,
            year=self.today.year,
        )
        self.roster_b, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=self.plant_b,
            month=self.today.month,
            year=self.today.year,
        )
        ShiftSupervisor.objects.create(
            treatment_plant=self.plant_a,
            section=self.lab_a,
            user=self.lab_supervisor,
            is_active=True,
        )
        for staff in (
            self.analyst_1,
            self.lab_peer_same_shift,
            self.lab_supervisor,
            self.lab_peer_absent,
            self.lab_peer_leave,
        ):
            _create_shift_assignment(
                staff=staff,
                shift=self.shift_morning,
                target_date=self.today,
                roster=self.roster_a,
                supervisor=self.lab_supervisor,
            )
        ShiftAssignment.objects.filter(
            staff=self.lab_peer_absent,
            date=self.today,
        ).update(attendance_status=ShiftAssignment.ATTENDANCE_ABSENT)

        AnnualLeave.objects.bulk_create([
            AnnualLeave(
                staff=self.lab_peer_leave,
                treatment_plant=self.plant_a,
                status=AnnualLeave.STATUS_ANNUAL_LEAVE,
                start_date=self.today,
                end_date=self.today,
            )
        ])
        _create_shift_assignment(
            staff=self.lab_peer_other_shift,
            shift=self.shift_afternoon,
            target_date=self.today,
            roster=self.roster_a,
        )
        _create_shift_assignment(
            staff=self.ops_same_shift,
            shift=self.shift_morning,
            target_date=self.today,
            roster=self.roster_a,
        )
        _create_shift_assignment(
            staff=self.plant_b_analyst,
            shift=self.shift_b_morning,
            target_date=self.today,
            roster=self.roster_b,
        )

        self.chemical = Chemical.objects.create(name="Alum Test CA", code="ALUMT", grade="Commercial")
        self.supplier = Supplier.objects.create(name="Test Chem Supplier", contract_number="CNT-TEST-001")
        self.location_a = ChemicalLocation.objects.create(name="Alum Store Test", treatment_plant=self.plant_a)
        self.batch_a = ChemicalBatch.objects.create(
            batch_number="BATCH-CA-NOTIF-01",
            chemical=self.chemical,
            location=self.location_a,
            supplier=self.supplier,
            treatment_plant=self.plant_a,
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-CA-NOTIF-01",
            received_by=self.manager,
        )
        ChemicalBatchInspection.objects.create(
            batch=self.batch_a,
            attempt=1,
            package_count=10,
            sample_count=1,
            sampling_interval=Decimal("10"),
            random_start=1,
            declared_package_weight=Decimal("50.0"),
            weight_tolerance=Decimal("1.0"),
            accepted_package_count=10,
            rejected_package_count=0,
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
            completed_by=self.manager,
            completed_at=self.morning_now,
        )
        self.request_a = ChemicalAnalysisRequest.objects.create(
            batch=self.batch_a,
            delivery_date=self.today,
            requested_by=self.manager,
        )
        self.process_a = ChemicalAnalysisProcess.objects.create(
            batch=self.batch_a,
            analysis_request=self.request_a,
            status=ChemicalAnalysisProcess.WorkflowStatus.REQUESTED,
        )

    def test_assignment_notifies_scheduled_shift_section_users_but_only_analyst_can_open(self):
        with patch("alerts.tasks.generate_voice_notification.delay"), patch(
            "django.utils.timezone.now",
            return_value=self.morning_now,
        ):
            self.request_a.assign_analysts([self.analyst_1], assigned_by=self.manager, manual=True)

        open_alerts = ChemicalWorkflowAlert.objects.filter(
            analysis_request=self.request_a,
            alert_type="ca_analysis_assignment",
            acknowledged_at__isnull=True,
        )
        recipient_ids = set(open_alerts.values_list("recipient_id", flat=True))

        self.assertIn(self.analyst_1.pk, recipient_ids)
        self.assertIn(self.lab_peer_same_shift.pk, recipient_ids)
        self.assertIn(self.lab_supervisor.pk, recipient_ids)

        self.assertNotIn(self.lab_peer_absent.pk, recipient_ids)
        self.assertNotIn(self.lab_peer_leave.pk, recipient_ids)
        self.assertNotIn(self.lab_peer_other_shift.pk, recipient_ids)
        self.assertNotIn(self.ops_same_shift.pk, recipient_ids)
        self.assertNotIn(self.plant_b_analyst.pk, recipient_ids)

        analyst_feed = ChemicalAlertsService.get_user_alerts(
            user=self.analyst_1, plant=self.plant_a, is_superuser=False
        )
        analyst_items = [a for a in analyst_feed if a.get("workflow_alert_type") == "ca_analysis_assignment"]
        self.assertEqual(len(analyst_items), 1)
        self.assertTrue(analyst_items[0]["can_open"])
        self.assertTrue(analyst_items[0]["can_acknowledge"])
        self.assertTrue(analyst_items[0]["url"].endswith("/open/"))

        peer_feed = ChemicalAlertsService.get_user_alerts(
            user=self.lab_peer_same_shift, plant=self.plant_a, is_superuser=False
        )
        peer_items = [a for a in peer_feed if a.get("workflow_alert_type") == "ca_analysis_assignment"]
        self.assertEqual(len(peer_items), 1)
        self.assertFalse(peer_items[0]["can_open"])
        self.assertFalse(peer_items[0]["can_acknowledge"])
        self.assertEqual(peer_items[0]["url"], "")

        plant_b_feed = ChemicalAlertsService.get_user_alerts(
            user=self.plant_b_analyst, plant=self.plant_b, is_superuser=False
        )
        self.assertFalse(any(a.get("workflow_alert_type") == "ca_analysis_assignment" for a in plant_b_feed))

        peer_alert = open_alerts.get(recipient=self.lab_peer_same_shift)
        self.client.force_login(self.lab_peer_same_shift)
        res_open_peer = self.client.get(f"/ca/notifications/workflow/{peer_alert.pk}/open/")
        self.assertEqual(res_open_peer.status_code, 403)

        res_ack_peer = self.client.post(f"/accounts/notifications/ca_workflow_alert_{peer_alert.pk}/ack/")
        self.assertEqual(res_ack_peer.status_code, 404)
        peer_alert.refresh_from_db()
        self.assertIsNone(peer_alert.acknowledged_at)

        self.client.force_login(self.plant_b_analyst)
        res_open_other_plant = self.client.get(f"/ca/notifications/workflow/{peer_alert.pk}/open/")
        self.assertEqual(res_open_other_plant.status_code, 404)

    def test_reassignment_closes_previous_round_and_transfers_open_permission_to_reassigned_analyst(self):
        _create_shift_assignment(
            staff=self.analyst_2,
            shift=self.shift_afternoon,
            target_date=self.today,
            roster=self.roster_a,
        )
        afternoon_now = timezone.make_aware(
            datetime.combine(self.today, time(16, 0)),
            timezone.get_current_timezone(),
        )

        with patch("alerts.tasks.generate_voice_notification.delay"):
            with patch("django.utils.timezone.now", return_value=self.morning_now):
                self.request_a.assign_analysts([self.analyst_1], assigned_by=self.manager, manual=True)
            first_round_analyst1_alert = ChemicalWorkflowAlert.objects.get(
                analysis_request=self.request_a,
                alert_type="ca_analysis_assignment",
                recipient=self.analyst_1,
            )

            with patch("django.utils.timezone.now", return_value=afternoon_now):
                self.request_a.assign_analysts([self.analyst_2], assigned_by=self.manager, manual=True)

        first_round_analyst1_alert.refresh_from_db()
        self.assertIsNotNone(first_round_analyst1_alert.acknowledged_at)

        self.client.force_login(self.analyst_1)
        self.assertEqual(
            self.client.get(f"/ca/notifications/workflow/{first_round_analyst1_alert.pk}/open/").status_code,
            403,
        )

        new_open = ChemicalWorkflowAlert.objects.filter(
            analysis_request=self.request_a,
            alert_type="ca_analysis_assignment",
            acknowledged_at__isnull=True,
        )
        new_recipient_ids = set(new_open.values_list("recipient_id", flat=True))
        self.assertEqual(new_recipient_ids, {self.analyst_2.pk, self.lab_peer_other_shift.pk})

        peer_afternoon_alert = new_open.get(recipient=self.lab_peer_other_shift)
        self.client.force_login(self.lab_peer_other_shift)
        self.assertEqual(
            self.client.get(f"/ca/notifications/workflow/{peer_afternoon_alert.pk}/open/").status_code,
            403,
        )

        analyst2_alert = new_open.get(recipient=self.analyst_2)
        self.client.force_login(self.analyst_2)
        res_open = self.client.get(f"/ca/notifications/workflow/{analyst2_alert.pk}/open/")
        self.assertEqual(res_open.status_code, 302)

        self.assertFalse(
            ChemicalWorkflowAlert.objects.filter(
                analysis_request=self.request_a,
                alert_type="ca_analysis_assignment",
                acknowledged_at__isnull=True,
            ).exists()
        )

    def test_overnight_shift_resolves_previous_day_roster_and_notifies_peers(self):
        shift_night = Shift.objects.create(
            name="Night Shift Test",
            treatment_plant=self.plant_a,
            start_time=time(22, 0),
            end_time=time(6, 0),
        )
        ShiftSectionRequirement.objects.create(
            shift=shift_night,
            section=self.lab_a,
            weekday_required=2,
            weekend_required=2,
            holiday_required=2,
            minimum_required=1,
            maximum_allowed=5,
        )
        night_peer = User.objects.create_user(
            "NCWSC91011",
            "ngt1_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Night",
            last_name="Peer",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )
        night_analyst = User.objects.create_user(
            "NCWSC91012",
            "ngta_ca_test@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Night",
            last_name="Analyst",
            assigned_treatment_plant=self.plant_a,
            section=self.lab_a,
            is_active=True,
        )
        night_analyst.user_permissions.set(self.analyst_1.user_permissions.all())
        yesterday = self.today - timedelta(days=1)
        yesterday_roster, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=self.plant_a,
            month=yesterday.month,
            year=yesterday.year,
        )
        _create_shift_assignment(
            staff=night_analyst,
            shift=shift_night,
            target_date=yesterday,
            roster=yesterday_roster,
        )
        _create_shift_assignment(
            staff=night_peer,
            shift=shift_night,
            target_date=yesterday,
            roster=yesterday_roster,
        )
        night_now = timezone.make_aware(
            datetime.combine(self.today, time(2, 30)),
            timezone.get_current_timezone(),
        )
        with patch("alerts.tasks.generate_voice_notification.delay"), patch(
            "django.utils.timezone.now",
            return_value=night_now,
        ):
            self.request_a.assign_analysts([night_analyst], assigned_by=self.manager, manual=True)

        open_alerts = ChemicalWorkflowAlert.objects.filter(
            analysis_request=self.request_a,
            alert_type="ca_analysis_assignment",
            acknowledged_at__isnull=True,
        )
        recipient_ids = set(open_alerts.values_list("recipient_id", flat=True))
        self.assertEqual(recipient_ids, {night_analyst.pk, night_peer.pk})

        peer_alert = open_alerts.get(recipient=night_peer)
        self.client.force_login(night_peer)
        self.assertEqual(
            self.client.get(f"/ca/notifications/workflow/{peer_alert.pk}/open/").status_code,
            403,
        )
        analyst_alert = open_alerts.get(recipient=night_analyst)
        self.client.force_login(night_analyst)
        self.assertEqual(
            self.client.get(f"/ca/notifications/workflow/{analyst_alert.pk}/open/").status_code,
            302,
        )


class ChemicalSpecificPhProcedureTests(TestCase):
    """Verify chemical-aware pH procedures and strict pH method matching."""

    def test_ph_procedure_selects_aluminium_sulphate_vs_pac(self):
        alum = Chemical(name="Aluminium Sulphate", code="Al₂(SO₄)₃·18H₂O")
        pac = Chemical(name="Polyaluminium Chloride 18E", code="PAC-18E")

        alum_proc = ph_procedure_for_chemical(chemical=alum)
        pac_proc = ph_procedure_for_chemical(chemical=pac)

        self.assertEqual(alum_proc["key"], "alum_ph_1pct_wv_v1")
        self.assertEqual(alum_proc["title"], "Aluminium Sulphate sample preparation and pH measurement")
        self.assertEqual(alum_proc["method_name"], ALUMINIUM_SULPHATE_PH_METHOD_NAME)
        self.assertIn("5 seconds", alum_proc["description"])
        self.assertTrue(any("1.00 g" in step and "Aluminium Sulphate" in step for step in alum_proc["steps"]))
        self.assertFalse(any("PAC" in step for step in alum_proc["steps"]))

        self.assertEqual(pac_proc["key"], "pac_ph_dilution_v1")
        self.assertEqual(pac_proc["title"], "PAC sample preparation and pH measurement")
        self.assertEqual(pac_proc["method_name"], PAC_PH_METHOD_NAME)
        self.assertIn("5 seconds", pac_proc["description"])
        self.assertTrue(any("liquid PAC" in step for step in pac_proc["steps"]))

    def test_cross_chemical_ph_method_is_rejected_by_specification_clean(self):
        alum = Chemical.objects.create(name="Aluminium Sulphate Unit", code="ALUM-PH-T")
        pac = Chemical.objects.create(name="Polyaluminium Chloride Unit", code="PAC-PH-T")

        alum_method = ChemicalAnalysisMethod.objects.get(method=ALUMINIUM_SULPHATE_PH_METHOD_NAME)
        pac_method = ChemicalAnalysisMethod.objects.get(method=PAC_PH_METHOD_NAME)

        ok_alum, _ = ph_method_matches_chemical(alum_method, alum)
        self.assertTrue(ok_alum)
        bad_alum, msg_alum = ph_method_matches_chemical(pac_method, alum)
        self.assertFalse(bad_alum)
        self.assertIn("PAC", msg_alum)

        ok_pac, _ = ph_method_matches_chemical(pac_method, pac)
        self.assertTrue(ok_pac)
        bad_pac, msg_pac = ph_method_matches_chemical(alum_method, pac)
        self.assertFalse(bad_pac)
        self.assertIn("Aluminium Sulphate", msg_pac)

        spec = ChemicalSpecification(
            chemical=alum,
            parameter_name="pH",
            unit="pH",
            method=pac_method,
            min_limit=Decimal("3.0"),
            max_limit=Decimal("5.0"),
        )
        with self.assertRaises(ValidationError) as ctx:
            spec.clean()
        self.assertIn("method", ctx.exception.message_dict)


class PermissionPopupAndExecutiveMessageTests(TestCase):
    """Verify executive 54-second popup permission handling and consult messaging."""

    def setUp(self):
        self.plant = TreatmentPlant.objects.create(name="Plant Popup Test", code="PPT")
        self.lab = Section.objects.create(code="PPT-LAB", name="Laboratory", treatment_plant=self.plant, is_active=True)

        analyst_perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(*ANALYST_PERMISSION_CODENAMES, "view_chemicalbatch", "view_chemicalanalysisrequest"),
            )
        )
        self.assigned_analyst = User.objects.create_user(
            "NCWSC93001",
            "assigned_popup@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Jane",
            last_name="Wanjiku",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.assigned_analyst.user_permissions.add(*analyst_perms)

        self.second_analyst = User.objects.create_user(
            "NCWSC93002",
            "second_popup@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="John",
            last_name="Kamau",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.second_analyst.user_permissions.add(*analyst_perms)

        self.unassigned_peer = User.objects.create_user(
            "NCWSC93003",
            "peer_popup@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Mary",
            last_name="Achieng",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.unassigned_peer.user_permissions.add(*analyst_perms)
        _roster_test_analysts(
            plant=self.plant,
            lab=self.lab,
            analysts=(self.assigned_analyst, self.second_analyst),
            shift_name="Popup Test Shift",
        )

        self.chemical = Chemical.objects.create(name="PAC Popup Test", code="PAC-POP")
        self.supplier = Supplier.objects.create(name="Popup Supplier Ltd", contract_number="CNT-POPUP-001")
        self.location = ChemicalLocation.objects.create(name="Popup Store Test", treatment_plant=self.plant)
        self.batch = ChemicalBatch.objects.create(
            chemical=self.chemical,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-POPUP-001",
            sample_id="SMP-POPUP-001",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-POPUP-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.assigned_analyst,
        )
        ChemicalBatchInspection.objects.create(
            batch=self.batch,
            attempt=1,
            package_count=10,
            sample_count=1,
            sampling_interval=Decimal("10"),
            random_start=1,
            declared_package_weight=Decimal("50.0"),
            weight_tolerance=Decimal("1.0"),
            accepted_package_count=10,
            rejected_package_count=0,
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
            completed_by=self.assigned_analyst,
            completed_at=timezone.now(),
        )
        self.analysis_request = ChemicalAnalysisRequest.objects.create(
            batch=self.batch,
            delivery_date=timezone.localdate(),
            requested_by=self.assigned_analyst,
        )
        self.analysis_request.assigned_analysts.set([self.assigned_analyst.pk])
        self.peer_alert = ChemicalWorkflowAlert.objects.create(
            analysis_request=self.analysis_request,
            batch=self.batch,
            recipient=self.unassigned_peer,
            alert_type="ca_analysis_assignment",
            title="New chemical analysis assignment",
            message="Batch awaiting assigned analyst.",
            dedupe_key=f"ca_analysis_assignment:{self.analysis_request.pk}:1:{self.unassigned_peer.pk}",
        )

    def test_assigned_analyst_consult_message_formats_single_multi_and_fallback(self):
        from ca.services.policies import assigned_analyst_consult_message

        self.assertEqual(
            assigned_analyst_consult_message(self.analysis_request),
            "You are not assigned to perform this chemical analysis. Consult Jane Wanjiku.",
        )
        self.analysis_request.assigned_analysts.set([self.assigned_analyst.pk, self.second_analyst.pk])
        self.assertEqual(
            assigned_analyst_consult_message(self.analysis_request),
            "You are not assigned to perform this chemical analysis. Consult Jane Wanjiku, John Kamau.",
        )
        self.analysis_request.assigned_analysts.clear()
        self.assertEqual(
            assigned_analyst_consult_message(self.analysis_request),
            "You are not assigned to perform this chemical analysis. Consult the Laboratory Section Supervisor.",
        )

    def test_direct_permission_denied_renders_compact_5s_popup_with_403_status(self):
        self.client.force_login(self.unassigned_peer)
        response = self.client.get(f"/ca/notifications/workflow/{self.peer_alert.pk}/open/")
        self.assertEqual(response.status_code, 403)
        body = response.content.decode("utf-8")
        self.assertIn("You are not assigned to perform this chemical analysis. Consult Jane Wanjiku.", body)
        self.assertIn("qad-permission-popups-data", body)
        self.assertIn("5000", body)

    def test_in_app_click_with_referer_redirects_and_renders_5s_popup_once(self):
        self.client.force_login(self.unassigned_peer)
        response = self.client.get(
            f"/ca/notifications/workflow/{self.peer_alert.pk}/open/",
            HTTP_REFERER="http://testserver/ca/",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "http://testserver/ca/")

        popups = self.client.session.get("_qad_permission_popups")
        self.assertEqual(len(popups), 1)
        self.assertEqual(popups[0]["duration_ms"], 5000)
        self.assertEqual(
            popups[0]["message"],
            "You are not assigned to perform this chemical analysis. Consult Jane Wanjiku.",
        )

        target_res = self.client.get("/ca/")
        self.assertEqual(target_res.status_code, 200)
        html = target_res.content.decode("utf-8")
        self.assertIn("You are not assigned to perform this chemical analysis. Consult Jane Wanjiku.", html)
        self.assertIn("qad-permission-popups-data", html)
        self.assertIn("permission_popup.js", html)

        # Popup queue is consumed once and does not linger on subsequent loads.
        second_res = self.client.get("/ca/")
        self.assertNotIn("qad-permission-popups-data", second_res.content.decode("utf-8"))

    def test_json_permission_denied_and_server_error_handlers(self):
        from django.test import RequestFactory
        from core.views import server_error_view

        self.client.force_login(self.unassigned_peer)
        ajax_res = self.client.get(
            f"/ca/notifications/workflow/{self.peer_alert.pk}/open/",
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ajax_res.status_code, 403)
        payload = ajax_res.json()
        self.assertFalse(payload["success"])
        self.assertEqual(payload["code"], "permission_denied")
        self.assertEqual(payload["duration_ms"], 5000)
        self.assertEqual(
            payload["message"],
            "You are not assigned to perform this chemical analysis. Consult Jane Wanjiku.",
        )

        rf = RequestFactory()
        req = rf.get("/ca/batches/17/workflow/record_result/")
        err_res = server_error_view(req)
        self.assertEqual(err_res.status_code, 500)
        err_html = err_res.content.decode("utf-8")
        self.assertIn("qad-permission-popups-data", err_html)
        self.assertIn("5000", err_html)
        self.assertNotIn("¯\\_(ツ)_/¯", err_html)

    def test_my_tasks_keeps_denied_actions_in_place_without_workflow_redirect(self):
        from viewflow.workflow.models import Task
        from ca.chemical_flow import ChemicalAnalysisFlow

        superuser = User.objects.create_superuser(
            "NCWSC93099",
            "admin_popup@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Sammy",
            last_name="Wanjala",
            is_active=True,
        )
        process = ChemicalAnalysisProcess.objects.create(
            flow_class=ChemicalAnalysisFlow,
            batch=self.batch,
            analysis_request=self.analysis_request,
            status=ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
        )
        task = Task.objects.create(
            process=process,
            flow_task=ChemicalAnalysisFlow.record_result,
            status="ASSIGNED",
            owner=superuser,
            owner_permission="ca.record_chemical_result",
        )

        self.client.force_login(superuser)
        tasks_res = self.client.get("/ca/tasks/")
        self.assertEqual(tasks_res.status_code, 200)
        html = tasks_res.content.decode("utf-8")
        execute_url = f"/ca/workflow/{process.pk}/record_result/{task.pk}/execute/"
        self.assertNotIn(f'href="{execute_url}"', html)
        self.assertIn(
            'data-my-work-denied="You are not assigned to perform this chemical analysis. Consult Jane Wanjiku."',
            html,
        )
        self.assertIn("Jane Wanjiku", html)

        # Unassigned peer attempting AJAX claim receives 403 JSON without mutating owner or redirecting.
        self.client.force_login(self.unassigned_peer)
        claim_res = self.client.post(
            f"/ca/batches/{self.batch.pk}/tasks/{task.pk}/claim/",
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(claim_res.status_code, 403)
        self.assertEqual(
            claim_res.json()["message"],
            "You are not assigned to perform this chemical analysis. Consult Jane Wanjiku.",
        )
        task.refresh_from_db()
        self.assertEqual(task.owner_id, superuser.pk)

        # Preflight check returns 403 JSON without queuing popups on other pages.
        self.client.force_login(superuser)
        preflight_res = self.client.get(
            execute_url,
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_X_QAD_ACCESS_CHECK="1",
        )
        self.assertEqual(preflight_res.status_code, 403)
        self.assertEqual(preflight_res.json()["duration_ms"], 5000)
        self.assertIsNone(self.client.session.get("_qad_permission_popups"))

        # Batch detail waiting banner must show assigned analyst (Jane Wanjiku), not task.owner (Sammy Wanjala).
        batch_res = self.client.get(f"/ca/batches/{self.batch.pk}/?stage=analysis")
        self.assertEqual(batch_res.status_code, 200)
        batch_html = batch_res.content.decode("utf-8")
        self.assertIn("Waiting for the authorized Analyst (Jane Wanjiku)", batch_html)
        self.assertNotIn("Waiting for the authorized Analyst (Sammy Wanjala)", batch_html)

        # Quality stage must also render cleanly without AttributeError when inspecting active tasks.
        quality_res = self.client.get(f"/ca/batches/{self.batch.pk}/?stage=quality")
        self.assertEqual(quality_res.status_code, 200)


class ReceivingChecklistTests(TestCase):
    """Verify the 8-point Pass/Fail receiving checklist model and form behavior."""

    def setUp(self):
        self.plant = TreatmentPlant.objects.create(name="Plant Checklist Test", code="PCT")
        self.lab = Section.objects.create(code="PCT-LAB", name="Laboratory", treatment_plant=self.plant, is_active=True)
        self.analyst = User.objects.create_user(
            "NCWSC94001",
            "chk_analyst@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Grace",
            last_name="Mutua",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.chemical = Chemical.objects.create(name="Aluminium Sulphate Checklist", code="AL-CHK")
        self.supplier = Supplier.objects.create(name="Checklist Supplier", contract_number="CNT-CHK-001")
        self.location = ChemicalLocation.objects.create(name="Checklist Store", treatment_plant=self.plant)
        self.batch = ChemicalBatch.objects.create(
            chemical=self.chemical,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-CHK-001",
            sample_id="SMP-CHK-001",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-CHK-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.analyst,
        )
        ChemicalBatchInspection.objects.create(
            batch=self.batch,
            attempt=1,
            package_count=10,
            sample_count=1,
            sampling_interval=Decimal("10"),
            random_start=1,
            declared_package_weight=Decimal("50.0"),
            weight_tolerance=Decimal("1.0"),
            accepted_package_count=10,
            rejected_package_count=0,
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
            completed_by=self.analyst,
            completed_at=timezone.now(),
        )
        self.analysis_request = ChemicalAnalysisRequest.objects.create(
            batch=self.batch,
            delivery_date=timezone.localdate(),
            requested_by=self.analyst,
        )

    def test_receiving_checklist_has_10_chemical_checks_in_two_columns(self):
        from ca.forms import ChecklistForm
        from ca.models import CHEMICAL_RECEIVING_CHECKLIST

        expected_labels = [
            "Confirm sample homogeneity and absence of phase separation, caking, or stratification",
            "Verify absence of moisture ingress, deliquescence, or hygroscopic agglomeration",
            "Confirm absence of thermal degradation, crystallization, or precipitate formation",
            "Verify absence of photochemical decomposition, premature oxidation, or carbonation",
            "Confirm chemical colour, clarity, and optical profile match analytical specification",
            "Verify absence of abnormal odour, off-gassing, or active volatile constituent loss",
            "Confirm analytical sample vessel chemical inertness and airtight hermetic seal",
            "Verify Certificate of Analysis (COA) active assay concentration and impurity profile",
            "Confirm Safety Data Sheet (SDS) reactivity hazards, acid digestion, and masking protocol",
            "Verify sample preservation integrity and valid analytical holding window prior to assay",
        ]
        self.assertLessEqual(len(CHEMICAL_RECEIVING_CHECKLIST), 10)
        self.assertEqual([label for _k, label in CHEMICAL_RECEIVING_CHECKLIST], expected_labels)

        form_empty = ChecklistForm(data={}, request=self.analysis_request, user=self.analyst, batch=self.batch)
        self.assertFalse(form_empty.is_valid())
        for key, _label in CHEMICAL_RECEIVING_CHECKLIST:
            self.assertIn(key, form_empty.errors)

        fail_data = {key: "PASS" for key, _label in CHEMICAL_RECEIVING_CHECKLIST}
        fail_data["coa_assay_baseline_alignment"] = "FAIL"
        form_fail = ChecklistForm(data=fail_data, request=self.analysis_request, user=self.analyst, batch=self.batch)
        self.assertFalse(form_fail.is_valid())
        self.assertIn("coa_assay_baseline_alignment", form_fail.errors)

        pass_data = {key: "PASS" for key, _label in CHEMICAL_RECEIVING_CHECKLIST}
        form_pass = ChecklistForm(data=pass_data, request=self.analysis_request, user=self.analyst, batch=self.batch)
        self.assertTrue(form_pass.is_valid(), form_pass.errors.as_json())
        checklist = form_pass.save()
        self.assertTrue(checklist.records_verified)
        self.assertEqual(len(checklist.receiving_checks), 10)
        self.assertTrue(all(v == "PASS" for v in checklist.receiving_checks.values()))
        checklist.validate_completion_requirements(request=self.analysis_request, batch=self.batch)


class TwoDecimalResultTests(TestCase):
    """Verify chemical test results are always quantized and formatted to 2 decimal places."""

    def setUp(self):
        self.plant = TreatmentPlant.objects.create(name="Plant 2DP Test", code="P2D")
        self.lab = Section.objects.create(code="P2D-LAB", name="Laboratory", treatment_plant=self.plant, is_active=True)
        analyst_perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(*ANALYST_PERMISSION_CODENAMES, "view_chemicalbatch"),
            )
        )
        self.analyst = User.objects.create_user(
            "NCWSC95001",
            "twodp@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Peter",
            last_name="Kariuki",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.analyst.user_permissions.add(*analyst_perms)

        self.chemical = Chemical.objects.create(name="Alum 2DP", code="AL-2DP")
        self.method = ChemicalAnalysisMethod.objects.create(
            method="Gravimetric Test 2DP",
            kebs_reference="KS-05-459-TEST",
            unit="%",
            rounding_precision=2,
            rounding_mode="HALF_UP",
        )
        self.param = ChemicalSpecification.objects.create(
            chemical=self.chemical,
            parameter_name="Alumina",
            unit="%",
            method=self.method,
            min_limit=Decimal("16.50"),
            max_limit=Decimal("18.00"),
            is_required=True,
        )
        self.supplier = Supplier.objects.create(name="2DP Supplier", contract_number="CNT-2DP-001")
        self.location = ChemicalLocation.objects.create(name="2DP Store", treatment_plant=self.plant)
        self.batch = ChemicalBatch.objects.create(
            chemical=self.chemical,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-2DP-001",
            sample_id="SMP-2DP-001",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-2DP-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.analyst,
        )

    def test_helpers_model_snapshot_remark_and_form_always_two_decimals(self):
        from ca.forms import BatchTestResultForm
        from ca.models import (
            BatchTestResult,
            ChemicalOOSInvestigation,
            format_test_result_value,
            quantize_test_result_value,
        )

        self.assertEqual(quantize_test_result_value(Decimal("14.565")), Decimal("14.57"))
        self.assertEqual(format_test_result_value(Decimal("7")), "7.00")
        self.assertEqual(format_test_result_value(Decimal("14.5")), "14.50")

        res = BatchTestResult.objects.create(
            batch=self.batch,
            parameter=self.param,
            value=Decimal("17.0000"),
            status=BatchTestResult.Status.PASS,
            analyst=self.analyst,
        )
        res.refresh_from_db()
        self.assertEqual(res.display_value, "17.00")
        self.assertIn("17.00 %", res.auto_remark)

        snapshot = ChemicalOOSInvestigation.result_snapshot(res)
        self.assertEqual(snapshot["value"], "17.00")

        form = BatchTestResultForm(
            data={
                "parameter": self.param.pk,
                "value": "17.345",
                "status": BatchTestResult.Status.PASS,
            },
            batch=self.batch,
            analyst=self.analyst,
            instance=res,
        )
        form.data = form.data.copy()
        form.data["revision_reason"] = "Update measurement check"
        self.assertTrue(form.is_valid(), form.errors.as_json())
        self.assertEqual(form.cleaned_data["value"], Decimal("17.35"))


class BasicityOverhaulTests(TestCase):
    """Verify Kemira PAC & Aluminium Sulphate Basicity overhaul and removed traceability fields."""

    def setUp(self):
        from ca.assay_procedures import (
            ALUMINIUM_SULPHATE_BASICITY_METHOD_NAME,
            KEMIRA_BASICITY_FORMULA,
            PAC_BASICITY_METHOD_NAME,
        )
        from inventory.models import Category, LaboratoryReagent
        from standardization.models import Standardization

        self.plant = TreatmentPlant.objects.create(name="Plant Basicity Test", code="PBT")
        self.lab = Section.objects.create(
            code="PBT-LAB", name="Laboratory", treatment_plant=self.plant, is_active=True
        )
        analyst_perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(*ANALYST_PERMISSION_CODENAMES, "view_chemicalbatch"),
            )
        )
        self.analyst = User.objects.create_user(
            "NCWSC96001",
            "basicity@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Mercy",
            last_name="Wambui",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.analyst.user_permissions.add(*analyst_perms)

        def _basicity_inputs(alumina_hint):
            return [
                {"name": "m", "label": "Sample mass (m)", "unit": "g", "type": "decimal", "required": True, "min_value": 0.1},
                {"name": "V2", "label": "Volume of 0.25 M H2SO4 (V2)", "unit": "mL", "type": "decimal", "required": True, "min_value": 0.1},
                {"name": "C2", "label": "Molarity of H2SO4 (C2)", "unit": "M", "type": "decimal", "required": True, "min_value": 0.01},
                {"name": "V1", "label": "NaOH back-titration volume (V1)", "unit": "mL", "type": "decimal", "required": True, "min_value": 0.0},
                {
                    "name": "C1",
                    "label": "Standardized NaOH molarity (C1)",
                    "unit": "M",
                    "type": "decimal",
                    "required": True,
                    "min_value": 0.01,
                    "uses_standardization": True,
                    "standardization_value": "actual_normality",
                },
                {"name": "al2o3_percent", "label": alumina_hint, "unit": "% m/m", "type": "decimal", "required": True, "min_value": 0.1, "max_value": 60},
                {"name": "silicon_percent", "label": "Silicone / Si content (% Si)", "unit": "%", "type": "decimal", "required": True, "min_value": 0.0, "max_value": 20},
            ]

        self.pac_method, _ = ChemicalAnalysisMethod.objects.get_or_create(
            method=PAC_BASICITY_METHOD_NAME,
            version=1,
            defaults={
                "kebs_reference": "KEMIRA-PAC-BASICITY",
                "unit": "%",
                "rounding_precision": 2,
                "rounding_mode": "HALF_UP",
                "formula": KEMIRA_BASICITY_FORMULA,
                "inputs_structure": _basicity_inputs("PAC % Al2O3 content"),
                "tags": ["basicity", "pac", "kemira_pac", "polyaluminium_chloride"],
                "is_active": True,
            },
        )
        self.alum_method, _ = ChemicalAnalysisMethod.objects.get_or_create(
            method=ALUMINIUM_SULPHATE_BASICITY_METHOD_NAME,
            version=1,
            defaults={
                "kebs_reference": "ALUM-KF-BASICITY",
                "unit": "% m/m",
                "rounding_precision": 2,
                "rounding_mode": "HALF_UP",
                "formula": KEMIRA_BASICITY_FORMULA,
                "inputs_structure": _basicity_inputs("Alum % Al2O3 content"),
                "tags": ["basicity", "alum", "solid_alum", "aluminium_sulphate"],
                "is_active": True,
            },
        )
        self.al2o3_method = ChemicalAnalysisMethod.objects.create(
            method="Al2O3 EDTA Back-Titration Basicity Test",
            kebs_reference="KS-AL2O3-TEST",
            unit="% m/m",
            rounding_precision=2,
            rounding_mode="HALF_UP",
        )

        self.pac = Chemical.objects.create(name="Polyaluminium Chloride Test PAC", code="PAC-BAS-T")
        self.alum = Chemical.objects.create(name="Aluminium Sulphate Test Alum", code="ALUM-BAS-T")

        self.pac_al2o3_spec = ChemicalSpecification.objects.create(
            chemical=self.pac,
            parameter_name="Al2O3",
            unit="% m/m",
            method=self.al2o3_method,
            min_limit=Decimal("16.50"),
            max_limit=Decimal("18.50"),
            is_required=True,
        )
        self.pac_basicity_spec = ChemicalSpecification.objects.create(
            chemical=self.pac,
            parameter_name="Basicity",
            unit="%",
            method=self.pac_method,
            min_limit=Decimal("35.01"),
            is_required=True,
        )
        self.alum_basicity_spec = ChemicalSpecification.objects.create(
            chemical=self.alum,
            parameter_name="Basicity",
            unit="% m/m",
            method=self.alum_method,
            min_limit=Decimal("36.00"),
            max_limit=Decimal("49.00"),
            is_required=True,
        )

        self.supplier = Supplier.objects.create(name="Basicity Supplier", contract_number="CNT-BAS-001")
        self.location = ChemicalLocation.objects.create(name="Basicity Store", treatment_plant=self.plant)
        self.pac_batch = ChemicalBatch.objects.create(
            chemical=self.pac,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-PAC-BAS-001",
            sample_id="SMP-PAC-BAS-001",
            package_count=12,
            package_weight=Decimal("250.0"),
            delivery_note_number="DN-PAC-BAS-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.analyst,
        )
        self.alum_batch = ChemicalBatch.objects.create(
            chemical=self.alum,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-ALUM-BAS-001",
            sample_id="SMP-ALUM-BAS-001",
            package_count=15,
            package_weight=Decimal("50.0"),
            delivery_note_number="DN-ALUM-BAS-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.analyst,
        )

        cat, _ = Category.objects.get_or_create(name="Basicity Reagents")
        self.naoh = LaboratoryReagent.objects.create(
            rname="Sodium Hydroxide 0.2M",
            quantity=Decimal("500.00"),
            category=cat,
            normality=Decimal("0.2000"),
        )
        self.khp = LaboratoryReagent.objects.create(
            rname="Potassium Hydrogen Phthalate",
            quantity=Decimal("100.00"),
            category=cat,
            normality=Decimal("0.2000"),
        )
        self.standardization = Standardization.objects.create(
            titrant=self.naoh,
            standard=self.khp,
            standard_normality=Decimal("0.2000"),
            aliquot_volume_ml=Decimal("25.00"),
            titre1=Decimal("25.00"),
            titre2=Decimal("25.00"),
            titre3=Decimal("25.00"),
            prepared_by=self.analyst,
            preparation_date=timezone.localdate(),
        )

    def test_kemira_basicity_metrics_and_formula_evaluation(self):
        from ca.assay_procedures import compute_kemira_basicity_metrics
        from ca.models import quantize_test_result_value

        metrics = compute_kemira_basicity_metrics(
            m="2.00",
            v2="20.00",
            c2="0.25",
            v1="2.40",
            c1="0.20",
            al2o3_percent="17.46",
            silicon_percent="0.00",
        )
        self.assertEqual(metrics["h_added_mmol"], Decimal("10.00"))
        self.assertEqual(metrics["naoh_titrated_mmol"], Decimal("0.48"))
        self.assertEqual(metrics["bound_oh_mol_per_kg"], Decimal("4.76"))
        self.assertEqual(metrics["al_mol_per_kg"], Decimal("3.42"))
        self.assertEqual(metrics["oh_al_ratio"], Decimal("1.39"))
        self.assertEqual(metrics["basicity_percent"], Decimal("46.33"))

        evaluated = quantize_test_result_value(
            self.pac_method.evaluate(
                {
                    "m": 2.0,
                    "V2": 20.0,
                    "C2": 0.25,
                    "V1": 2.4,
                    "C1": 0.2,
                    "al2o3_percent": 17.46,
                    "silicon_percent": 0.0,
                }
            )
        )
        self.assertEqual(evaluated, Decimal("46.33"))

    def test_pac_and_alum_basicity_forms_exclude_traceability_fields_and_enforce_safeguards(self):
        from ca.forms import FormulaDrivenChemicalAnalysisForm
        from ca.models import BatchTestResult, quantize_test_result_value

        BatchTestResult.objects.create(
            batch=self.pac_batch,
            parameter=self.pac_al2o3_spec,
            value=Decimal("17.46"),
            status=BatchTestResult.Status.PASS,
            analyst=self.analyst,
        )

        removed_fields = (
            "reference_standard_name",
            "reference_standard_lot",
            "reagent_lot_numbers",
            "expanded_uncertainty",
            "uncertainty_coverage_factor",
        )

        pac_form = FormulaDrivenChemicalAnalysisForm(
            parameter=self.pac_basicity_spec,
            batch=self.pac_batch,
            analyst=self.analyst,
        )
        for field_name in removed_fields:
            self.assertNotIn(field_name, pac_form.fields)

        self.assertTrue(pac_form.is_basicity_measurement)
        self.assertTrue(pac_form.standardization_mandatory)
        self.assertEqual(pac_form.fields["m"].initial, "2.00")
        self.assertEqual(pac_form.fields["V2"].initial, "20.00")
        self.assertEqual(pac_form.fields["C2"].initial, "0.25")
        self.assertEqual(pac_form.fields["silicon_percent"].initial, "0.00")
        self.assertEqual(pac_form.fields["al2o3_percent"].initial, "17.46")
        self.assertEqual(pac_form.fields["al2o3_percent"].widget.attrs.get("readonly"), "readonly")

        alum_form = FormulaDrivenChemicalAnalysisForm(
            parameter=self.alum_basicity_spec,
            batch=self.alum_batch,
            analyst=self.analyst,
        )
        for field_name in removed_fields:
            self.assertNotIn(field_name, alum_form.fields)
        self.assertTrue(alum_form.is_basicity_measurement)
        self.assertTrue(alum_form.standardization_mandatory)

        # Missing standardization must fail.
        invalid_no_std = FormulaDrivenChemicalAnalysisForm(
            data={
                "m": "2.00",
                "V2": "20.00",
                "C2": "0.25",
                "V1": "2.40",
                "C1": "0.20",
                "al2o3_percent": "17.46",
                "silicon_percent": "0.00",
            },
            parameter=self.pac_basicity_spec,
            batch=self.pac_batch,
            analyst=self.analyst,
        )
        self.assertFalse(invalid_no_std.is_valid())
        self.assertIn("standardization", invalid_no_std.errors)

        # Excess NaOH back-titre (V1*C1 > 2*V2*C2) must be rejected cleanly on V1.
        invalid_over_titration = FormulaDrivenChemicalAnalysisForm(
            data={
                "standardization": str(self.standardization.pk),
                "m": "2.00",
                "V2": "20.00",
                "C2": "0.25",
                "V1": "60.00",
                "C1": "0.20",
                "al2o3_percent": "17.46",
                "silicon_percent": "0.00",
            },
            parameter=self.pac_basicity_spec,
            batch=self.pac_batch,
            analyst=self.analyst,
        )
        self.assertFalse(invalid_over_titration.is_valid())
        self.assertIn("V1", invalid_over_titration.errors)

        # Valid submission uses linked batch Al2O3 (ignores spoofed POST value) and computes 46.33%.
        valid_form = FormulaDrivenChemicalAnalysisForm(
            data={
                "standardization": str(self.standardization.pk),
                "m": "2.00",
                "V2": "20.00",
                "C2": "0.25",
                "V1": "2.40",
                "C1": "0.99",
                "al2o3_percent": "9.99",
                "silicon_percent": "0.00",
            },
            parameter=self.pac_basicity_spec,
            batch=self.pac_batch,
            analyst=self.analyst,
        )
        self.assertTrue(valid_form.is_valid(), valid_form.errors.as_json())
        self.assertEqual(valid_form.cleaned_data["al2o3_percent"], Decimal("17.46"))
        self.assertEqual(valid_form.cleaned_data["C1"], Decimal("0.2000"))
        evaluated = quantize_test_result_value(self.pac_method.evaluate(valid_form.as_input_dictionary()))
        self.assertEqual(evaluated, Decimal("46.33"))

    def test_basicity_method_matching_and_procedure_differentiation(self):
        from ca.assay_procedures import (
            basicity_method_matches_chemical,
            basicity_procedure_for_chemical,
        )

        pac_proc = basicity_procedure_for_chemical(chemical=self.pac)
        alum_proc = basicity_procedure_for_chemical(chemical=self.alum)

        self.assertEqual(pac_proc["chemical_family"], "pac")
        self.assertIn("plastic beaker", " ".join(pac_proc["steps"]).lower())
        self.assertEqual(alum_proc["chemical_family"], "aluminium_sulphate")
        self.assertIn("stones, crystals, or pellets", " ".join(alum_proc["steps"]).lower())

        ok_mismatch_pac, msg_pac = basicity_method_matches_chemical(self.alum_method, self.pac)
        self.assertFalse(ok_mismatch_pac)
        self.assertIn("Aluminium Sulphate", msg_pac)

        ok_mismatch_alum, msg_alum = basicity_method_matches_chemical(self.pac_method, self.alum)
        self.assertFalse(ok_mismatch_alum)
        self.assertIn("PAC", msg_alum)

        wrong_spec = ChemicalSpecification(
            chemical=self.alum,
            parameter_name="Basicity",
            unit="% m/m",
            method=self.pac_method,
            is_required=True,
        )
        with self.assertRaises(ValidationError):
            wrong_spec.clean()


class UnifiedChemistReviewAndCoATests(TestCase):
    """Verify merged Chemist Review & CoA generation, cert-approver rules, and forward-only routing."""

    @staticmethod
    def _make_png(name="asset.png", color=(15, 118, 110, 255)):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        buf = BytesIO()
        Image.new("RGBA", (140, 48), color).save(buf, format="PNG")
        return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")

    def setUp(self):
        from viewflow.workflow.models import Task
        from ca.chemical_flow import ChemicalAnalysisFlow
        from ca.models import (
            BatchTestResult,
            ChemicalAnalysisProcess,
            ChemicalAnalysisRequest,
            ChemicalBatchInspection,
            ChemicalCertApprover,
        )

        self.plant = TreatmentPlant.objects.create(name="Plant Unified QA", code="PUQ")
        self.lab = Section.objects.create(code="PUQ-LAB", name="Laboratory", treatment_plant=self.plant, is_active=True)

        analyst_perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(*ANALYST_PERMISSION_CODENAMES, "view_chemicalbatch"),
            )
        )
        qa_perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(
                    "review_chemical_analysis",
                    "approve_chemical_batch",
                    "approve_chemical_coa",
                    "reject_chemical_batch",
                    "view_chemicalbatch",
                    "view_chemicalcoa",
                ),
            )
        )
        self.analyst = User.objects.create_user(
            "NCWSC96001",
            "analyst96@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Alice",
            last_name="Wambui",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.analyst.user_permissions.add(*analyst_perms, *qa_perms)

        self.superuser_no_profile = User.objects.create_user(
            "NCWSC96002",
            "super96@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Sammy",
            last_name="Wanjala",
            is_superuser=True,
            is_staff=True,
            is_active=True,
        )

        self.partial_chemist = User.objects.create_user(
            "NCWSC96003",
            "partial96@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Jane",
            last_name="Mwikali",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.partial_chemist.user_permissions.add(*qa_perms)
        ChemicalCertApprover.objects.create(
            user=self.partial_chemist,
            signature=self._make_png("partial-sig.png"),
        )

        self.cert_chemist = User.objects.create_user(
            "NCWSC96004",
            "chemist96@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Victor",
            last_name="Odoyo",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.cert_chemist.user_permissions.add(*qa_perms)
        self.cert_profile = ChemicalCertApprover.objects.create(
            user=self.cert_chemist,
            signature=self._make_png("victor-sig.png"),
            rubber_stamp=self._make_png("victor-stamp.png", (30, 64, 175, 255)),
        )
        _roster_test_analysts(
            plant=self.plant,
            lab=self.lab,
            analysts=(self.analyst,),
            shift_name="Unified Chemist Shift",
        )

        self.chemical = Chemical.objects.create(name="Unified PAC", code="UPAC")
        self.method = ChemicalAnalysisMethod.objects.create(
            method="Unified Assay",
            kebs_reference="KS-UNIF-01",
            unit="%",
            rounding_precision=2,
            rounding_mode="HALF_UP",
        )
        self.spec = ChemicalSpecification.objects.create(
            chemical=self.chemical,
            parameter_name="Al2O3 Content",
            unit="%",
            method=self.method,
            min_limit=Decimal("16.00"),
            max_limit=Decimal("19.00"),
            is_required=True,
        )
        self.supplier = Supplier.objects.create(name="Unified Supplier", contract_number="CNT-UNIF-001")
        self.location = ChemicalLocation.objects.create(name="Unified Store", treatment_plant=self.plant)
        self.batch = ChemicalBatch.objects.create(
            chemical=self.chemical,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-UNIF-001",
            sample_id="SMP-UNIF-001",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-UNIF-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.analyst,
            status=ChemicalBatch.Status.ANALYSED,
        )
        ChemicalBatchInspection.objects.create(
            batch=self.batch,
            attempt=1,
            package_count=10,
            sample_count=1,
            sampling_interval=Decimal("10"),
            random_start=1,
            declared_package_weight=Decimal("50.0"),
            weight_tolerance=Decimal("1.0"),
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
            completed_by=self.analyst,
            completed_at=timezone.now(),
        )
        self.analysis_request = ChemicalAnalysisRequest.objects.create(
            batch=self.batch,
            delivery_date=timezone.localdate(),
            requested_by=self.cert_chemist,
            status=ChemicalAnalysisRequest.Status.COMPLETED,
        )
        self.analysis_request.assigned_analysts.add(self.analyst)

        self.process = ChemicalAnalysisProcess.objects.create(
            flow_class=ChemicalAnalysisFlow,
            batch=self.batch,
            analysis_request=self.analysis_request,
            assigned_analyst=self.analyst,
            status=ChemicalAnalysisProcess.WorkflowStatus.QA,
            analysis_completed_at=timezone.now(),
        )
        BatchTestResult.objects.create(
            batch=self.batch,
            parameter=self.spec,
            analyst=self.analyst,
            value=Decimal("17.42"),
            status=BatchTestResult.Status.PASS,
        )
        self.process.task_set.filter(status__in=("NEW", "ASSIGNED", "STARTED")).update(
            status="DONE",
            finished=timezone.now(),
        )
        self.qa_task = Task.objects.create(
            process=self.process,
            flow_task=ChemicalAnalysisFlow.qa_review,
            owner_permission="ca.review_chemical_analysis",
            status="NEW",
        )

    def test_qa_form_has_no_capa_or_backward_options_and_enforces_cert_approver(self):
        from django.core.exceptions import PermissionDenied
        from ca.forms import QAReviewForm
        from ca.services.policies import validate_chemist_cert_approver

        form = QAReviewForm(user=self.cert_chemist, process=self.process, batch=self.batch)
        self.assertIn("confirm_inspection_report_read", form.fields)
        self.assertIn("confirm_analyst_checklist_read", form.fields)
        choice_keys = {key for key, _label in form.fields["decision"].choices}
        self.assertEqual(choice_keys, {"PASS", "REJECT"})
        self.assertNotIn("assignable_cause", form.fields)
        self.assertNotIn("corrective_action", form.fields)
        self.assertNotIn("replacement_analyst", form.fields)

        with self.assertRaises(PermissionDenied) as analyst_ctx:
            validate_chemist_cert_approver(self.analyst, self.process)
        self.assertIn("Segregation of duties", str(analyst_ctx.exception))
        self.assertIn("Victor Odoyo", str(analyst_ctx.exception))

        with self.assertRaises(PermissionDenied) as super_ctx:
            validate_chemist_cert_approver(self.superuser_no_profile, self.process)
        self.assertIn("Chemical Cert Approvers", str(super_ctx.exception))
        self.assertIn("Victor Odoyo", str(super_ctx.exception))

        with self.assertRaises(PermissionDenied) as partial_ctx:
            validate_chemist_cert_approver(self.partial_chemist, self.process)
        self.assertIn("rubber stamp", str(partial_ctx.exception))

    def test_chemist_pass_auto_generates_approves_signs_stamps_coa_and_advances_to_disposition(self):
        from ca.models import ChemicalCoA
        from django.urls import reverse

        claim_url = reverse(
            "ca:batch-task-claim",
            kwargs={"pk": self.batch.pk, "task_pk": self.qa_task.pk},
        )
        url = reverse(
            "ca:chemicalanalysis:qa_review:execute",
            args=[self.process.pk, self.qa_task.pk],
        )

        self.client.force_login(self.analyst)
        denied_resp = self.client.get(claim_url, HTTP_X_QAD_ACCESS_CHECK="1")
        self.assertEqual(denied_resp.status_code, 403)

        self.client.force_login(self.superuser_no_profile)
        super_denied = self.client.get(claim_url, HTTP_X_QAD_ACCESS_CHECK="1")
        self.assertEqual(super_denied.status_code, 403)

        self.client.force_login(self.cert_chemist)
        claim_resp = self.client.get(claim_url)
        self.assertEqual(claim_resp.status_code, 302)
        get_resp = self.client.get(url)
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode("utf-8")
        self.assertNotIn('class="ca-form-hero"', html)
        self.assertNotIn('class="ca-advanced-form-panel__header"', html)
        self.assertIn("Inspection Committee Report", html)
        self.assertIn("Analyst Checklist Report", html)
        self.assertIn('data-qa-tab="qao"', html)
        self.assertIn('id="qa-tab-qao" aria-controls="qa-panel-qao" aria-selected="false" tabindex="-1" data-qa-tab="qao" disabled', html)
        self.assertContains(get_resp, "Chemist Review")
        self.assertContains(get_resp, "Official Rubber Stamp")

        # Submitting QA review without confirming both read-only reports must be blocked.
        missing_confirm_resp = self.client.post(
            url,
            data={
                "decision": "PASS",
                "remarks": "All assays verified.",
                "confirm": "on",
            },
        )
        self.assertEqual(missing_confirm_resp.status_code, 200)
        self.assertIn("confirm_inspection_report_read", missing_confirm_resp.context["form"].errors)
        self.assertIn("confirm_analyst_checklist_read", missing_confirm_resp.context["form"].errors)

        post_resp = self.client.post(
            url,
            data={
                "confirm_inspection_report_read": "on",
                "confirm_analyst_checklist_read": "on",
                "decision": "PASS",
                "remarks": "All assays verified against specification; approved for release.",
                "confirm": "on",
            },
        )
        if post_resp.status_code != 302:
            ctx = post_resp.context or {}
            form_obj = ctx.get("form")
            msgs = [str(m) for m in (ctx.get("messages") or [])]
            self.fail(f"Expected 302, got {post_resp.status_code}. form_errors={getattr(form_obj, 'errors', None)} msgs={msgs}")
        self.assertEqual(post_resp.status_code, 302)

        self.process.refresh_from_db()
        self.batch.refresh_from_db()
        self.qa_task.refresh_from_db()
        self.assertEqual(self.qa_task.status, "DONE")
        self.assertEqual(self.process.status, self.process.WorkflowStatus.APPROVED)
        self.assertEqual(self.batch.status, self.batch.Status.APPROVED)
        self.assertTrue(self.batch.coa_generated)

        coa = ChemicalCoA.objects.get(batch=self.batch)
        self.assertTrue(coa.is_approved)
        self.assertEqual(coa.approved_by_id, self.cert_chemist.pk)
        self.assertTrue(bool(coa.pdf_file))
        self.assertTrue(bool(coa.qr_code))
        self.assertTrue(bool(coa.verified_hash))

        active_names = [
            getattr(t.flow_task, "name", "")
            for t in self.process.task_set.filter(status__in=("NEW", "ASSIGNED", "STARTED"))
        ]
        self.assertIn("batch_disposition", active_names)
        self.assertFalse(any(name in {"generate_coa", "approve_coa", "capa", "retest"} for name in active_names))

    def test_chemist_reject_routes_forward_to_supplier_return(self):
        from django.urls import reverse

        claim_url = reverse(
            "ca:batch-task-claim",
            kwargs={"pk": self.batch.pk, "task_pk": self.qa_task.pk},
        )
        url = reverse(
            "ca:chemicalanalysis:qa_review:execute",
            args=[self.process.pk, self.qa_task.pk],
        )
        self.client.force_login(self.cert_chemist)
        self.assertEqual(self.client.get(claim_url).status_code, 302)
        resp = self.client.post(
            url,
            data={
                "confirm_inspection_report_read": "on",
                "confirm_analyst_checklist_read": "on",
                "decision": "REJECT",
                "remarks": "Trace turbidity noted in retain sample; batch rejected for supplier return.",
                "confirm": "on",
            },
        )
        self.assertEqual(resp.status_code, 302)

        self.process.refresh_from_db()
        self.batch.refresh_from_db()
        self.assertEqual(self.process.status, self.process.WorkflowStatus.REJECTED)
        self.assertEqual(self.batch.status, self.batch.Status.REJECTED)

        active_names = [
            getattr(t.flow_task, "name", "")
            for t in self.process.task_set.filter(status__in=("NEW", "ASSIGNED", "STARTED"))
        ]
        self.assertIn("return_rejected", active_names)

    def test_qa_review_handles_cross_midnight_coa_dates_and_missing_decision_cleanly(self):
        from datetime import timedelta
        from django.urls import reverse
        from ca.forms import QAReviewForm
        from ca.models import ChemicalAnalysisRequest, ChemicalCoA, ChecklistForWaterTreatmentChemicalAnalysis

        claim_url = reverse(
            "ca:batch-task-claim",
            kwargs={"pk": self.batch.pk, "task_pk": self.qa_task.pk},
        )
        url = reverse(
            "ca:chemicalanalysis:qa_review:execute",
            args=[self.process.pk, self.qa_task.pk],
        )

        # Missing decision adds a clear field error without spurious non-field CAPA error;
        # invalid decision triggers the non-forward guard.
        missing_form = QAReviewForm(
            data={
                "confirm_inspection_report_read": "on",
                "confirm_analyst_checklist_read": "on",
                "confirm": "on",
            },
            user=self.cert_chemist,
            process=self.process,
            batch=self.batch,
        )
        self.assertFalse(missing_form.is_valid())
        self.assertIn("decision", missing_form.errors)
        self.assertNotIn("Only forward Chemist Review actions", " ".join(missing_form.non_field_errors()))

        bad_choice_form = QAReviewForm(
            data={
                "confirm_inspection_report_read": "on",
                "confirm_analyst_checklist_read": "on",
                "decision": "CAPA",
                "confirm": "on",
            },
            user=self.cert_chemist,
            process=self.process,
            batch=self.batch,
        )
        self.assertFalse(bad_choice_form.is_valid())
        self.assertIn("Only forward Chemist Review actions", " ".join(bad_choice_form.non_field_errors()))

        # Simulate checklist logged yesterday and analysis started/completed today across midnight
        yesterday = timezone.now() - timedelta(days=1)
        ChecklistForWaterTreatmentChemicalAnalysis.objects.filter(
            chemical_analysis_request=self.request
        ).update(created_at=yesterday, completed_at=yesterday)
        ChemicalAnalysisRequest.objects.filter(pk=self.request.pk).update(
            analysis_started_at=timezone.now(),
            completed_at=timezone.now(),
        )
        self.process.batch.received_date = yesterday.date()
        self.process.batch.save(update_fields=["received_date", "updated_at"])

        self.client.force_login(self.cert_chemist)
        self.assertEqual(self.client.get(claim_url).status_code, 302)
        get_html = self.client.get(url).content.decode("utf-8")
        self.assertIn("data-qa-submit data-qad-managed", get_html)
        self.assertIn("hasTopError", get_html)
        self.assertTrue(bool(self.spec.specification_summary))
        self.assertIn(self.spec.specification_summary, get_html)

        resp = self.client.post(
            url,
            data={
                "confirm_inspection_report_read": "on",
                "confirm_analyst_checklist_read": "on",
                "decision": "PASS",
                "remarks": "Cross-midnight analysis verified.",
                "confirm": "on",
            },
        )
        self.assertEqual(resp.status_code, 302)
        coa = ChemicalCoA.objects.get(batch=self.batch)
        self.assertTrue(coa.is_approved)
        self.assertGreaterEqual(coa.analysis_date, coa.sampling_date)
        self.assertGreaterEqual(coa.sampling_date, coa.delivery_date)

    def test_coa_detail_exposes_csrf_token_and_regenerate_succeeds_with_csrf_checks(self):
        import re
        from django.test import Client
        from django.urls import reverse
        from ca.models import ChemicalCoA

        self.process.qa_officer = self.cert_chemist
        self.process.qa_reviewed_at = timezone.now()
        self.process.save(update_fields=["qa_officer", "qa_reviewed_at", "updated_at"])
        self.process.mark_approved(approved_by=self.cert_chemist)
        self.batch.refresh_from_db()
        coa = ChemicalCoA.objects.create(batch=self.batch)
        coa.prepare_for_generation()
        coa.save(generate_assets=True, regenerate_watermark=True)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.cert_chemist)
        detail_resp = csrf_client.get(reverse("ca:coa-detail", args=[coa.pk]))
        self.assertEqual(detail_resp.status_code, 200)
        html = detail_resp.content.decode("utf-8", "ignore")
        match = re.search(r'data-csrf-token="([^"]+)"', html)
        self.assertIsNotNone(match, "data-csrf-token missing from CoA detail template")

        regen_resp = csrf_client.post(
            reverse("ca:coa-regenerate", args=[coa.pk]),
            HTTP_X_CSRFTOKEN=match.group(1),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(regen_resp.status_code, 200)
        self.assertTrue(regen_resp.json().get("success"))

    def test_coa_pdf_renders_company_logo_motto_chemical_metadata_and_approver_lab(self):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from CompanyInfo.models import CompanyInfo
        from laboratory.models import Laboratory
        from ca.models import ChemicalCoA
        from ca.utils.coa_pdf import (
            _get_approver_laboratory_name,
            _get_chemical_metadata,
            _get_company_profile,
            generate_coa_pdf,
        )

        if not CompanyInfo.objects.exists():
            ico_buf = BytesIO()
            Image.new("RGBA", (64, 64), (14, 116, 144, 255)).save(ico_buf, format="ICO")
            CompanyInfo.objects.create(
                name="Nairobi City Water & Sewerage Company",
                slug="nairobi-city-water-sewerage-company-test",
                address="P.O BOX 30656 00100 NAIROBI",
                location="Kampala Road",
                phone_number="0703080 000",
                motto="Enabling Quality Living",
                logo=SimpleUploadedFile("logo.ico", ico_buf.getvalue(), content_type="image/x-icon"),
            )
        lab, _ = Laboratory.objects.update_or_create(
            treatment_plant=self.plant,
            defaults={"name": "Ngethu Central Control Lab"},
        )
        self.cert_chemist.assigned_lab = lab
        self.cert_chemist.save(update_fields=["assigned_lab"])

        self.chemical.grade = "Technical Grade A"
        self.chemical.description = "Flocculant Coagulant"
        self.chemical.hydrometer_formula = "(reading + 0.48) / 0.764"
        self.chemical.save()

        self.process.qa_officer = self.cert_chemist
        self.process.qa_reviewed_at = timezone.now()
        self.process.save(update_fields=["qa_officer", "qa_reviewed_at", "updated_at"])
        self.process.mark_approved(approved_by=self.cert_chemist)
        self.batch.refresh_from_db()

        coa = ChemicalCoA.objects.create(batch=self.batch)
        coa.prepare_for_generation()
        coa.save(generate_assets=False, regenerate_watermark=True)
        coa.approve(approved_by=self.cert_chemist)
        coa.refresh_from_db()

        profile = _get_company_profile()
        self.assertEqual(profile["motto"], "Enabling Quality Living")
        self.assertIsNotNone(profile["logo_reader"])
        self.assertEqual(_get_approver_laboratory_name(coa), "Ngethu Central Control Lab")
        meta = _get_chemical_metadata(coa)
        self.assertEqual(meta["grade"], "Technical Grade A")
        self.assertEqual(meta["classification"], "Flocculant Coagulant")

        pdf_buf = generate_coa_pdf(coa)
        pdf_bytes = pdf_buf.getvalue()
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        self.assertGreater(len(pdf_bytes), 4000)


class CommitteeInspectionReviewUITests(TestCase):
    def setUp(self):
        self.plant = TreatmentPlant.objects.create(name="Review Plant", code="RVP")
        self.lab = Section.objects.create(
            code="REV-LAB",
            name="Laboratory",
            treatment_plant=self.plant,
            is_active=True,
        )
        self.member = User.objects.create_user(
            "NCWSC96011",
            "member96@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Harrison",
            last_name="Kangethe",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.chemical = Chemical.objects.create(name="Review Alum", code="RV-ALU")
        self.supplier = Supplier.objects.create(name="Review Supplier", contract_number="CNT-RV-001")
        self.location = ChemicalLocation.objects.create(name="Review Store", treatment_plant=self.plant)
        self.batch = ChemicalBatch.objects.create(
            chemical=self.chemical,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-RV-001",
            sample_id="SMP-RV-001",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-RV-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.member,
            status=ChemicalBatch.Status.RECEIVED,
        )
        self.inspection = ChemicalBatchInspection.objects.create(
            batch=self.batch,
            attempt=1,
            package_count=10,
            sample_count=1,
            sampling_interval=Decimal("10"),
            random_start=1,
            declared_package_weight=Decimal("50.0"),
            weight_tolerance=Decimal("1.0"),
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.PENDING,
            completed_by=self.member,
            completed_at=timezone.now(),
        )
        self.inspection.committee_members.add(self.member)

    def test_committee_inspection_review_disables_approve_when_typing_reason(self):
        self.client.force_login(self.member)
        url = reverse(
            "ca:inspection-report-review",
            kwargs={"pk": self.batch.pk, "inspection_pk": self.inspection.pk},
        )
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("data-report-approve", html)
        self.assertIn("const hasReasonText = () => reason.value.trim().length > 0;", html)
        self.assertIn("const disableApprove = hasReasonText() || hasEvidenceFile();", html)
        self.assertIn("approve.disabled = disableApprove;", html)
        self.assertIn('event.submitter?.value === "APPROVE" && rejectStarted', html)

    def test_dark_theme_contrast_and_cross_app_form_completeness_assets(self):
        from pathlib import Path
        from django.conf import settings
        from django.template.loader import render_to_string
        from ca.forms import ChecklistForm
        from ca.models import CHEMICAL_RECEIVING_CHECKLIST

        base_dir = Path(settings.BASE_DIR)
        theme_css = (base_dir / "core/static/core/css/theme.css").read_text(encoding="utf-8")
        bridge_css = (base_dir / "core/static/core/css/ca-theme-bridge.css").read_text(encoding="utf-8")
        completeness_js = (base_dir / "core/static/core/js/form_completeness.js").read_text(encoding="utf-8")

        self.assertIn("--theme-surface-alt: var(--theme-surface-muted);", theme_css)
        self.assertIn("form .qad-field-missing", theme_css)
        self.assertIn('html[data-theme="cyber"] :is(option, optgroup)', theme_css)
        self.assertIn("--theme-surface-alt: var(--theme-surface-muted, #f2f4f7);", bridge_css)
        self.assertIn("body form .qad-field-missing", bridge_css)
        self.assertIn("window.QADFormCompleteness", completeness_js)
        self.assertIn("qad-field-missing", completeness_js)
        self.assertIn('role="radiogroup"', completeness_js)

        for rel in (
            "core/templates/core/base/base.html",
            "ca/templates/ca/dashboard/base.html",
            "templates/base.html",
            "qc/templates/qc/results/base.html",
        ):
            tpl = (base_dir / rel).read_text(encoding="utf-8")
            self.assertIn("core/js/form_completeness.js", tpl, rel)

        form = ChecklistForm(user=self.member, batch=self.batch)
        checklist_rows = [
            {"number": idx, "key": key, "label": label, "field": form[key]}
            for idx, (key, label) in enumerate(CHEMICAL_RECEIVING_CHECKLIST, start=1)
        ]
        req = RequestFactory().get("/")
        req.user = self.member
        rendered = render_to_string(
            "ca/workflow/task.html",
            {
                "task_title": "Checklist",
                "task_prompt": "Verify factors.",
                "workflow_status": "CHECKLIST",
                "flow_task": {"name": "checklist"},
                "process": {"pk": 1, "get_status_display": "CHECKLIST"},
                "batch": self.batch,
                "form": form,
                "checklist_rows": checklist_rows,
                "active_result_tab": "",
                "formula_result": None,
                "committee_attendance": None,
                "result_tabs": None,
                "analysis_request": None,
                "ph_procedure": None,
                "form_tabs": None,
                "form_groups": None,
                "basicity_procedure": None,
                "analysis_titre_average_fields": None,
                "messages": None,
            },
            request=req,
        )
        self.assertIn("core/js/form_completeness.js", rendered)
        self.assertIn('data-checklist-submit', rendered)
        self.assertIn('value="save_close" class="ca-form-button ca-form-button--secondary" disabled aria-disabled="true"', rendered)
        self.assertIn('value="start_analysis" class="ca-form-button ca-form-button--primary" disabled aria-disabled="true"', rendered)
        self.assertIn("data-qad-cancel>Cancel</a>", rendered)
        self.assertIn('data-required="true"', rendered)
        self.assertNotIn("--theme-surface-alt", rendered)
        self.assertIn('html[data-theme="cyber"]', rendered)

    def test_ph_reading_dialog_renders_compact_meter_capsule_and_spectrum_scale(self):
        from django.template.loader import render_to_string
        from analysis_methods.models import ChemicalAnalysisMethod
        from ca.assay_procedures import ALUMINIUM_SULPHATE_PH_METHOD_NAME
        from ca.forms import FormulaDrivenChemicalAnalysisForm
        from ca.models import Chemical, ChemicalBatch, ChemicalSpecification

        alum = Chemical.objects.create(name="Aluminium Sulphate PH UI", code="AL-PH-UI")
        alum_batch = ChemicalBatch.objects.create(
            chemical=alum,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-PH-UI-001",
            sample_id="SMP-PH-UI-001",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-PH-UI-001",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.member,
            status=ChemicalBatch.Status.RECEIVED,
        )
        ph_method = ChemicalAnalysisMethod.objects.filter(method=ALUMINIUM_SULPHATE_PH_METHOD_NAME).first()
        if ph_method is None:
            ph_method = ChemicalAnalysisMethod.objects.create(
                method=ALUMINIUM_SULPHATE_PH_METHOD_NAME,
                kebs_reference="KS-PH-01",
                unit="pH",
                formula="pH",
                input_variables=["pH"],
                input_schema=[{"name": "pH", "label": "pH", "unit": "pH", "required": True}],
                rounding_precision=2,
                rounding_mode="HALF_UP",
            )
        ph_spec = ChemicalSpecification.objects.create(
            chemical=alum,
            parameter_name="pH",
            unit="pH",
            method=ph_method,
            min_limit=Decimal("2.50"),
            max_limit=Decimal("4.20"),
            is_required=True,
        )
        form = FormulaDrivenChemicalAnalysisForm(
            parameter=ph_spec,
            batch=alum_batch,
            analyst=self.member,
        )
        self.assertIsNotNone(form.ph_reading_field)
        self.assertIn("ca-ph-compact-input", form.ph_reading_field.field.widget.attrs.get("class", ""))

        req = RequestFactory().get("/")
        req.user = self.member
        rendered = render_to_string(
            "ca/workflow/task.html",
            {
                "task_title": ALUMINIUM_SULPHATE_PH_METHOD_NAME,
                "task_prompt": "Record stabilized pH.",
                "workflow_status": "ANALYSIS",
                "flow_task": {"name": "analysis"},
                "process": {"pk": 1, "get_status_display": "ANALYSIS"},
                "batch": alum_batch,
                "form": form,
                "ph_procedure": True,
                "ph_procedure_meta": {
                    "eyebrow": "Controlled pH assay",
                    "title": "Sample preparation",
                    "description": "Follow steps 1-11.",
                    "step_count": 11,
                    "reading_step": 10,
                    "final_step": 11,
                },
                "ph_procedure_steps": [],
                "ph_procedure_state": {
                    "checked_steps": list(range(1, 11)),
                    "next_step": 11,
                    "can_check": False,
                    "can_edit_reading": True,
                    "reading_prompt_due": True,
                    "reading_recorded": False,
                    "remaining_seconds": 0,
                    "reading": "",
                    "complete": False,
                },
                "formula_result": True,
                "result_parameter": ph_spec,
                "result_method": ph_method,
                "result_unit": "pH",
                "result_has_minimum": True,
                "result_has_maximum": True,
                "result_minimum": Decimal("2.50"),
                "result_maximum": Decimal("4.20"),
                "active_result_tab": "",
                "committee_attendance": None,
                "result_tabs": None,
                "analysis_request": None,
                "form_tabs": None,
                "form_groups": None,
                "checklist_rows": None,
                "basicity_procedure": None,
                "analysis_titre_average_fields": None,
                "messages": None,
            },
            request=req,
        )
        self.assertIn("ca-ph-meter-capsule", rendered)
        self.assertIn("ca-ph-compact-input", rendered)
        self.assertIn("data-ph-spectrum-pin", rendered)
        self.assertIn("data-ph-live-status", rendered)
        self.assertIn('data-ph-save-reading disabled aria-disabled="true"', rendered)
        self.assertIn('data-ph-close-reading data-qad-cancel>Close</button>', rendered)


class AluminaTimedChronologicalProcedureTests(TestCase):
    """Verify Aluminium Oxide timed step-wise procedure and V=(V1+V2+V3)/3 auto-population."""

    def setUp(self):
        from datetime import time
        from inventory.models import Category, LaboratoryReagent
        from standardization.models import Standardization

        self.plant = TreatmentPlant.objects.create(name="Alumina Plant", code="ALP")
        self.lab = Section.objects.create(code="ALP-LAB", name="Laboratory", treatment_plant=self.plant, is_active=True)
        perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(*ANALYST_PERMISSION_CODENAMES, "view_chemicalbatch", "view_chemicalanalysisrequest"),
            )
        )
        self.analyst = User.objects.create_user(
            "NCWSC94001",
            "alum_analyst@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Abigail",
            last_name="Kanini",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
        )
        self.analyst.user_permissions.add(*perms)
        now_local = timezone.localtime()
        start_hour = (now_local.hour // 8) * 8
        end_hour = (start_hour + 8) % 24
        shift = Shift.objects.create(
            name="Active 8h Alumina Test Shift",
            treatment_plant=self.plant,
            start_time=time(start_hour, 0),
            end_time=time(end_hour, 0),
        )
        ShiftSectionRequirement.objects.create(
            shift=shift,
            section=self.lab,
            weekday_required=1,
            weekend_required=1,
            holiday_required=1,
            minimum_required=1,
            maximum_allowed=5,
        )
        today = timezone.localdate()
        roster, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=self.plant,
            month=today.month,
            year=today.year,
        )
        _create_shift_assignment(
            staff=self.analyst,
            shift=shift,
            target_date=today,
            roster=roster,
            supervisor=self.analyst,
        )

        self.chemical = Chemical.objects.create(name="Aluminium Sulphate Timed Test", code="ALUM-TIMED")
        self.supplier = Supplier.objects.create(name="Alumina Supplier Ltd", contract_number="CNT-ALUM-01")
        self.location = ChemicalLocation.objects.create(name="Alum Store", treatment_plant=self.plant)
        self.batch = ChemicalBatch.objects.create(
            chemical=self.chemical,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-ALUM-01",
            sample_id="SMP-ALUM-01",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-ALUM-01",
            received_date=timezone.localdate(),
            treatment_plant=self.plant,
            received_by=self.analyst,
        )
        ChemicalBatchInspection.objects.create(
            batch=self.batch,
            attempt=1,
            package_count=10,
            sample_count=1,
            sampling_interval=Decimal("10"),
            random_start=1,
            declared_package_weight=Decimal("50.0"),
            weight_tolerance=Decimal("1.0"),
            accepted_package_count=10,
            rejected_package_count=0,
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
            completed_by=self.analyst,
            completed_at=timezone.now(),
        )
        cat, _ = Category.objects.get_or_create(name="Alumina Timed Reagents")
        self.edta = LaboratoryReagent.objects.create(
            rname="EDTA Standard Timed Test",
            quantity=Decimal("100.00"),
            category=cat,
            normality=Decimal("0.1000"),
        )
        self.zncl2 = LaboratoryReagent.objects.create(
            rname="Zinc Chloride Timed Test",
            quantity=Decimal("500.00"),
            category=cat,
            normality=Decimal("0.1000"),
        )
        self.standardization = Standardization.objects.create(
            titrant=self.zncl2,
            standard=self.edta,
            standard_normality=Decimal("0.1000"),
            aliquot_volume_ml=Decimal("25.00"),
            titre1=Decimal("25.00"),
            titre2=Decimal("25.00"),
            titre3=Decimal("25.00"),
            prepared_by=self.analyst,
            preparation_date=timezone.localdate(),
        )

    def test_formula_form_injects_triplicate_titres_and_derives_v_on_legacy_edta_schema(self):
        from analysis_methods.models import ChemicalAnalysisMethod
        from ca.forms import FormulaDrivenChemicalAnalysisForm

        legacy_method = ChemicalAnalysisMethod.objects.create(
            method="Complexometric Titration (EDTA Method)",
            version=99,
            is_active=True,
            kebs_reference="KS 85:2007",
            formula="((10.2 * (20 - V)) / E) * (N1 / 0.1)",
            unit="% m/m",
            rounding_precision=2,
            rounding_mode="HALF_UP",
            inputs_structure=[
                {"name": "V", "label": "Volume of Zinc Chloride Solution (V)", "type": "decimal", "unit": "mL", "required": True, "min_value": "0", "max_value": "20"},
                {"name": "E", "label": "Mass of Sample Used (E)", "type": "decimal", "unit": "g", "required": True, "min_value": "0.0001", "max_value": "100"},
                {"name": "N1", "label": "Known normality of EDTA reference standard (N1)", "type": "decimal", "unit": "N", "required": True, "uses_standardization": True, "standardization_value": "standard_normality"},
            ],
        )
        spec = ChemicalSpecification.objects.create(
            chemical=self.chemical,
            parameter_name="Aluminium Oxide (Al₂O₃) Concentration",
            unit="% m/m",
            method=legacy_method,
            min_limit=Decimal("16.00"),
            max_limit=Decimal("24.00"),
            is_required=True,
            is_active=True,
        )

        unbound = FormulaDrivenChemicalAnalysisForm(batch=self.batch, parameter=spec)
        self.assertTrue(unbound.uses_chronological_alumina_procedure)
        self.assertTrue(unbound.uses_derived_zinc_chloride_average)
        self.assertEqual(unbound.input_names, ["V1", "V2", "V3", "V", "E", "N1"])
        self.assertFalse(unbound.fields["V"].required)
        self.assertEqual(unbound.fields["V"].widget.attrs.get("readonly"), "readonly")
        self.assertEqual(unbound.fields["V"].widget.attrs.get("data-alumina-auto-v"), "true")

        bound = FormulaDrivenChemicalAnalysisForm(
            batch=self.batch,
            parameter=spec,
            data={
                "standardization": str(self.standardization.pk),
                "V1": "3.20",
                "V2": "3.60",
                "V3": "4.00",
                "V": "999",
                "E": "10",
                "N1": "0.1000",
            },
        )
        self.assertTrue(bound.is_valid(), bound.errors)
        self.assertEqual(bound.cleaned_data["V"], Decimal("3.60000000"))
        evaluated = legacy_method.evaluate(bound.as_input_dictionary())
        self.assertEqual(evaluated.quantize(Decimal("0.01")), Decimal("16.73"))

    def test_alumina_procedure_timed_chronological_workflow_and_submission(self):
        import json
        from datetime import timedelta
        from viewflow.workflow.models import Task
        from analysis_methods.models import ChemicalAnalysisMethod
        from ca.chemical_flow import ChemicalAnalysisFlow
        from ca.models import BatchTestResult, ChemicalWorkflowEvent

        method = ChemicalAnalysisMethod.objects.create(
            method="Complexometric Titration (EDTA Method)",
            version=100,
            is_active=True,
            kebs_reference="KS 85:2007",
            formula="((10.2 * (20 - V)) / E) * (N1 / 0.1)",
            unit="% m/m",
            rounding_precision=2,
            rounding_mode="HALF_UP",
            inputs_structure=[
                {"name": "V", "label": "Volume of Zinc Chloride Solution (V)", "type": "decimal", "unit": "mL", "required": True, "min_value": "0", "max_value": "20"},
                {"name": "E", "label": "Mass of Sample Used (E)", "type": "decimal", "unit": "g", "required": True, "min_value": "0.0001", "max_value": "100"},
                {"name": "N1", "label": "Known normality of EDTA reference standard (N1)", "type": "decimal", "unit": "N", "required": True, "uses_standardization": True, "standardization_value": "standard_normality"},
            ],
        )
        spec = ChemicalSpecification.objects.create(
            chemical=self.chemical,
            parameter_name="Aluminium Oxide (Al₂O₃) Concentration",
            unit="% m/m",
            method=method,
            min_limit=Decimal("16.00"),
            max_limit=Decimal("24.00"),
            is_required=True,
            is_active=True,
        )
        analysis_request = ChemicalAnalysisRequest.objects.create(
            batch=self.batch,
            delivery_date=timezone.localdate(),
            requested_by=self.analyst,
        )
        analysis_request.assigned_analysts.set([self.analyst.pk])
        process = ChemicalAnalysisProcess.objects.create(
            flow_class=ChemicalAnalysisFlow,
            batch=self.batch,
            analysis_request=analysis_request,
            status=ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
        )
        task = Task.objects.create(
            process=process,
            flow_task=ChemicalAnalysisFlow.record_result,
            status="ASSIGNED",
            owner=self.analyst,
            owner_permission="ca.record_chemical_result",
        )
        url = f"/ca/workflow/{process.pk}/record_result/{task.pk}/execute/?tab=parameter&parameter_id={spec.pk}"
        self.client.force_login(self.analyst)

        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode("utf-8")
        self.assertIn("data-alumina-procedure", html)
        self.assertIn("Auto (v₁+v₂+v₃)/3", html)
        self.assertIn("data-alumina-final-submit", html)

        # Out-of-order check is rejected
        bad_step = self.client.post(url, {"alumina_procedure_action": "check_step", "step_number": "2"})
        self.assertEqual(bad_step.status_code, 409)

        def backdate_last_check():
            last = ChemicalWorkflowEvent.objects.filter(
                process=process, event_type="alumina_procedure_step_checked"
            ).order_by("-occurred_at", "-pk").first()
            if last:
                ChemicalWorkflowEvent.objects.filter(pk=last.pk).update(
                    occurred_at=timezone.now() - timedelta(seconds=6)
                )

        # Step 1: check + record standardization
        r1 = self.client.post(url, {"alumina_procedure_action": "check_step", "step_number": "1"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["state"]["pending_field"], "standardization")
        # Step 2 blocked before recording standardization & 5s wait
        blocked = self.client.post(url, {"alumina_procedure_action": "check_step", "step_number": "2"})
        self.assertEqual(blocked.status_code, 409)

        s1 = self.client.post(url, {
            "alumina_procedure_action": "record_input",
            "field_name": "standardization",
            "value": str(self.standardization.pk),
        })
        self.assertEqual(s1.status_code, 200)
        # Immediate step 2 blocked by 5-second cooldown
        too_soon = self.client.post(url, {"alumina_procedure_action": "check_step", "step_number": "2"})
        self.assertEqual(too_soon.status_code, 429)

        backdate_last_check()
        # Step 2: weigh sample E
        self.assertEqual(self.client.post(url, {"alumina_procedure_action": "check_step", "step_number": "2"}).status_code, 200)
        self.assertEqual(self.client.post(url, {"alumina_procedure_action": "record_input", "field_name": "E", "value": "10"}).status_code, 200)

        for step_num, field_info in [(3, None), (4, None), (5, ("V1", "3.20")), (6, ("V2", "3.60")), (7, ("V3", "4.00"))]:
            backdate_last_check()
            res = self.client.post(url, {"alumina_procedure_action": "check_step", "step_number": str(step_num)})
            self.assertEqual(res.status_code, 200)
            if field_info:
                fname, fval = field_info
                rec = self.client.post(url, {"alumina_procedure_action": "record_input", "field_name": fname, "value": fval})
                self.assertEqual(rec.status_code, 200)
                if fname == "V3":
                    state = rec.json()["state"]
                    self.assertEqual(state["inputs"]["V"], "3.6")
                    self.assertEqual(state["inputs"]["V_display"], "3.6000")

        # Step 8 final confirmation
        backdate_last_check()
        final_check = self.client.post(url, {"alumina_procedure_action": "check_step", "step_number": "8"})
        self.assertEqual(final_check.status_code, 200)
        self.assertTrue(final_check.json()["state"]["complete"])

        submit = self.client.post(url, {
            "standardization": str(self.standardization.pk),
            "N1": "0.1000",
            "E": "10",
            "V1": "3.20",
            "V2": "3.60",
            "V3": "4.00",
            "V": "3.6",
        })
        self.assertIn(submit.status_code, (200, 302), submit.context["form"].errors if submit.context and "form" in submit.context else submit.status_code)
        recorded = BatchTestResult.objects.filter(batch=self.batch, parameter=spec).first()
        self.assertIsNotNone(recorded)
        self.assertEqual(recorded.value, Decimal("16.73"))
        self.assertEqual(recorded.status, BatchTestResult.Status.PASS)
        self.assertEqual(Decimal(str(recorded.method_inputs.get("V"))), Decimal("3.6"))
        self.assertEqual(Decimal(str(recorded.method_inputs.get("V1"))), Decimal("3.2"))
        self.assertEqual(Decimal(str(recorded.method_inputs.get("V2"))), Decimal("3.6"))
        self.assertEqual(Decimal(str(recorded.method_inputs.get("V3"))), Decimal("4.0"))


class DynamicWorkflowActionButtonAndChromeTests(TestCase):
    """Verify dynamic step/parameter action labels and cross-theme header/sidebar chrome tokens."""

    def setUp(self):
        from datetime import time
        from viewflow.workflow.models import Task
        from analysis_methods.models import ChemicalAnalysisMethod
        from ca.chemical_flow import ChemicalAnalysisFlow

        self.plant = TreatmentPlant.objects.create(name="Dynamic Label Plant", code="DLP")
        self.lab = Section.objects.create(code="DLP-LAB", name="Laboratory", treatment_plant=self.plant, is_active=True)
        perms = list(
            Permission.objects.filter(
                content_type__app_label="ca",
                codename__in=(*ANALYST_PERMISSION_CODENAMES, "view_chemicalbatch", "view_chemicalanalysisrequest"),
            )
        )
        self.analyst = User.objects.create_user(
            "NCWSC94111",
            "dyn_analyst@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Mercy",
            last_name="Wanjiku",
            assigned_treatment_plant=self.plant,
            section=self.lab,
            is_active=True,
            must_change_password=False,
        )
        self.analyst.user_permissions.add(*perms)
        now_local = timezone.localtime()
        start_hour = (now_local.hour // 8) * 8
        end_hour = (start_hour + 8) % 24
        shift = Shift.objects.create(
            name="Dynamic Label Shift",
            treatment_plant=self.plant,
            start_time=time(start_hour, 0),
            end_time=time(end_hour, 0),
        )
        ShiftSectionRequirement.objects.create(
            shift=shift,
            section=self.lab,
            weekday_required=1,
            weekend_required=1,
            holiday_required=1,
            minimum_required=1,
            maximum_allowed=5,
        )
        today = timezone.localdate()
        roster, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=self.plant,
            month=today.month,
            year=today.year,
        )
        _create_shift_assignment(
            staff=self.analyst,
            shift=shift,
            target_date=today,
            roster=roster,
            supervisor=self.analyst,
        )
        self.chemical = Chemical.objects.create(name="Aluminium Sulphate Dyn", code="ALUM-DYN")
        self.supplier = Supplier.objects.create(name="Dyn Supplier", contract_number="CNT-DYN-01")
        self.location = ChemicalLocation.objects.create(name="Dyn Store", treatment_plant=self.plant)
        self.batch = ChemicalBatch.objects.create(
            chemical=self.chemical,
            supplier=self.supplier,
            location=self.location,
            batch_number="BATCH-DYN-01",
            sample_id="SMP-DYN-01",
            package_count=10,
            package_weight=Decimal("50.0"),
            quantity_received=Decimal("500.0"),
            delivery_note_number="DN-DYN-01",
            received_date=today,
            treatment_plant=self.plant,
            received_by=self.analyst,
        )
        ChemicalBatchInspection.objects.create(
            batch=self.batch,
            attempt=1,
            package_count=10,
            sample_count=1,
            sampling_interval=Decimal("10"),
            random_start=1,
            declared_package_weight=Decimal("50.0"),
            weight_tolerance=Decimal("1.0"),
            accepted_package_count=10,
            rejected_package_count=0,
            status=ChemicalBatchInspection.Status.PASS,
            report_approval_status=ChemicalBatchInspection.ReportApprovalStatus.APPROVED,
            completed_by=self.analyst,
            completed_at=timezone.now(),
        )
        method_al = ChemicalAnalysisMethod.objects.create(
            method="Complexometric Titration (EDTA Method) Dyn",
            version=1,
            is_active=True,
            kebs_reference="KS 85:2007",
            formula="((10.2 * (20 - V)) / E) * (N1 / 0.1)",
            unit="% m/m",
            rounding_precision=2,
            rounding_mode="HALF_UP",
            inputs_structure=[
                {"name": "V", "label": "Volume", "type": "decimal", "unit": "mL", "required": True},
                {"name": "E", "label": "Sample Mass", "type": "decimal", "unit": "g", "required": True},
                {"name": "N1", "label": "EDTA Normality", "type": "decimal", "unit": "N", "required": True},
            ],
        )
        method_ph = ChemicalAnalysisMethod.objects.create(
            method="Potentiometric Determination of pH - Aluminium Sulphate (1% w/v)",
            version=99,
            is_active=True,
            kebs_reference="KS 85:2007",
            formula="pH",
            unit="pH",
            rounding_precision=2,
            rounding_mode="HALF_UP",
            inputs_structure=[
                {"name": "pH", "label": "Stabilized pH meter reading", "type": "decimal", "unit": "pH", "required": True},
            ],
        )
        self.spec_al = ChemicalSpecification.objects.create(
            chemical=self.chemical,
            parameter_name="Aluminium Oxide (Al₂O₃) Concentration",
            unit="% m/m",
            method=method_al,
            min_limit=Decimal("16.00"),
            max_limit=Decimal("24.00"),
            is_required=True,
            is_active=True,
        )
        self.spec_ph = ChemicalSpecification.objects.create(
            chemical=self.chemical,
            parameter_name="pH",
            unit="pH",
            method=method_ph,
            min_limit=Decimal("3.0"),
            max_limit=Decimal("5.0"),
            is_required=True,
            is_active=True,
        )
        self.analysis_request = ChemicalAnalysisRequest.objects.create(
            batch=self.batch,
            delivery_date=today,
            requested_by=self.analyst,
        )
        self.analysis_request.assigned_analysts.set([self.analyst.pk])
        self.process = ChemicalAnalysisProcess.objects.create(
            flow_class=ChemicalAnalysisFlow,
            batch=self.batch,
            analysis_request=self.analysis_request,
            status=ChemicalAnalysisProcess.WorkflowStatus.ANALYSIS,
        )
        self.task = Task.objects.create(
            process=self.process,
            flow_task=ChemicalAnalysisFlow.record_result,
            status="ASSIGNED",
            owner=self.analyst,
            owner_permission="ca.record_chemical_result",
        )

    def test_proceed_button_transforms_from_chemical_analysis_to_next_parameter_analysis(self):
        from ca.models import BatchTestResult
        from ca.workflow_ui import proceed_label_for_task

        self.assertEqual(
            proceed_label_for_task("checklist", process=self.process),
            "Now proceed to Aluminium Sulphate Dyn receiving checklist",
        )
        self.assertEqual(
            proceed_label_for_task("record_result", process=self.process, task=self.task),
            "Now proceed to Aluminium Sulphate Dyn laboratory analysis",
        )

        self.client.force_login(self.analyst)
        res_initial = self.client.get("/ca/tasks/")
        self.assertEqual(res_initial.status_code, 200)
        self.assertIn("Now proceed to Aluminium Sulphate Dyn laboratory analysis", res_initial.content.decode("utf-8"))

        # Complete first parameter -> button transforms dynamically to pH analysis
        BatchTestResult.objects.create(
            batch=self.batch,
            parameter=self.spec_al,
            value=Decimal("17.10"),
            status=BatchTestResult.Status.PASS,
            analyst=self.analyst,
        )
        self.assertEqual(
            proceed_label_for_task("record_result", process=self.process, task=self.task),
            "Now proceed to pH analysis",
        )
        res_next = self.client.get("/ca/tasks/")
        self.assertEqual(res_next.status_code, 200)
        self.assertIn("Now proceed to pH analysis", res_next.content.decode("utf-8"))
        self.assertNotIn("Now proceed to pH determination", res_next.content.decode("utf-8"))

    def test_fresh_standardization_popup_auto_populates_step1_and_hides_bottom_textboxes(self):
        from datetime import date, timedelta
        from analysis_methods.models import ChemicalAnalysisMethod
        from ca.chemical_flow import ChemicalAnalysisFlow
        from ca.models import ChemicalWorkflowEvent
        from inventory.models import Category, LaboratoryReagent
        from standardization.models import Standardization
        from viewflow.workflow.models import Task

        cat, _ = Category.objects.get_or_create(name="Auto Std Reagents")
        edta = LaboratoryReagent.objects.create(rname="EDTA AutoStd", quantity=Decimal("100"), category=cat)
        zncl2 = LaboratoryReagent.objects.create(rname="Zinc Chloride AutoStd", quantity=Decimal("250"), category=cat)
        method_al, _ = ChemicalAnalysisMethod.objects.update_or_create(
            method="Complexometric Titration (EDTA Method)",
            version=101,
            defaults={
                "is_active": True,
                "kebs_reference": "KS 85:2007",
                "formula": "((10.2 * (20 - V)) / E) * (N1 / 0.1)",
                "unit": "% m/m",
                "rounding_precision": 2,
                "rounding_mode": "HALF_UP",
                "inputs_structure": [
                    {"name": "V1", "label": "Zinc chloride titre 1 (v₁)", "type": "decimal", "unit": "mL", "required": True, "min_value": "0", "max_value": "20"},
                    {"name": "V2", "label": "Zinc chloride titre 2 (v₂)", "type": "decimal", "unit": "mL", "required": True, "min_value": "0", "max_value": "20"},
                    {"name": "V3", "label": "Zinc chloride titre 3 (v₃)", "type": "decimal", "unit": "mL", "required": True, "min_value": "0", "max_value": "20"},
                    {"name": "V", "label": "Volume of Zinc Chloride Solution (V)", "type": "decimal", "unit": "mL", "required": False, "min_value": "0", "max_value": "20"},
                    {"name": "E", "label": "Mass of Sample Used (E)", "type": "decimal", "unit": "g", "required": True, "min_value": "0.0001", "max_value": "100"},
                    {"name": "N1", "label": "Known normality of EDTA reference standard (N1)", "type": "decimal", "unit": "N", "required": True, "uses_standardization": True, "standardization_value": "standard_normality"},
                ],
            },
        )
        ChemicalSpecification.objects.filter(pk=self.spec_al.pk).update(method=method_al)
        self.spec_al.refresh_from_db()
        active_spec_al = self.spec_al

        self.client.force_login(self.analyst)
        url = f"/ca/workflow/{self.process.pk}/record_result/{self.task.pk}/execute/?tab=parameter&parameter_id={active_spec_al.pk}"
        page_html = self.client.get(url).content.decode("utf-8")
        # Checklist-only entry hides visible bottom textboxes and renders popup modal + high-contrast heading styles
        self.assertIn("ca-checklist-hidden-store", page_html)
        self.assertNotIn("ca-alumina-synced-fields", page_html)
        self.assertIn('data-std-modal', page_html)
        self.assertIn(".ca-ph-procedure__heading h3{margin:.15rem 0 .38rem;color:#f8fbff!important", page_html)

        # Fresh standardization via popup auto-populates Step 1 and redirects to parameter tab
        post_std = self.client.post(
            url,
            data={
                "workflow_action": "save_standardization",
                "parameter_id": str(active_spec_al.pk),
                "standard": str(edta.pk),
                "titrant": str(zncl2.pk),
                "standard_normality": "0.1000",
                "aliquot_volume_ml": "25.00",
                "preparation_date": str(date.today()),
                "titre1": "25.00",
                "titre2": "25.00",
                "titre3": "25.00",
                "response_format": "json",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(post_std.status_code, 200, post_std.content)
        payload = post_std.json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["auto_populated"])
        self.assertIn("Prepared by Mercy Wanjiku", payload["record"]["label"])
        self.assertIn(date.today().strftime("%d %b %Y"), payload["record"]["label"])
        self.assertEqual(payload["state"]["checked_steps"], [1])
        self.assertEqual(payload["state"]["pending_field"], "")
        self.assertEqual(payload["state"]["inputs"]["N1"], "0.1000")
        self.assertEqual(payload["state"]["next_step"], 2)

        refreshed_html = self.client.get(url).content.decode("utf-8")
        self.assertIn("Prepared by Mercy Wanjiku", refreshed_html)
        self.assertIn(date.today().strftime("%d %b %Y"), refreshed_html)

        # Out-of-range sample weight (outside 9.50–20.50 g) rejected on Step 2 popup
        ChemicalWorkflowEvent.objects.filter(process=self.process).update(
            occurred_at=timezone.now() - timedelta(seconds=6)
        )
        self.assertEqual(
            self.client.post(url, {"assay_procedure_action": "check_step", "step_number": "2"}).status_code,
            200,
        )
        bad_weight = self.client.post(
            url,
            {"assay_procedure_action": "record_input", "field_name": "E", "value": "2.50"},
        )
        self.assertEqual(bad_weight.status_code, 400)
        self.assertIn("9.5", bad_weight.json()["message"])

    def test_distinct_high_contrast_chrome_css_tokens_present(self):
        from pathlib import Path
        from django.conf import settings

        theme_css = (Path(settings.BASE_DIR) / "core" / "static" / "core" / "css" / "theme.css").read_text(encoding="utf-8")
        bridge_css = (Path(settings.BASE_DIR) / "core" / "static" / "core" / "css" / "ca-theme-bridge.css").read_text(encoding="utf-8")
        base_css = (Path(settings.BASE_DIR) / "core" / "static" / "core" / "css" / "base.css").read_text(encoding="utf-8")

        for token in ("--topbar-bg-end:", "--sidebar-bg-end:", "--chrome-text:", "--chrome-accent:", "--chrome-control-bg:"):
            self.assertIn(token, theme_css)
        self.assertIn(".ca-context-topbar", bridge_css)
        self.assertIn(".shift-supervisor-tag strong", bridge_css)
        self.assertIn(".shift-handover-btn.is-window-closed", bridge_css)
        self.assertIn("aside#ca-sidebar", bridge_css)
        self.assertNotIn("headerSweep", base_css)
