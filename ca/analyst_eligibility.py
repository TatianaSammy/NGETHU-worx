"""Shared eligibility rules for analysts assigned to chemical analysis."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone


ANALYST_PERMISSION_CODENAMES = (
    "start_chemical_analysis",
    "record_chemical_result",
    "complete_receiving_checklist",
    "complete_chemical_analysis",
)


LABORATORY_SECTION_NAME = "Laboratory"


def laboratory_section_for_plant(treatment_plant_id):
    """Return this plant's active Laboratory section, never the requester section."""
    if not treatment_plant_id:
        return None

    from core.models import Section

    return (
        Section.objects.filter(
            treatment_plant_id=treatment_plant_id,
            name__iexact=LABORATORY_SECTION_NAME,
            is_active=True,
        )
        .order_by("pk")
        .first()
    )


def eligible_chemical_analysts(queryset=None, *, treatment_plant_id=None):
    """Return eligible Laboratory staff at the request's treatment plant."""
    User = get_user_model()
    queryset = queryset if queryset is not None else User.objects.all()
    queryset = queryset.filter(is_active=True)
    if treatment_plant_id:
        laboratory_section = laboratory_section_for_plant(treatment_plant_id)
        if laboratory_section is None:
            return queryset.none()
        queryset = queryset.filter(
            assigned_treatment_plant_id=treatment_plant_id,
            section_id=laboratory_section.pk,
        )

    for codename in ANALYST_PERMISSION_CODENAMES:
        permission_grant = User.objects.filter(pk=OuterRef("pk")).filter(
            Q(
                groups__permissions__content_type__app_label="ca",
                groups__permissions__codename=codename,
            )
            | Q(
                user_permissions__content_type__app_label="ca",
                user_permissions__codename=codename,
            )
        )
        queryset = queryset.filter(
            Q(is_superuser=True) | Exists(permission_grant)
        )

    if treatment_plant_id:
        # Preserve the plant policy: when configured, active committee members
        # are not also assigned to analyze that plant's chemical batches.
        from ca.models import (
            ChemicalInspectionCommitteeMember,
            ChemicalInspectionPlantNetwork,
        )

        policy = ChemicalInspectionPlantNetwork.objects.filter(
            treatment_plant_id=treatment_plant_id,
        ).first()
        if policy is None or policy.exclude_committee_from_analysis:
            committee_ids = ChemicalInspectionCommitteeMember.objects.filter(
                treatment_plant_id=treatment_plant_id,
                is_active=True,
            ).values_list("user_id", flat=True)
            queryset = queryset.exclude(pk__in=committee_ids)

    return queryset.distinct()


def current_laboratory_roster_context(*, treatment_plant_id, now=None):
    """Return the Laboratory section and the SC shift/date active at ``now``.

    SC stores an overnight shift on the date it starts. Keep that roster-date
    convention when resolving the active shift after midnight.
    """
    if not treatment_plant_id:
        return None, None, None

    laboratory_section = laboratory_section_for_plant(treatment_plant_id)
    if laboratory_section is None:
        return None, None, None

    from sc.services.shift_service import get_active_shift_for_plant

    local_now = now or timezone.now()
    if timezone.is_naive(local_now):
        local_now = timezone.make_aware(local_now)
    local_now = timezone.localtime(local_now)
    shift = get_active_shift_for_plant(
        treatment_plant_id,
        section_id=laboratory_section.pk,
        now=local_now,
    )
    if shift is None:
        return laboratory_section, None, None

    roster_date = local_now.date()
    if shift.extends_past_midnight and local_now.time() < shift.end_time:
        roster_date -= timedelta(days=1)

    return laboratory_section, shift, roster_date


def currently_rostered_chemical_analysts(
    queryset=None,
    *,
    treatment_plant_id,
    now=None,
):
    """Filter eligible Laboratory analysts to those rostered on the active SC shift.

    Absent and excused roster entries are not considered available for analysis;
    late arrivals remain eligible once they are recorded on the active shift.
    """
    User = get_user_model()
    queryset = queryset if queryset is not None else User.objects.all()
    queryset = eligible_chemical_analysts(
        queryset,
        treatment_plant_id=treatment_plant_id,
    )
    laboratory_section, shift, roster_date = current_laboratory_roster_context(
        treatment_plant_id=treatment_plant_id,
        now=now,
    )
    if laboratory_section is None or shift is None or roster_date is None:
        return queryset.none()

    from sc.models import AnnualLeave, INCHARGE_GROUPS, ShiftAssignment

    local_now = now or timezone.now()
    if timezone.is_naive(local_now):
        local_now = timezone.make_aware(local_now)
    local_now = timezone.localtime(local_now)

    unavailable_user_ids = AnnualLeave.objects.filter(
        treatment_plant_id=treatment_plant_id,
        status__in=AnnualLeave.EXEMPT_FROM_ROUTINE_STATUSES,
        start_date__lte=roster_date,
        end_date__gte=roster_date,
    ).values("staff_id")
    temporary_supervisor_ids = ShiftAssignment.objects.filter(
        shift_id=shift.pk,
        date=roster_date,
        is_deleted=False,
        temp_supervisor_id__isnull=False,
        temp_supervisor__is_active=True,
        temp_supervisor_start__lte=local_now,
        temp_supervisor_end__gt=local_now,
    ).values("temp_supervisor_id")
    rostered_user_ids = ShiftAssignment.objects.filter(
        shift_id=shift.pk,
        date=roster_date,
        is_deleted=False,
        shift__is_deleted=False,
        shift__treatment_plant_id=treatment_plant_id,
        staff__is_active=True,
        staff__assigned_treatment_plant_id=treatment_plant_id,
        staff__section_id=laboratory_section.pk,
        attendance_status__in=(
            ShiftAssignment.ATTENDANCE_PRESENT,
            ShiftAssignment.ATTENDANCE_LATE,
        ),
    ).exclude(
        staff_id__in=unavailable_user_ids,
    ).exclude(
        staff_id__in=temporary_supervisor_ids,
    ).values("staff_id")

    return queryset.exclude(
        groups__name__in=INCHARGE_GROUPS,
    ).filter(pk__in=rostered_user_ids).distinct()
