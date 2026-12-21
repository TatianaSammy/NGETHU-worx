from __future__ import annotations

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from types import SimpleNamespace

from django.db.models import Exists, F, OuterRef, Q
from django.shortcuts import render
from django.utils import timezone
from django.views import View

from core.mixins import WanjalaMixin
from core.models import Section
from core.plant_section_scope import section_scope_q, user_plant_section
from sc.exports import export_shift_assignments
from sc.models import (
    AnnualLeave,
    INCHARGE_GROUPS,
    MonthlyDutyRoster,
    PublicHoliday,
    Shift,
    ShiftAssignment,
    ShiftSectionRequirement,
    ShiftSupervisor,
    is_user_incharge,
)
from django.contrib.auth import get_user_model
from t.models import TreatmentPlant


class DashboardView(WanjalaMixin, View):
    template_name = "sc/dashboard.html"
    app_label = "sc"

    def handle_export(self, request):
        return self.get(request)

    def get(self, request):
        if response := self.process_request(request):
            return response
        self.check_idle_timeout()

        today = timezone.localdate()
        now = timezone.now()
        month = self._bounded_int(request.GET.get("month"), 1, 12, today.month)
        year = self._bounded_int(request.GET.get("year"), 2000, 2100, today.year)
        month_start = date(year, month, 1)
        month_end = date(year, month, monthrange(year, month)[1])
        is_superuser = bool(request.user.is_superuser)
        assigned_plant_id, assigned_section_id = user_plant_section(request.user)
        plant_options = TreatmentPlant.objects.order_by("name") if is_superuser else TreatmentPlant.objects.filter(pk=assigned_plant_id)
        selected_plant = None
        invalid_plant = False

        if is_superuser:
            requested_plant = (request.GET.get("plant") or "").strip()
            if requested_plant and requested_plant.isdecimal():
                selected_plant = TreatmentPlant.objects.filter(pk=requested_plant).first()
                invalid_plant = selected_plant is None
            elif requested_plant:
                invalid_plant = True
        elif assigned_plant_id:
            selected_plant = TreatmentPlant.objects.filter(pk=assigned_plant_id).first()

        sections = Section.objects.filter(
            is_active=True,
            shift_requirements__shift__is_deleted=False,
            shift_requirements__section__is_active=True,
        ).filter(section_scope_q(
            "treatment_plant_id",
            F("shift_requirements__shift__treatment_plant_id"),
        )).distinct().order_by("name")
        if selected_plant:
            sections = sections.filter(
                section_scope_q("treatment_plant_id", selected_plant.pk),
                shift_requirements__shift__treatment_plant_id=selected_plant.pk,
            )
        elif not is_superuser or invalid_plant:
            sections = sections.none()

        scope_issue = ""
        if not is_superuser and not assigned_plant_id:
            scope_issue = "plant"
        elif not is_superuser and assigned_plant_id and not selected_plant:
            scope_issue = "plant"
        elif not is_superuser and not assigned_section_id:
            scope_issue = "section"
        elif invalid_plant:
            scope_issue = "invalid_plant"

        section_filter = (request.GET.get("filter_section") or "").strip()
        selected_section = None
        invalid_section = False
        if is_superuser:
            if section_filter and section_filter.isdecimal():
                selected_section = sections.filter(pk=section_filter).first()
                invalid_section = selected_section is None
            elif section_filter:
                invalid_section = True
        elif assigned_section_id and scope_issue != "section":
            selected_section = sections.filter(pk=assigned_section_id).first()
            if selected_section is None:
                scope_issue = "section"

        if invalid_section and not invalid_plant:
            scope_issue = "invalid_section"

        scoped_shifts = Shift.objects.filter(
            is_deleted=False,
            section_requirements__section__is_active=True,
        ).filter(section_scope_q(
            "section_requirements__section__treatment_plant_id",
            F("treatment_plant_id"),
        )).select_related("treatment_plant").distinct().order_by("start_time", "name")
        if selected_plant:
            scoped_shifts = scoped_shifts.filter(treatment_plant_id=selected_plant.pk)
        elif not is_superuser:
            scoped_shifts = scoped_shifts.none()
        if selected_section:
            scoped_shifts = scoped_shifts.filter(section_requirements__section_id=selected_section.pk).distinct()
            if not selected_plant and selected_section.treatment_plant_id:
                scoped_shifts = scoped_shifts.filter(treatment_plant_id=selected_section.treatment_plant_id)
        elif not is_superuser:
            scoped_shifts = scoped_shifts.filter(section_requirements__section_id=assigned_section_id).distinct() if assigned_section_id else scoped_shifts.none()
        if invalid_plant or invalid_section or scope_issue in {"plant", "section"}:
            scoped_shifts = scoped_shifts.none()

        requirements = ShiftSectionRequirement.objects.filter(
            shift__in=scoped_shifts,
            section__is_active=True,
        ).filter(section_scope_q("section__treatment_plant_id", F("shift__treatment_plant_id")))
        if selected_section:
            requirements = requirements.filter(section_id=selected_section.pk)
        if not is_superuser and assigned_section_id:
            requirements = requirements.filter(section_id=assigned_section_id)

        shift_filter = (request.GET.get("shift") or "").strip()
        if shift_filter:
            if shift_filter.isdecimal() and scoped_shifts.filter(pk=shift_filter).exists():
                requirements = requirements.filter(shift_id=shift_filter)
            else:
                requirements = requirements.none()

        assignments = ShiftAssignment.objects.filter(
            is_deleted=False,
            date__range=(month_start, month_end),
            shift__is_deleted=False,
            duty_roster__month=month,
            duty_roster__year=year,
            shift__treatment_plant_id=F("duty_roster__treatment_plant_id"),
            staff__assigned_treatment_plant_id=F("shift__treatment_plant_id"),
            shift__section_requirements__section__is_active=True,
            shift__section_requirements__section_id=F("staff__section_id"),
        ).filter(section_scope_q(
            "shift__section_requirements__section__treatment_plant_id",
            F("shift__treatment_plant_id"),
        )).exclude(
            staff__groups__name__in=INCHARGE_GROUPS,
        ).exclude(
            staff__annual_leave_records__status__in=AnnualLeave.EXEMPT_FROM_ROUTINE_STATUSES,
            staff__annual_leave_records__start_date__lte=F("date"),
            staff__annual_leave_records__end_date__gte=F("date"),
        ).annotate(
            _is_active_temp_supervisor=Exists(
                ShiftAssignment.objects.filter(
                    temp_supervisor_id=OuterRef("staff_id"),
                    date=OuterRef("date"),
                    is_deleted=False,
                    temp_supervisor_start__lte=now,
                    temp_supervisor_end__gt=now,
                ).exclude(pk=OuterRef("pk"))
            )
        ).filter(_is_active_temp_supervisor=False).select_related(
            "staff",
            "staff__section",
            "shift",
            "shift__treatment_plant",
            "duty_roster",
            "supervisor",
            "temp_supervisor",
            "handover_to",
            "reassigned_from",
            "reassigned_from__staff",
            "reassigned_from__shift",
        ).distinct()

        if is_superuser:
            if selected_plant:
                assignments = assignments.filter(
                    shift__treatment_plant_id=selected_plant.pk,
                    duty_roster__treatment_plant_id=selected_plant.pk,
                    staff__assigned_treatment_plant_id=selected_plant.pk,
                )
            elif selected_section and selected_section.treatment_plant_id:
                assignments = assignments.filter(
                    shift__treatment_plant_id=selected_section.treatment_plant_id,
                    duty_roster__treatment_plant_id=selected_section.treatment_plant_id,
                    staff__assigned_treatment_plant_id=selected_section.treatment_plant_id,
                )
        elif assigned_plant_id and assigned_section_id and scope_issue != "section":
            assignments = assignments.filter(
                shift__treatment_plant_id=assigned_plant_id,
                duty_roster__treatment_plant_id=assigned_plant_id,
                staff__assigned_treatment_plant_id=assigned_plant_id,
                staff__section_id=assigned_section_id,
                shift__section_requirements__section_id=assigned_section_id,
            )
        else:
            assignments = assignments.none()

        if selected_section:
            assignments = assignments.filter(
                staff__section_id=selected_section.pk,
                shift__section_requirements__section_id=selected_section.pk,
            )
        if scope_issue in {"plant", "section", "invalid_plant", "invalid_section"}:
            assignments = assignments.none()

        roster_assignments = assignments
        query = (request.GET.get("q") or "").strip()
        if query:
            assignments = assignments.filter(
                Q(staff__first_name__icontains=query)
                | Q(staff__last_name__icontains=query)
                | Q(staff__username__icontains=query)
                | Q(staff__section__name__icontains=query)
                | Q(shift__name__icontains=query)
                | Q(shift__treatment_plant__name__icontains=query)
                | Q(supervisor__first_name__icontains=query)
                | Q(supervisor__last_name__icontains=query)
                | Q(remarks__icontains=query)
            )

        attendance_filter = (request.GET.get("attendance") or "").strip()
        attendance_values = {value for value, _label in ShiftAssignment.ATTENDANCE_CHOICES}
        if attendance_filter in attendance_values:
            assignments = assignments.filter(attendance_status=attendance_filter)
        elif attendance_filter:
            assignments = assignments.none()

        day_type_filter = (request.GET.get("day_type") or "").strip()
        declared_holiday_dates = set(PublicHoliday.objects.filter(
            date__range=(month_start, month_end),
        ).values_list("date", flat=True))
        if day_type_filter == ShiftAssignment.DAYTYPE_WEEKEND:
            # Calendar date wins over stale legacy labels; Django week_day: Sun=1, Sat=7.
            assignments = assignments.filter(date__week_day__in=(1, 7)).exclude(date__in=declared_holiday_dates)
        elif day_type_filter == ShiftAssignment.DAYTYPE_WEEKDAY:
            assignments = assignments.filter(date__week_day__range=(2, 6)).exclude(date__in=declared_holiday_dates)
        elif day_type_filter == ShiftAssignment.DAYTYPE_HOLIDAY:
            assignments = assignments.filter(date__in=declared_holiday_dates)
        elif day_type_filter:
            assignments = assignments.none()

        assignments = assignments.distinct().order_by("date", "shift__start_time", "staff__last_name", "staff__first_name", "pk")
        total_assignments = assignments.count()
        assignment_rows = list(assignments)
        roster_assignment_rows = list(roster_assignments)
        calendar_holiday_dates = declared_holiday_dates
        requirement_rows = list(requirements.select_related("shift", "shift__treatment_plant", "section").order_by(
            "shift__treatment_plant__name", "section__name", "shift__start_time", "shift__name"
        ))
        export_format = (request.GET.get("export") or request.GET.get("type") or "").lower()

        weeks = MonthlyDutyRoster.get_weeks_in_month(year, month)
        week_lookup = {
            start: {"start": start, "end": end, "rows": []}
            for start, end in weeks
        }

        def get_assignment_week(target_date):
            for start, end in weeks:
                if start <= target_date <= end:
                    return start, end
            week_start = max(month_start, target_date - timedelta(days=target_date.weekday()))
            week_end = min(month_end, week_start + timedelta(days=6))
            return week_start, week_end

        def group_assignments(rows):
            grouped = {}
            for assignment in rows:
                week_start, week_end = get_assignment_week(assignment.date)
                assignment.roster_week_start = week_start
                assignment.roster_week_end = week_end
                group_key = (week_start, assignment.shift_id, assignment.staff.section_id)
                grouped.setdefault(group_key, {"weekday": [], "weekend": [], "holiday": []})
                if assignment.date in calendar_holiday_dates:
                    effective_day_type = ShiftAssignment.DAYTYPE_HOLIDAY
                elif assignment.date.weekday() >= 5:
                    effective_day_type = ShiftAssignment.DAYTYPE_WEEKEND
                else:
                    effective_day_type = ShiftAssignment.DAYTYPE_WEEKDAY
                grouped[group_key].setdefault(effective_day_type, []).append(assignment)
            return grouped

        assignment_groups = group_assignments(assignment_rows)
        roster_assignment_groups = group_assignments(roster_assignment_rows)

        leave_query = AnnualLeave.objects.filter(
            status__in=AnnualLeave.EXEMPT_FROM_ROUTINE_STATUSES,
            start_date__lte=month_end,
            end_date__gte=month_start,
            staff__assigned_treatment_plant_id=F("treatment_plant_id"),
        ).select_related("staff", "staff__section", "treatment_plant").order_by(
            "staff__last_name", "staff__first_name", "start_date"
        )
        plant_ids = {requirement.shift.treatment_plant_id for requirement in requirement_rows}
        section_ids = {requirement.section_id for requirement in requirement_rows}
        shift_ids = {requirement.shift_id for requirement in requirement_rows}
        if selected_plant:
            leave_query = leave_query.filter(treatment_plant_id=selected_plant.pk)
        elif not is_superuser:
            leave_query = leave_query.filter(treatment_plant_id=assigned_plant_id)
        elif selected_section and selected_section.treatment_plant_id:
            leave_query = leave_query.filter(treatment_plant_id=selected_section.treatment_plant_id)
        elif plant_ids:
            leave_query = leave_query.filter(treatment_plant_id__in=plant_ids)
        else:
            leave_query = leave_query.none()
        if selected_section:
            leave_query = leave_query.filter(staff__section_id=selected_section.pk)
        elif not is_superuser:
            leave_query = leave_query.filter(staff__section_id=assigned_section_id)
        elif section_ids:
            leave_query = leave_query.filter(staff__section_id__in=section_ids)
        else:
            leave_query = leave_query.none()
        leave_rows = list(leave_query)

        designated_supervisors = ShiftSupervisor.get_supervisors_map(
            plant_ids,
            section_ids,
        ) if plant_ids and section_ids else {}
        section_users_by_scope = defaultdict(list)
        if plant_ids and section_ids:
            for candidate_user in (
                get_user_model().objects.filter(
                    is_active=True,
                    assigned_treatment_plant_id__in=plant_ids,
                    section_id__in=section_ids,
                )
                .prefetch_related("groups")
                .order_by("last_name", "first_name", "username")
            ):
                if is_user_incharge(candidate_user, section_id=candidate_user.section_id):
                    continue
                section_users_by_scope[(candidate_user.assigned_treatment_plant_id, candidate_user.section_id)].append(
                    candidate_user
                )
        shift_supervisors_by_scope = defaultdict(list)
        shift_supervisor_ids_by_scope = defaultdict(set)
        if plant_ids and section_ids:
            for designation in ShiftSupervisor.objects.filter(
                treatment_plant_id__in=plant_ids,
                section_id__in=section_ids,
                is_active=True,
                user__is_active=True,
                section__is_active=True,
            ).filter(
                Q(user__is_superuser=True)
                | Q(
                    user__assigned_treatment_plant_id=F("treatment_plant_id"),
                    user__section_id=F("section_id"),
                )
            ).select_related("user", "section").order_by(
                "treatment_plant_id", "section_id", "user__last_name", "user__first_name", "user__username"
            ):
                if is_user_incharge(designation.user, section_id=designation.section_id):
                    continue
                scope_key = (designation.treatment_plant_id, designation.section_id)
                shift_supervisor_ids_by_scope[scope_key].add(designation.user_id)
                shift_supervisors_by_scope[scope_key].append(designation.user)
        for week_start, week_end in weeks:
            week = week_lookup[week_start]
            for requirement in requirement_rows:
                plant_id = requirement.shift.treatment_plant_id
                section_id = requirement.section_id
                group_key = (week_start, requirement.shift_id, section_id)
                category_assignments = assignment_groups.get(group_key, {"weekday": [], "weekend": [], "holiday": []})
                category_roster = roster_assignment_groups.get(group_key, {"weekday": [], "weekend": [], "holiday": []})
                rows = [a for category in category_roster.values() for a in category]
                rows_by_date = defaultdict(list)
                for assignment in rows:
                    rows_by_date[assignment.date].append(assignment)
                dates_by_category = {"holiday": [], "weekday": [], "weekend": []}
                day = week_start
                while day <= week_end:
                    category = "holiday" if day in calendar_holiday_dates else "weekend" if day.weekday() >= 5 else "weekday"
                    dates_by_category[category].append(day)
                    day += timedelta(days=1)
                category_slots = []
                for value, label in (("holiday", "Public holiday"), ("weekday", "Weekdays"),
                                     ("weekend", "Saturday and Sunday")):
                    days = []
                    for roster_date in dates_by_category[value]:
                        day_type = ("holiday" if roster_date in calendar_holiday_dates else
                                    "weekend" if roster_date.weekday() >= 5 else "weekday")
                        assigned = sorted(rows_by_date.get(roster_date, []), key=lambda a: (
                            a.staff.last_name.casefold(), a.staff.first_name.casefold(), a.staff_id))
                        required = requirement.get_required_staff(day_type)
                        limit = required if day_type in ("weekend", "holiday") else requirement.maximum_allowed
                        status = requirement.get_staffing_status(len(assigned), day_type)
                        days.append(SimpleNamespace(date=roster_date, iso_date=roster_date.isoformat(),
                            label=roster_date.strftime("%a, %d %b"), day_type=day_type,
                            is_holiday=day_type == "holiday", assignments=assigned,
                            can_add=len(assigned) < limit, status=status, required=required))
                    statuses = [day.status for day in days]
                    if not days:
                        staffing_state = "unplanned"
                    elif "overstaffed" in statuses:
                        staffing_state = "overstaffed"
                    elif all(status == "empty" for status in statuses):
                        staffing_state = "empty"
                    elif any(status in {"empty", "understaffed"} for status in statuses):
                        staffing_state = "understaffed"
                    else:
                        staffing_state = "optimal"
                    weekly_members = {}
                    for roster_day in days:
                        for assignment in roster_day.assignments:
                            weekly_members.setdefault(assignment.staff_id, assignment)
                    weekly_assignments = []
                    for assignment in sorted(weekly_members.values(), key=lambda item: (
                        item.staff.last_name.casefold(),
                        item.staff.first_name.casefold(),
                        item.staff_id,
                    )):
                        weekly_assignments.append(SimpleNamespace(
                            pk=assignment.pk,
                            staff=assignment.staff,
                            staff_id=assignment.staff_id,
                            date=assignment.date,
                            attendance_status=assignment.attendance_status,
                        ))
                    category_date_labels = {
                        "holiday": "No public holiday dates are recorded in this week.",
                        "weekday": "No non-holiday weekdays are included in this roster week.",
                        "weekend": "No Saturday or Sunday dates are included in this roster week.",
                    }
                    category_slots.append({"value": value, "label": label, "days": days,
                        "assignments": weekly_assignments,
                        "date_values": [d.iso_date for d in days], "scheduled_days": len(days),
                        "covered_days": sum(d.status == "optimal" for d in days),
                        "staffing_state": staffing_state, "staffing_label": staffing_state.replace("_", " ").title(),
                        "assigned_count": len(weekly_assignments),
                        "assignment_occurrences": sum(len(d.assignments) for d in days),
                        "can_add": any(d.can_add for d in days),
                        "drop_label": category_date_labels[value] if not days else "",
                        "required_per_day": requirement.get_required_staff(
                            ShiftAssignment.DAYTYPE_HOLIDAY if value == "holiday" else
                            ShiftAssignment.DAYTYPE_WEEKEND if value == "weekend" else
                            ShiftAssignment.DAYTYPE_WEEKDAY)})
                scope = (plant_id, section_id)
                eligible_ids = shift_supervisor_ids_by_scope.get(scope, set())
                candidates_by_id = {}
                for assignment in rows:
                    if assignment.staff_id in eligible_ids:
                        candidates_by_id.setdefault(assignment.staff_id, SimpleNamespace(
                            pk=assignment.pk, staff_id=assignment.staff_id, staff=assignment.staff, on_shift=True))
                candidates = sorted(candidates_by_id.values(), key=lambda c: (
                    c.staff.last_name.casefold(), c.staff.first_name.casefold(), c.staff_id))
                supervisors = {}
                supervisors_by_date = defaultdict(set)
                temporary_assignment = None
                temporary = None
                now = timezone.now()
                for assignment in rows:
                    if assignment.supervisor_id:
                        supervisors[assignment.supervisor_id] = assignment.supervisor
                        supervisors_by_date[assignment.date].add(assignment.supervisor_id)
                    if assignment.date == today and assignment.attendance_status == "present":
                        temporary_assignment = temporary_assignment or assignment
                    if (assignment.temp_supervisor_id and assignment.temp_supervisor_start and
                        assignment.temp_supervisor_end and assignment.temp_supervisor_start <= now < assignment.temp_supervisor_end):
                        temporary = assignment
                supervisor = next(iter(supervisors.values())) if len(supervisors) == 1 else None
                week["rows"].append({"shift": requirement.shift, "section": requirement.section,
                    "plant_id": plant_id, "slots": category_assignments, "category_slots": category_slots,
                    "shift_supervisor_id": None, "eligible_supervisor_ids": eligible_ids,
                    "supervisor_candidates": candidates, "temporary_supervisor_assignment": temporary_assignment,
                    "supervisor": temporary.temp_supervisor if temporary else supervisor,
                    "supervisor_names": sorted((u.get_full_name() or u.get_username() for u in supervisors.values())),
                    "duty_dates": sorted(rows_by_date),
                    "supervisor_is_temporary": bool(temporary), "supervisor_is_weekly": False,
                    "supervisor_conflict": any(len(ids) > 1 for ids in supervisors_by_date.values()),
                    "requirements": requirement})
            week["leave"] = {
                (leave.staff_id, leave.status, leave.start_date, leave.end_date): leave
                for leave in [
                    item for item in leave_rows
                    if item.start_date <= week_end and item.end_date >= week_start
                ]
            }.values()
            week["row_count"] = len(week["rows"])

        rostered_staff_by_date = defaultdict(set)
        rostered_assignments_by_date = defaultdict(dict)
        for assignment in roster_assignment_rows:
            scope_key = (assignment.shift.treatment_plant_id, assignment.staff.section_id)
            rostered_staff_by_date[assignment.date].add(assignment.staff_id)
            if scope_key in section_users_by_scope:
                rostered_assignments_by_date[assignment.date][
                    (assignment.staff_id, scope_key[0], scope_key[1])
                ] = assignment
        off_shift_scope_keys = {
            (requirement.shift.treatment_plant_id, requirement.section_id)
            for requirement in requirement_rows
        }
        annual_leave_by_staff = defaultdict(list)
        for leave in leave_rows:
            if leave.status == AnnualLeave.STATUS_ANNUAL_LEAVE:
                annual_leave_by_staff[leave.staff_id].append((leave.start_date, leave.end_date))
        for week in week_lookup.values():
            week["off_shift_slots"] = []
            dates_by_off_shift_category = {"holiday": [], "weekend": []}
            current_date = week["start"]
            while current_date <= week["end"]:
                if current_date in calendar_holiday_dates:
                    dates_by_off_shift_category["holiday"].append(current_date)
                elif current_date.weekday() >= 5:
                    dates_by_off_shift_category["weekend"].append(current_date)
                current_date += timedelta(days=1)
            week["off_shift_has_dates"] = any(dates_by_off_shift_category.values())
            for category, label in (("holiday", "Public Holiday Off"), ("weekend", "Weekend Off")):
                category_dates = dates_by_off_shift_category[category]
                if not category_dates:
                    continue
                off_staff_by_id = {}
                scheduled_staff_by_date = {}
                category_rostered_staff_ids = {
                    staff_id
                    for target_date in category_dates
                    for staff_id in rostered_staff_by_date.get(target_date, set())
                }
                category_annual_leave_ids = {
                    staff_id
                    for staff_id, leave_periods in annual_leave_by_staff.items()
                    if any(
                        leave_start <= target_date <= leave_end
                        for leave_start, leave_end in leave_periods
                        for target_date in category_dates
                    )
                }
                scoped_staff_ids = set()
                for scope_key in sorted(off_shift_scope_keys):
                    scope_staff = section_users_by_scope.get(scope_key, [])
                    for person in scope_staff:
                        scoped_staff_ids.add(person.pk)
                        if (person.pk not in category_rostered_staff_ids
                                and person.pk not in category_annual_leave_ids):
                            off_staff_by_id.setdefault(person.pk, SimpleNamespace(
                                person=person,
                                plant_id=scope_key[0],
                                section_id=scope_key[1],
                            ))
                for target_date in category_dates:
                    for assignment in rostered_assignments_by_date.get(target_date, {}).values():
                        scope_key = (assignment.shift.treatment_plant_id, assignment.staff.section_id)
                        if scope_key not in off_shift_scope_keys:
                            continue
                        scheduled_staff_by_date[
                            (assignment.staff_id, target_date, scope_key[0], scope_key[1])
                        ] = SimpleNamespace(
                            person=assignment.staff,
                            date=target_date,
                            date_label=target_date.strftime("%a, %d %b"),
                            plant_id=assignment.shift.treatment_plant_id,
                            section_id=assignment.staff.section_id,
                        )
                week["off_shift_slots"].append({
                    "category": category,
                    "label": label,
                    "dates": category_dates,
                    "date": category_dates[0],
                    "is_public_holiday": category == "holiday",
                    "has_staff_scope": bool(scoped_staff_ids),
                    "staff": sorted(off_staff_by_id.values(), key=lambda item: (
                        item.person.last_name.casefold(), item.person.first_name.casefold(), item.person.pk,
                    )),
                    "scheduled_staff": sorted(scheduled_staff_by_date.values(), key=lambda item: (
                        item.person.last_name.casefold(), item.person.first_name.casefold(), item.person.pk, item.date,
                    )),
                })

        query_url = self._query_url(request)
        previous_month = (month_start - timedelta(days=1)).replace(day=1)
        next_month = (month_end + timedelta(days=1)).replace(day=1)

        # Section-specific incharge user lookup
        User = get_user_model()
        incharge_user = None
        if selected_section:
            incharge_user = User.objects.filter(
                section_id=selected_section.pk,
                is_active=True,
                groups__name__in=INCHARGE_GROUPS,
            ).first()

        if selected_plant and selected_section:
            scope_description = f"{selected_plant.name} · {selected_section.name}"
        elif selected_plant:
            scope_description = selected_plant.name
        elif selected_section and selected_section.treatment_plant_id:
            scope_description = f"{selected_section.treatment_plant.name} · {selected_section.name}"
        elif selected_section:
            scope_description = f"All matching plants · {selected_section.name}"
        elif is_superuser:
            scope_description = "All treatment plants"
        else:
            scope_description = "Assigned treatment plant and section"
        all_category_slots = [
            slot
            for week in week_lookup.values()
            for row in week["rows"]
            for slot in row["category_slots"]
        ]
        scheduled_slots = [slot for slot in all_category_slots if slot["scheduled_days"]]
        covered_days = sum(slot["covered_days"] for slot in scheduled_slots)
        scheduled_days = sum(slot["scheduled_days"] for slot in scheduled_slots)
        context = {
            "app": {"name": "Shift Work Management", "label": "Shift Work Management"},
            "today": today,
            "selected_month": month,
            "selected_year": year,
            "month_label": month_start.strftime("%B %Y"),
            "month_choices": [(value, date(year, value, 1).strftime("%B")) for value in range(1, 13)],
            "year_choices": range(max(2000, year - 3), min(2100, year + 3) + 1),
            "plant_options": plant_options,
            "selected_plant": selected_plant,
            "show_plant_selector": is_superuser,
            "is_superuser": is_superuser,
            "sections": sections,
            "selected_section": selected_section,
            "incharge_user": incharge_user,
            "shift_options": scoped_shifts,
            "selected_shift": shift_filter,
            "attendance_choices": ShiftAssignment.ATTENDANCE_CHOICES,
            "day_type_choices": ShiftAssignment.DAYTYPE_CHOICES,
            "can_manage_public_holidays": is_superuser or request.user.has_perm("sc.change_shiftassignment") or request.user.has_perm("sc.add_shiftassignment"),
            "attendance_filter": attendance_filter,
            "day_type_filter": day_type_filter,
            "scope_issue": scope_issue,
            "weeks": list(week_lookup.values()),
            "total_assignments": total_assignments,
            "search_query": query,
            "can_add_roster": is_superuser or request.user.has_perm("sc.add_shiftassignment") or request.user.has_perm("sc.change_shiftassignment"),
            "can_edit_roster": is_superuser or request.user.has_perm("sc.change_shiftassignment"),
            "can_autopopulate_year": (
                (is_superuser or request.user.has_perm("sc.change_shiftassignment"))
                and not scope_issue
                and (is_superuser or bool(assigned_plant_id and assigned_section_id))
            ),
            "can_manage_availability": is_superuser or request.user.has_perm("sc.change_shiftassignment") or request.user.has_perm("sc.add_annualleave") or request.user.has_perm("sc.manage_staff_availability"),
            "can_manage_supervisors": is_superuser or any(request.user.has_perm(permission) for permission in (
                "sc.add_shiftsupervisor",
                "sc.change_shiftsupervisor",
            )),
            "can_manage_temporary_supervisors": is_superuser or request.user.has_perm("sc.change_shiftassignment") or any(
                request.user.has_perm(permission)
                for permission in ("sc.add_shiftsupervisor", "sc.change_shiftsupervisor")
            ),
            "scope_description": scope_description,
            "overall_coverage": round(covered_days * 100 / scheduled_days) if scheduled_days else 0,
            "understaffed_cells": sum(slot["staffing_state"] in {"empty", "understaffed"} for slot in scheduled_slots),
            "scheduled_staffing_days": scheduled_days,
            "previous_month_url": query_url(month=previous_month.month, year=previous_month.year),
            "next_month_url": query_url(month=next_month.month, year=next_month.year),
            "export_urls": {file_format: query_url(export=file_format) for file_format in ("csv", "xlsx", "pdf", "docx")},
            "table_row_count": sum(week["row_count"] for week in week_lookup.values()),
        }
        if export_format in {"csv", "xlsx", "pdf", "docx"}:
            if scope_issue == "plant":
                empty_message = "No treatment plant is assigned to your account — Ask an administrator to assign your account to a treatment plant."
            elif scope_issue == "section":
                empty_message = "No valid section is assigned to this treatment plant — Duty records remain limited to a valid section within your assigned treatment plant."
            elif scope_issue == "invalid_plant":
                empty_message = "The selected treatment plant is unavailable — Choose a treatment plant and section within your permitted scope."
            elif scope_issue == "invalid_section":
                empty_message = "The selected section is unavailable — Choose a treatment plant and section within your permitted scope."
            elif not context["table_row_count"]:
                empty_message = "No shift requirements are configured for this scope — Configure active shift and section requirements to populate the roster."
            else:
                empty_message = ""
            return export_shift_assignments(
                list(week_lookup.values()),
                month_start.strftime("%B %Y"),
                export_format,
                scope_description=scope_description,
                total_assignments=total_assignments,
                table_row_count=context["table_row_count"],
                empty_message=empty_message,
            )
        response = render(request, self.template_name, context)
        response["Cache-Control"] = "no-store, no-cache, max-age=0, must-revalidate"
        return response

    @staticmethod
    def _query_url(request):
        def build(**updates):
            params = request.GET.copy()
            params.pop("export", None)
            for key, value in updates.items():
                if value in (None, ""):
                    params.pop(key, None)
                else:
                    params[key] = str(value)
            encoded = params.urlencode()
            return f"?{encoded}" if encoded else "?"

        return build

    @staticmethod
    def _bounded_int(value, minimum, maximum, fallback):
        try:
            result = int(value)
        except (TypeError, ValueError):
            return fallback
        return result if minimum <= result <= maximum else fallback
