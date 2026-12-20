"""Queries for the current owner(s) of the weekly chemical-analysis duty."""

from django.db.models import F
from django.utils import timezone


WATER_TREATMENT_CHEMICAL_ANALYSIS = "Water Treatment Chemical Analysis"


def current_chemical_analysis_task_assignments(
    *,
    treatment_plant_id,
    section_id=None,
    now=None,
    task=None,
):
    """Return weekly task owners who are rostered on the active SC shift."""
    from weeklytasks.models import DailyTaskAssignment, WeeklyDutyTask
    from ca.analyst_eligibility import (
        current_laboratory_roster_context,
        currently_rostered_chemical_analysts,
    )

    if section_id is None:
        from ca.analyst_eligibility import laboratory_section_for_plant

        laboratory_section = laboratory_section_for_plant(treatment_plant_id)
        if laboratory_section is None:
            return DailyTaskAssignment.objects.none()
        section_id = laboratory_section.pk

    now = now or timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now)
    now = timezone.localtime(now)
    laboratory_section, active_shift, roster_date = current_laboratory_roster_context(
        treatment_plant_id=treatment_plant_id,
        now=now,
    )
    if (
        laboratory_section is None
        or laboratory_section.pk != section_id
        or active_shift is None
        or roster_date is None
    ):
        return DailyTaskAssignment.objects.none()

    tasks = WeeklyDutyTask.objects.filter(
        task_template__name__iexact=WATER_TREATMENT_CHEMICAL_ANALYSIS,
        task_template__is_active=True,
        treatment_plant_id=treatment_plant_id,
        section_id=section_id,
        week__start_date__lte=roster_date,
        week__end_date__gte=roster_date,
        week__schedule__treatment_plant_id=F("treatment_plant_id"),
        week__schedule__section_id=F("section_id"),
        section__is_active=True,
    )
    if task is not None:
        tasks = tasks.filter(pk=getattr(task, "pk", task))

    on_shift_user_ids = currently_rostered_chemical_analysts(
        treatment_plant_id=treatment_plant_id,
        now=now,
    ).values("pk")

    assignments = DailyTaskAssignment.objects.filter(
        task__in=tasks,
        date__gte=F("task__week__start_date"),
        date__lte=F("task__week__end_date"),
        user_id__in=on_shift_user_ids,
        user__is_active=True,
        user__assigned_treatment_plant_id=treatment_plant_id,
        user__section_id=F("task__section_id"),
    )

    # DailyTaskAssignment.shift is only the roster shift attached to the
    # assignment's anchor date. Weekly task ownership spans the whole week;
    # current SC availability is independently verified above, so requiring
    # the anchor shift to equal today's active shift can wrongly reject a
    # valid weekly owner whose shifts rotate during the week.

    return assignments.select_related(
        "task",
        "task__week",
        "task__task_template",
        "user",
        "shift",
    ).distinct().order_by(
        "user__last_name",
        "user__first_name",
        "user__username",
        "pk",
    )
