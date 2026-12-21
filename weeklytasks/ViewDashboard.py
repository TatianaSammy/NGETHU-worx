from __future__ import annotations

from calendar import monthrange
from collections import Counter
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, F, OuterRef, Q
from django.shortcuts import render
from django.utils import timezone
from django.views import View

from core.mixins import WanjalaMixin
from core.models import Section
from core.plant_section_scope import section_scope_q, user_plant_section
from sc.models import AnnualLeave, INCHARGE_GROUPS, Shift, ShiftAssignment
from t.models import TreatmentPlant
from .exports import export_weekly_tasks
from .models import (
    DailyTaskAssignment,
    DutyWeek,
    MonthlyDutySchedule,
    StandardWeeklyTask,
    WeeklyDutyTask,
)


class DashboardView(WanjalaMixin, View):
    template_name = "weeklytasks/dashboard.html"
    app_label = "weeklytasks"

    def handle_export(self, request):
        return self.get(request)

    def get(self, request):
        if response := self.process_request(request):
            return response
        self.check_idle_timeout()

        today = timezone.localdate()
        month = self._bounded_int(request.GET.get("month"), 1, 12, today.month)
        year = self._bounded_int(request.GET.get("year"), 2000, 2100, today.year)
        period_start = date(year, month, 1)
        period_end = date(year, month, monthrange(year, month)[1])
        previous_period = (period_start - timedelta(days=1)).replace(day=1)
        next_period = (period_end + timedelta(days=1)).replace(day=1)
        is_superuser = bool(request.user.is_superuser)
        user_plant_id, user_section_id = user_plant_section(request.user)

        plant_options = TreatmentPlant.objects.order_by("name") if is_superuser else TreatmentPlant.objects.filter(pk=user_plant_id) if user_plant_id else TreatmentPlant.objects.none()
        selected_plant = None
        invalid_plant = False
        if is_superuser:
            requested_plant = (request.GET.get("plant") or "").strip()
            if requested_plant and requested_plant.isdecimal():
                selected_plant = TreatmentPlant.objects.filter(pk=int(requested_plant)).first()
                invalid_plant = selected_plant is None
            elif requested_plant:
                invalid_plant = True
        else:
            selected_plant = TreatmentPlant.objects.filter(pk=user_plant_id).first() if user_plant_id else None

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

        section_filter = (request.GET.get("filter_section") or "").strip()
        selected_filter_section = None
        invalid_section = False
        if is_superuser:
            if section_filter and section_filter.isdecimal():
                selected_filter_section = sections.filter(pk=int(section_filter)).first()
                invalid_section = selected_filter_section is None
            elif section_filter:
                invalid_section = True
        elif user_section_id:
            selected_filter_section = sections.filter(pk=user_section_id).first()

        scope_issue = ""
        if not is_superuser and not user_plant_id:
            scope_issue = "plant"
        elif not is_superuser and user_plant_id and not selected_plant:
            scope_issue = "plant"
        elif not is_superuser and not user_section_id:
            scope_issue = "section"
        elif invalid_plant:
            scope_issue = "invalid_plant"
        elif invalid_section:
            scope_issue = "invalid_section"
        elif not is_superuser and user_section_id and not selected_filter_section:
            scope_issue = "section"

        if is_superuser and not (invalid_plant or invalid_section):
            from weeklytasks.services.duty_week_sync import sync_period_from_shift_control

            sync_period_from_shift_control(
                month,
                year,
                plant_id=selected_plant.pk if selected_plant else None,
                section_id=selected_filter_section.pk if selected_filter_section else None,
            )
        elif not is_superuser and user_plant_id and user_section_id and not scope_issue:
            from weeklytasks.services.duty_week_sync import sync_period_from_shift_control

            sync_period_from_shift_control(
                month,
                year,
                plant_id=user_plant_id,
                section_id=user_section_id,
            )

        schedules = MonthlyDutySchedule.objects.select_related("treatment_plant", "section", "created_by")
        weekly_tasks = WeeklyDutyTask.objects.select_related(
            "week", "week__schedule", "week__schedule__treatment_plant", "week__schedule__section",
            "task_template", "section", "treatment_plant",
        )
        assignments = DailyTaskAssignment.objects.select_related(
            "task", "task__week", "task__week__schedule", "task__task_template", "user", "user__section", "shift",
        )
        now = timezone.now()
        assignments = assignments.exclude(
            user__groups__name__in=INCHARGE_GROUPS,
        ).exclude(
            user__annual_leave_records__status__in=AnnualLeave.EXEMPT_FROM_ROUTINE_STATUSES,
            user__annual_leave_records__start_date__lte=F("date"),
            user__annual_leave_records__end_date__gte=F("date"),
        ).annotate(
            _is_active_temp_supervisor=Exists(
                ShiftAssignment.objects.filter(
                    temp_supervisor_id=OuterRef("user_id"),
                    date=OuterRef("date"),
                    is_deleted=False,
                    temp_supervisor_start__lte=now,
                    temp_supervisor_end__gt=now,
                )
            )
        ).filter(_is_active_temp_supervisor=False).distinct()
        if invalid_plant or invalid_section or scope_issue:
            schedules = schedules.none()
            weekly_tasks = weekly_tasks.none()
            assignments = assignments.none()
        else:
            if selected_plant:
                schedules = schedules.filter(treatment_plant=selected_plant)
                weekly_tasks = weekly_tasks.filter(treatment_plant=selected_plant)
                assignments = assignments.filter(task__treatment_plant=selected_plant)
            elif not is_superuser:
                schedules = schedules.none()
                weekly_tasks = weekly_tasks.none()
                assignments = assignments.none()

            if selected_filter_section:
                schedules = schedules.filter(section=selected_filter_section)
                weekly_tasks = weekly_tasks.filter(section=selected_filter_section)
                assignments = assignments.filter(task__section=selected_filter_section)
            elif not is_superuser and user_section_id:
                schedules = schedules.filter(section_id=user_section_id)
                weekly_tasks = weekly_tasks.filter(section_id=user_section_id)
                assignments = assignments.filter(
                    task__section_id=user_section_id,
                    user__assigned_treatment_plant_id=user_plant_id,
                    user__section_id=user_section_id,
                )

        shift_options = Shift.objects.filter(
            is_deleted=False,
            section_requirements__section__is_active=True,
        ).filter(section_scope_q(
            "section_requirements__section__treatment_plant_id",
            F("treatment_plant_id"),
        )).select_related("treatment_plant").distinct().order_by(
            "treatment_plant__name", "start_time", "name"
        )
        if selected_plant:
            shift_options = shift_options.filter(treatment_plant_id=selected_plant.pk)
        elif not is_superuser:
            shift_options = shift_options.none()
        if selected_filter_section:
            shift_options = shift_options.filter(section_requirements__section=selected_filter_section).distinct()
        elif not is_superuser and user_section_id:
            shift_options = shift_options.filter(section_requirements__section_id=user_section_id).distinct()

        selected_shift = (request.GET.get("shift") or "").strip()
        if selected_shift == "none":
            assignments = assignments.filter(shift__isnull=True)
        elif selected_shift:
            if selected_shift.isdecimal() and shift_options.filter(pk=selected_shift).exists():
                assignments = assignments.filter(shift_id=selected_shift)
            else:
                assignments = assignments.none()

        month_schedules = schedules.filter(month=month, year=year)
        month_tasks_qs = weekly_tasks.filter(week__schedule__in=month_schedules)
        month_tasks = list(month_tasks_qs.order_by(
            "week__start_date", "treatment_plant__name", "task_template__code", "section__name"
        ))
        month_assignments = assignments.filter(
            date__range=(period_start, period_end),
            task__week__schedule__in=month_schedules,
        ).order_by("date", "shift__start_time", "user__last_name", "user__first_name")
        monthly_assignment_rows = list(month_assignments)
        weekly_assignment_rows = []
        seen_weekly_owners = set()
        for assignment in monthly_assignment_rows:
            owner_key = (assignment.task_id, assignment.user_id)
            if owner_key in seen_weekly_owners:
                continue
            seen_weekly_owners.add(owner_key)
            weekly_assignment_rows.append(assignment)

        week_records = list(
            DutyWeek.objects.filter(schedule__in=month_schedules)
            .select_related("schedule", "schedule__treatment_plant", "schedule__section")
            .order_by("start_date", "schedule__treatment_plant__name", "schedule__section__name")
        )

        active_templates = list(StandardWeeklyTask.objects.filter(is_active=True).order_by("code", "name"))
        new_tasks = []
        existing_task_keys = set(WeeklyDutyTask.objects.filter(
            week__schedule__in=month_schedules
        ).values_list("week_id", "task_template_id", "treatment_plant_id", "section_id"))
        for week in week_records:
            for tmpl in active_templates:
                task_key = (week.pk, tmpl.pk, week.schedule.treatment_plant_id, week.schedule.section_id)
                if task_key not in existing_task_keys:
                    new_tasks.append(WeeklyDutyTask(
                        week=week,
                        task_template=tmpl,
                        treatment_plant=week.schedule.treatment_plant,
                        section=week.schedule.section,
                    ))
                    existing_task_keys.add(task_key)
        if new_tasks:
            WeeklyDutyTask.objects.bulk_create(new_tasks, ignore_conflicts=True)
            month_tasks = list(weekly_tasks.filter(week__schedule__in=month_schedules).order_by(
                "week__start_date", "treatment_plant__name", "task_template__code", "section__name"
            ))

        row_groups = {}
        for week in week_records:
            key = (week.schedule.treatment_plant_id, week.start_date, week.end_date)
            row = row_groups.setdefault(key, {
                "plant": week.schedule.treatment_plant,
                "start_date": week.start_date,
                "end_date": week.end_date,
                "sections": set(),
            })
            row["sections"].add(week.schedule.section.name)

        plan_cells = {}
        task_to_cell = {}
        task_records_by_id = {}
        for task in month_tasks:
            key = (
                task.treatment_plant_id,
                task.week.start_date,
                task.week.end_date,
                task.task_template_id,
            )
            cell = plan_cells.setdefault(key, {
                "task_ids": set(),
                "staffed_task_ids": set(),
                "planned_sections": set(),
                "people": {},
                "task_records": [],
                "assignment_count": 0,
            })
            cell["task_ids"].add(task.pk)
            cell["planned_sections"].add(task.section.name)
            task_record = {
                "id": task.pk,
                "section_id": task.section_id,
                "section_name": task.section.name,
                "start_date": task.start_date,
                "end_date": task.end_date,
                "assignments": [],
            }
            cell["task_records"].append(task_record)
            task_records_by_id[task.pk] = task_record
            task_to_cell[task.pk] = cell

        for assignment in weekly_assignment_rows:
            cell = task_to_cell.get(assignment.task_id)
            if not cell:
                continue
            cell["staffed_task_ids"].add(assignment.task_id)
            cell["assignment_count"] += 1
            task_records_by_id[assignment.task_id]["assignments"].append({
                "id": assignment.pk,
                "user_id": assignment.user_id,
                "name": assignment.user.get_full_name() or assignment.user.get_username(),
                "shift_id": assignment.shift_id,
                "shift_name": assignment.shift.name if assignment.shift else "",
            })
            person = cell["people"].setdefault(
                assignment.user_id,
                {"name": assignment.user.get_full_name() or assignment.user.get_username(), "count": 0},
            )
            person["count"] += 1

        task_columns = list(
            StandardWeeklyTask.objects.filter(weekly_duty_tasks__week__schedule__in=month_schedules)
            .distinct().order_by("code", "name")
        )
        if not task_columns:
            task_columns = list(
                StandardWeeklyTask.objects.filter(is_active=True).order_by("code", "name")
            )
        matrix_rows = []
        for key, row in sorted(
            row_groups.items(),
            key=lambda item: (item[1]["start_date"], item[1]["plant"].name.casefold()),
        ):
            plant_id, week_start, week_end = key
            cells = []
            for template in task_columns:
                summary = plan_cells.get((plant_id, week_start, week_end, template.pk))
                if summary is None:
                    cells.append({"template": template, "status": "not-planned", "people": [], "plan_count": 0, "staffed_count": 0})
                    continue
                planned_count = len(summary["task_ids"])
                staffed_count = len(summary["staffed_task_ids"])
                if staffed_count == planned_count:
                    status = "staffed"
                elif staffed_count:
                    status = "partial"
                else:
                    status = "unassigned"
                cells.append({
                    "template": template,
                    "status": status,
                    "people": sorted(summary["people"].values(), key=lambda item: item["name"].casefold()),
                    "assignment_count": summary["assignment_count"],
                    "plan_count": planned_count,
                    "staffed_count": staffed_count,
                    "planned_sections": sorted(summary["planned_sections"], key=str.casefold),
                    "task_records": sorted(summary["task_records"], key=lambda item: (item["section_name"].casefold(), item["id"])),
                })
            row["sections"] = sorted(row["sections"], key=str.casefold)
            row["planned_task_count"] = sum(cell["plan_count"] for cell in cells)
            row["staffed_task_count"] = sum(cell["staffed_count"] for cell in cells)
            row["assignment_count"] = sum(cell.get("assignment_count", 0) for cell in cells)
            row["readiness"] = round(row["staffed_task_count"] * 100 / row["planned_task_count"]) if row["planned_task_count"] else 0
            row["cells"] = cells
            matrix_rows.append(row)

        task_ids_with_assignments = {
            assignment.task_id for assignment in month_assignments
        }
        total_task_plans = len(month_tasks)
        staffed_task_plans = len(task_ids_with_assignments)
        unstaffed_count = max(0, total_task_plans - staffed_task_plans)

        unstaffed_qs = month_tasks_qs.annotate(
            assignment_count=Count(
                "daily_assignments",
                filter=Q(daily_assignments__date__range=(period_start, period_end)),
            )
        ).filter(assignment_count=0)
        unstaffed_tasks = list(unstaffed_qs.order_by(
            "week__start_date", "section__name", "task_template__name"
        )[:25])

        no_shift_count = sum(1 for assignment in weekly_assignment_rows if not assignment.shift_id)
        shift_distribution = Counter(assignment.shift.name if assignment.shift else "Shift not set" for assignment in weekly_assignment_rows)
        shift_labels = sorted(shift_distribution)
        shift_values = [shift_distribution[label] for label in shift_labels]

        assignment_by_week = Counter(assignment.task.week.start_date for assignment in weekly_assignment_rows)
        trend = [
            {"label": f"Week of {week.start_date:%d %b}", "date": week.start_date.isoformat(), "count": assignment_by_week[week.start_date]}
            for week in week_records
        ]

        section_task_counts = {
            row["section_id"]: row
            for row in month_tasks_qs.values("section_id", "section__name").annotate(
                tasks=Count("pk", distinct=True),
                staffed=Count(
                    "pk",
                    filter=Q(daily_assignments__date__range=(period_start, period_end)),
                    distinct=True,
                ),
            )
        }
        section_assignment_counts = Counter(assignment.task.section_id for assignment in weekly_assignment_rows)
        section_rows = []
        for section_id, row in section_task_counts.items():
            task_count = row["tasks"]
            staffed = row["staffed"]
            section_rows.append({
                "name": row["section__name"],
                "tasks": task_count,
                "assignments": section_assignment_counts.get(section_id, 0),
                "tasks_with_assignees": staffed,
                "coverage": round(staffed * 100 / task_count) if task_count else 0,
            })
        section_rows.sort(key=lambda row: row["name"] or "")

        recent_schedules = month_schedules.annotate(week_count=Count("weeks", distinct=True)).order_by(
            "treatment_plant__name", "section__name"
        )[:50]
        schedule_notes = list(
            month_schedules.exclude(notes="").values(
                "treatment_plant__name", "section__name", "notes"
            ).order_by("treatment_plant__name", "section__name")[:30]
        )
        weeks = DutyWeek.objects.filter(schedule__in=month_schedules).select_related(
            "schedule", "schedule__section", "schedule__treatment_plant"
        ).annotate(
            task_count=Count("weekly_tasks", distinct=True),
            daily_assignment_count=Count("weekly_tasks__daily_assignments", distinct=True),
        ).order_by("start_date", "schedule__treatment_plant__name", "schedule__section__name")[:100]
        current_tasks = month_tasks_qs.annotate(
            assignment_count=Count(
                "daily_assignments",
                filter=Q(daily_assignments__date__range=(period_start, period_end)),
            )
        ).order_by("week__start_date", "section__name", "task_template__name")[:100]
        missing_shift_assignments = [assignment for assignment in weekly_assignment_rows if not assignment.shift_id][:30]
        weekly_assignment_table_rows = weekly_assignment_rows[:100]

        User = get_user_model()
        incharge_user = None
        if selected_filter_section:
            incharge_user = User.objects.filter(
                section_id=selected_filter_section.pk,
                is_active=True,
                groups__name__in=INCHARGE_GROUPS,
            ).order_by("last_name", "first_name", "username").first()

        search_query = (request.GET.get("q") or "").strip()
        task_status_filter = (request.GET.get("task_status") or "all").strip()
        if task_status_filter not in {"all", "staffed", "partial", "open"}:
            task_status_filter = "all"

        nav_items = [
            {"id": "overview", "label": "Monthly overview", "icon": "gauge-high"},
            {"id": "schedules", "label": "Monthly schedules", "icon": "calendar-days"},
            {"id": "weeks", "label": "Duty weeks", "icon": "calendar-week"},
            {"id": "weekly-plans", "label": "Weekly duty tasks", "icon": "list-check"},
            {"id": "weekly-assignments", "label": "Weekly assignments", "icon": "user-clock"},
            {"id": "section-load", "label": "Section workload", "icon": "layer-group"},
            {"id": "shift-load", "label": "Shift distribution", "icon": "clock"},
            {"id": "task-library", "label": "Task library", "icon": "book-open"},
        ]

        total_assignments = len(weekly_assignment_rows)
        staffed_percent = round(staffed_task_plans * 100 / total_task_plans) if total_task_plans else 0

        export_format = (request.GET.get("export") or "").strip().lower()
        if export_format in {"csv", "xlsx", "pdf", "docx"}:
            if selected_plant:
                scope_label = selected_plant.name
            elif show_plant_selector:
                scope_label = "All treatment plants"
            else:
                scope_label = "Plant assignment unavailable"
            if selected_filter_section:
                scope_label = f"{scope_label} · {selected_filter_section.name}"

            if scope_issue == "plant":
                empty_message = "No treatment plant is assigned to your account — Ask an administrator to set your plant assignment."
            elif scope_issue == "section":
                empty_message = "No matching section is available — Choose or request an active section configured for routine work in this plant."
            elif scope_issue == "invalid_plant":
                empty_message = "The selected treatment plant is unavailable — Choose a treatment plant from your permitted options."
            elif scope_issue == "invalid_section":
                empty_message = "The selected section is unavailable — Choose an active section configured for the selected plant."
            elif not matrix_rows:
                empty_message = "No weeks"
            else:
                empty_message = ""

            return export_weekly_tasks(
                matrix_rows,
                task_columns,
                period_start.strftime("%B %Y"),
                export_format,
                scope_label=scope_label,
                total_task_plans=total_task_plans,
                weekly_assignment_count=total_assignments,
                search_query=search_query,
                task_status_filter=task_status_filter,
                scope_issue=bool(scope_issue),
                empty_message=empty_message,
            )

        query_url = self._query_url(request)
        export_urls = {fmt: query_url(export=fmt) for fmt in ("csv", "xlsx", "pdf", "docx")}

        return render(request, self.template_name, {
            "app": {"name": "Weekly Tasks", "label": "Weekly Tasks"},
            "plant_options": plant_options,
            "selected_plant": selected_plant,
            "show_plant_selector": is_superuser,
            "sections": sections,
            "selected_filter_section": selected_filter_section,
            "incharge_user": incharge_user,
            "shift_options": shift_options,
            "selected_shift": selected_shift,
            "scope_issue": scope_issue,
            "search_query": search_query,
            "task_status_filter": task_status_filter,
            "selected_section": request.GET.get("section", "overview"),
            "can_add_task_assignments": request.user.is_superuser or request.user.has_perm("weeklytasks.add_dailytaskassignment"),
            "can_edit_task_assignments": request.user.is_superuser or request.user.has_perm("weeklytasks.change_dailytaskassignment"),
            "today": today,
            "month": month,
            "year": year,
            "period_start": period_start,
            "period_end": period_end,
            "month_label": period_start.strftime("%B %Y"),
            "month_choices": [(value, date(year, value, 1).strftime("%B")) for value in range(1, 13)],
            "year_choices": range(max(2000, year - 3), min(2100, year + 3) + 1),
            "previous_period_url": query_url(month=previous_period.month, year=previous_period.year),
            "next_period_url": query_url(month=next_period.month, year=next_period.year),
            "export_urls": export_urls,
            "week_label": f"{period_start:%d %b} – {period_end:%d %b %Y}",
            "nav_items": nav_items,
            "task_columns": task_columns,
            "matrix_rows": matrix_rows,
            "matrix_week_count": len(matrix_rows),
            "staffed_task_plans": staffed_task_plans,
            "total_task_plans": total_task_plans,
            "unstaffed_count": unstaffed_count,
            "staffed_percent": staffed_percent,
            "kpis": [
                {"label": "Scheduled weeks", "value": len(matrix_rows), "detail": "Plant-level week windows", "icon": "calendar-week", "tone": "cyan", "target": "overview"},
                {"label": "Routine task plans", "value": total_task_plans, "detail": f"{len(task_columns)} task types in {period_start:%B}", "icon": "list-check", "tone": "blue", "target": "weekly-plans"},
                {"label": "Staffed task plans", "value": f"{staffed_task_plans}/{total_task_plans}", "detail": f"{staffed_percent}% of planned work has an assignee", "icon": "user-check", "tone": "green", "target": "weekly-plans"},
                {"label": "Needs assignment", "value": unstaffed_count, "detail": "Task plans with no assigned staff", "icon": "user-slash", "tone": "amber", "target": "weekly-plans"},
                {"label": "Weekly assignees", "value": total_assignments, "detail": "Task owners in selected month", "icon": "users", "tone": "violet", "target": "weekly-plans"},
                {"label": "Shift gaps", "value": no_shift_count, "detail": "Assignments missing a shift", "icon": "clock", "tone": "rose", "target": "shift-gaps"},
            ],
            "recent_schedules": recent_schedules,
            "schedule_notes": schedule_notes,
            "weeks": weeks,
            "current_tasks": current_tasks,
            "unstaffed_tasks": unstaffed_tasks,
            "missing_shift_assignments": missing_shift_assignments,
            "weekly_assignment_rows": weekly_assignment_table_rows,
            "section_rows": section_rows,
            "trend": trend,
            "shift_chart": {"labels": shift_labels, "values": shift_values},
            "week_start": period_start,
            "week_end": period_end,
            "horizon_end": period_end,
            "template_rows": StandardWeeklyTask.objects.filter(is_active=True).order_by("code", "name")[:30],
            "weekly_task_count": total_task_plans,
            "weekly_assignment_count": total_assignments,
            "section_count": sections.count(),
        })

    @staticmethod
    def _bounded_int(value, minimum, maximum, fallback):
        try:
            result = int(value)
        except (TypeError, ValueError):
            return fallback
        return result if minimum <= result <= maximum else fallback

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
    def _period_url(period, selected_plant):
        query = f"month={period.month}&year={period.year}"
        if selected_plant:
            query += f"&plant={selected_plant.pk}"
        return f"?{query}#overview"
