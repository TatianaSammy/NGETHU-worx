from __future__ import annotations

from django.utils import timezone

from .models import WeeklyDutyTask
from .services.chemical_analysis import (
    WATER_TREATMENT_CHEMICAL_ANALYSIS,
    current_chemical_analysis_task_assignments,
)


def water_treatment_chemical_analysis_context(request):
    context = {
        "water_treatment_chemical_analysis": None,
        "water_treatment_chemical_analysis_task": None,
        "water_treatment_chemical_analysis_analysts": [],
    }

    user = getattr(request, "user", None)

    if not user or not user.is_authenticated:
        return context

    treatment_plant_id = getattr(
        user,
        "assigned_treatment_plant_id",
        None,
    )
    if not treatment_plant_id:
        return context

    from ca.analyst_eligibility import current_laboratory_roster_context

    now = timezone.localtime()
    laboratory_section, active_shift, roster_date = current_laboratory_roster_context(
        treatment_plant_id=treatment_plant_id,
        now=now,
    )
    if laboratory_section is None or active_shift is None or roster_date is None:
        return context
    section_id = laboratory_section.pk

    from django.core.cache import cache

    current_date = roster_date

    cache_key = f"wt_chem_analysis:{user.id}:{current_date}:{active_shift.pk}:{now.hour}"
    cached_result = cache.get(cache_key)
    if cached_result is not None:
        return cached_result

    task = (
        WeeklyDutyTask.objects
        .select_related(
            "week",
            "week__schedule",
            "task_template",
            "treatment_plant",
            "section",
        )
        .filter(
            task_template__name__iexact=WATER_TREATMENT_CHEMICAL_ANALYSIS,
            task_template__is_active=True,
            treatment_plant_id=treatment_plant_id,
            section_id=section_id,
            week__start_date__lte=current_date,
            week__end_date__gte=current_date,
            week__schedule__treatment_plant_id=treatment_plant_id,
            week__schedule__section_id=section_id,
            section__is_active=True,
        )
        .order_by(
            "-week__start_date",
            "-created_at",
        )
        .first()
    )

    if not task:
        cache.set(cache_key, context, 60)
        return context

    assignments = current_chemical_analysis_task_assignments(
        treatment_plant_id=treatment_plant_id,
        section_id=section_id,
        now=now,
        task=task,
    )
    from ca.analyst_eligibility import eligible_chemical_analysts

    eligible_user_ids = eligible_chemical_analysts(
        treatment_plant_id=treatment_plant_id,
    ).values("pk")
    assignments = assignments.filter(user_id__in=eligible_user_ids)
    analysts = [assignment.user for assignment in assignments]

    context["water_treatment_chemical_analysis"] = {
        "task": task,
        "analysts": analysts,
        "analyst_count": len(analysts),
        "active": bool(analysts),
    }

    context["water_treatment_chemical_analysis_task"] = task
    context["water_treatment_chemical_analysis_analysts"] = analysts

    cache.set(cache_key, context, 60)
    return context
