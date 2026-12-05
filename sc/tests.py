import json
from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, RequestFactory

from core.models import Section
from sc.models import (
    AnnualLeave,
    MonthlyDutyRoster,
    Shift,
    ShiftAssignment,
    ShiftSectionRequirement,
    ShiftSupervisor,
)
from sc.ViewDashboard import DashboardView
from t.models import TreatmentPlant

User = get_user_model()


class ShiftModelArchitectureTests(TestCase):
    def setUp(self):
        self.plant = TreatmentPlant.objects.create(name="Central Plant", code="CP")
        self.section = Section.objects.create(name="Operations", treatment_plant=self.plant, is_active=True)

        self.user = User.objects.create_user(
            "NCWSC10001",
            "operator1@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="John",
            last_name="Doe",
            assigned_treatment_plant=self.plant,
            section=self.section,
            is_active=True,
        )
        self.supervisor_user = User.objects.create_user(
            "NCWSC10002",
            "supervisor1@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Jane",
            last_name="Smith",
            assigned_treatment_plant=self.plant,
            section=self.section,
            is_active=True,
        )

        self.morning_shift = Shift.objects.create(
            name="Morning Shift",
            treatment_plant=self.plant,
            start_time=time(8, 0),
            end_time=time(16, 0),
        )
        self.night_shift = Shift.objects.create(
            name="Night Shift",
            treatment_plant=self.plant,
            start_time=time(22, 0),
            end_time=time(6, 0),
        )

        self.requirement = ShiftSectionRequirement.objects.create(
            shift=self.morning_shift,
            section=self.section,
            weekday_required=2,
            weekend_required=1,
            holiday_required=1,
            minimum_required=1,
            maximum_allowed=5,
        )
        self.night_requirement = ShiftSectionRequirement.objects.create(
            shift=self.night_shift,
            section=self.section,
            weekday_required=1,
            weekend_required=1,
            holiday_required=1,
            minimum_required=1,
            maximum_allowed=3,
        )

        self.supervisor = ShiftSupervisor.objects.create(
            treatment_plant=self.plant,
            section=self.section,
            user=self.supervisor_user,
            is_active=True,
        )

        self.test_date = date(2026, 11, 10)  # A Tuesday
        self.roster, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=self.plant,
            month=self.test_date.month,
            year=self.test_date.year,
        )

    def test_shift_window_and_overlap(self):
        start_dt, end_dt = self.morning_shift.get_window(self.test_date)
        self.assertEqual(start_dt.time(), time(8, 0))
        self.assertEqual(end_dt.time(), time(16, 0))
        self.assertFalse(self.morning_shift.is_overnight)

        night_start, night_end = self.night_shift.get_window(self.test_date)
        self.assertTrue(self.night_shift.is_overnight)
        self.assertEqual(night_end.date(), self.test_date + timedelta(days=1))

        self.assertFalse(self.morning_shift.overlaps_with(self.test_date, self.night_shift, self.test_date))

    def test_single_shift_per_day_gating(self):
        # Assign operator to morning shift
        assignment = ShiftAssignment.create_assignment(
            staff=self.user,
            shift=self.morning_shift,
            date=self.test_date,
            duty_roster=self.roster,
            supervisor=self.supervisor_user,
        )
        self.assertIsNotNone(assignment.pk)

        # Checking conflict for another shift on same day must report conflict
        has_conflict, reason = self.night_shift.check_staff_conflict(self.user.pk, self.test_date)
        self.assertTrue(has_conflict)
        self.assertIn("cannot work across shifts", reason)

        # Attempting to create duplicate same-day assignment must raise ValidationError
        with self.assertRaises(ValidationError):
            ShiftAssignment.create_assignment(
                staff=self.user,
                shift=self.night_shift,
                date=self.test_date,
                duty_roster=self.roster,
            )

    def test_overnight_shift_yesterday_blocks_today(self):
        yesterday = self.test_date - timedelta(days=1)
        yesterday_roster, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=self.plant,
            month=yesterday.month,
            year=yesterday.year,
        )
        ShiftAssignment.create_assignment(
            staff=self.user,
            shift=self.night_shift,
            date=yesterday,
            duty_roster=yesterday_roster,
            supervisor=self.supervisor_user,
        )

        has_conflict, reason = self.morning_shift.check_staff_conflict(self.user.pk, self.test_date)
        self.assertTrue(has_conflict)
        self.assertIn("overnight shift", reason)

    def test_leave_unavailability_gating(self):
        AnnualLeave.objects.create(
            staff=self.user,
            treatment_plant=self.plant,
            status=AnnualLeave.STATUS_ANNUAL_LEAVE,
            start_date=self.test_date,
            end_date=self.test_date + timedelta(days=3),
        )

        is_eligible, reason = self.morning_shift.is_staff_eligible(self.user, self.test_date)
        self.assertFalse(is_eligible)
        self.assertIn("annual leave", reason)

    def test_active_supervisor_resolution(self):
        active_sup = ShiftSupervisor.get_active_supervisor(self.plant.pk, self.section.pk)
        self.assertEqual(active_sup.pk, self.supervisor_user.pk)

        sup_map = ShiftSupervisor.get_supervisors_map([self.plant.pk], [self.section.pk])
        self.assertEqual(sup_map.get((self.plant.pk, self.section.pk)).pk, self.supervisor_user.pk)

    def test_move_assignment(self):
        target_date = self.test_date + timedelta(days=1)
        assignment = ShiftAssignment.create_assignment(
            staff=self.user,
            shift=self.morning_shift,
            date=self.test_date,
            duty_roster=self.roster,
        )

        assignment.move_assignment(
            target_shift=self.morning_shift,
            target_date=target_date,
            remarks="Moved to next day",
        )
        self.assertEqual(assignment.date, target_date)
        self.assertIn("Moved to next day", assignment.remarks)

    def test_dashboard_view_rendering(self):
        self.client.force_login(self.supervisor_user)
        response = self.client.get("/sc/?month=11&year=2026")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Shift Work Management", response.content.decode())
        self.assertIn("weeks", response.context)
        self.assertIn("table_row_count", response.context)

    def test_pool_supervisor_and_workload_balancing(self):
        from sc.services.supervisor_balance_service import (
            balance_supervisors_for_roster,
            get_supervisor_workload_summary,
        )

        # Create two more active pool supervisors in the same section
        user_b = User.objects.create_user(
            "NCWSC10003",
            "sup_b@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Pool",
            last_name="Two",
            assigned_treatment_plant=self.plant,
            section=self.section,
            is_active=True,
        )
        user_c = User.objects.create_user(
            "NCWSC10004",
            "sup_c@nairobiwater.co.ke",
            password="TestPassword123!",
            first_name="Pool",
            last_name="Three",
            assigned_treatment_plant=self.plant,
            section=self.section,
            is_active=True,
        )

        ShiftSupervisor.objects.create(
            treatment_plant=self.plant,
            section=self.section,
            user=user_b,
            is_active=True,
        )
        ShiftSupervisor.objects.create(
            treatment_plant=self.plant,
            section=self.section,
            user=user_c,
            is_active=True,
        )

        res = balance_supervisors_for_roster(
            treatment_plant_id=self.plant.pk,
            section_id=self.section.pk,
            year=2026,
            month=11,
            overwrite_existing=True,
        )
        self.assertTrue(res["success"])
        self.assertGreater(res["slots_assigned"], 0)
        summary = res["summary"]
        self.assertEqual(summary["total_supervisors"], 3)
        self.assertLessEqual(summary["fairness_spread"], 1)

        # Test AJAX endpoint
        self.supervisor_user.is_superuser = True
        self.supervisor_user.save(update_fields=("is_superuser",))
        self.client.force_login(self.supervisor_user)
        post_res = self.client.post(
            "/sc/roster/assignment-action/",
            data=json.dumps({
                "action": "balance_supervisors",
                "plant_id": self.plant.pk,
                "section_id": self.section.pk,
                "year": 2026,
                "month": 11,
            }),
            content_type="application/json",
        )
        self.assertEqual(post_res.status_code, 200)
        self.assertTrue(post_res.json()["ok"])

    def test_any_section_user_can_supervise_any_shift_dynamically(self):
        from sc.services.supervisor_balance_service import balance_supervisors_for_roster

        # Create a brand new plant, section, shifts, and regular section users
        # with ZERO standing ShiftSupervisor records configured.
        plant = TreatmentPlant.objects.create(name="Dynamic Plant", code="DP")
        section = Section.objects.create(name="Lab Dynamic", code="LDYN", treatment_plant=plant, is_active=True)
        morning = Shift.objects.create(name="Day Shift", treatment_plant=plant, start_time=time(8, 0), end_time=time(16, 0))
        evening = Shift.objects.create(name="Evening Shift", treatment_plant=plant, start_time=time(16, 0), end_time=time(0, 0))
        night = Shift.objects.create(name="Midnight Shift", treatment_plant=plant, start_time=time(0, 0), end_time=time(8, 0))
        for shift in (morning, evening, night):
            ShiftSectionRequirement.objects.create(
                shift=shift,
                section=section,
                weekday_required=1,
                weekend_required=1,
                holiday_required=1,
                minimum_required=1,
                maximum_allowed=5,
            )

        staff_users = [
            User.objects.create_user(
                f"NCWSC9000{i}",
                f"dyn{i}@nairobiwater.co.ke",
                password="TestPassword123!",
                first_name=f"User{i}",
                last_name="Dynamic",
                assigned_treatment_plant=plant,
                section=section,
                is_active=True,
                must_change_password=False,
            )
            for i in range(1, 5)
        ]

        # 1. Dynamic balance works with zero pre-configured ShiftSupervisor rows
        res = balance_supervisors_for_roster(
            treatment_plant_id=plant.pk,
            section_id=section.pk,
            year=2026,
            month=11,
            overwrite_existing=True,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["summary"]["total_supervisors"], 4)
        self.assertGreater(res["slots_assigned"], 0)
        self.assertLessEqual(res["summary"]["fairness_spread"], 1)

        # 2. ShiftSupervisor has no shift FK at all and supervisors rotate
        #    freely across all shifts in the monthly roster.
        self.assertFalse(hasattr(ShiftSupervisor, "shift"))
        standing = ShiftSupervisor.objects.create(
            treatment_plant=plant,
            section=section,
            user=staff_users[0],
            is_active=True,
        )
        self.assertEqual(standing.section_id, section.pk)

        roster, _ = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant=plant,
            month=12,
            year=2026,
        )
        MonthlyDutyRoster.assign_monthly_shifts_bulk(roster, section)
        shifts_worked_by_standing = set(
            ShiftAssignment.objects.filter(
                staff=staff_users[0],
                date__year=2026,
                date__month=12,
                is_deleted=False,
            ).values_list("shift_id", flat=True)
        )
        self.assertGreater(len(shifts_worked_by_standing), 1)

        # 3. Any section user can be picked via the weekly supervisor action for any shift
        admin_user = staff_users[3]
        admin_user.is_superuser = True
        admin_user.save(update_fields=("is_superuser",))
        self.client.force_login(admin_user)
        week_start, week_end = MonthlyDutyRoster.get_week_bounds(date(2026, 12, 7))
        pick_res = self.client.post(
            "/sc/roster/assignment-action/",
            data=json.dumps({
                "action": "supervisor",
                "user_id": staff_users[1].pk,
                "shift_id": evening.pk,
                "section_id": section.pk,
                "plant_id": plant.pk,
                "week_start": week_start.isoformat(),
                "week_end": week_end.isoformat(),
            }),
            content_type="application/json",
        )
        self.assertEqual(pick_res.status_code, 200, pick_res.content.decode())
        self.assertTrue(pick_res.json()["ok"])
        self.assertEqual(
            ShiftSupervisor.get_active_supervisor(plant.pk, section.pk, evening.pk, date(2026, 12, 7)).pk,
            staff_users[1].pk,
        )

