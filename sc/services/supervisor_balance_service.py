from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.plant_section_scope import section_scope_q
from sc.models import (
    AnnualLeave,
    MonthlyDutyRoster,
    Shift,
    ShiftAssignment,
    ShiftSectionRequirement,
    ShiftSupervisor,
    WeeklyShiftTeam,
    _has_valid_shift_assignment_for_week,
    is_user_incharge,
)
from accounts.models import CustomUser


def _resolve_section_supervisor_pool(treatment_plant_id: int, section_id: int) -> Tuple[List[CustomUser], List[CustomUser], bool]:
    """
    Returns (primary_pool_users, all_section_users, has_explicit_pool).
    Standing ShiftSupervisor designations are shift-agnostic across the section.
    When no standing pool rows exist, every active non-incharge user in the
    section is dynamically eligible to supervise any shift.
    """
    all_section_users = [
        user
        for user in CustomUser.objects.filter(
            assigned_treatment_plant_id=treatment_plant_id,
            section_id=section_id,
            is_active=True,
        ).order_by("first_name", "last_name", "username")
        if not is_user_incharge(user, section_id=section_id)
    ]

    pool_designations = list(
        ShiftSupervisor.objects.filter(
            treatment_plant_id=treatment_plant_id,
            section_id=section_id,
            is_active=True,
            user__is_active=True,
        )
        .select_related("user")
        .order_by("user__first_name", "user__last_name", "user__username")
    )
    seen_ids = set()
    explicit_pool = []
    for des in pool_designations:
        if des.user_id in seen_ids:
            continue
        if is_user_incharge(des.user, section_id=section_id):
            continue
        seen_ids.add(des.user_id)
        explicit_pool.append(des.user)

    if explicit_pool:
        return explicit_pool, all_section_users, True
    return all_section_users, all_section_users, False


def get_supervisor_workload_summary(
    treatment_plant_id: int,
    section_id: int,
    year: int,
    month: int,
) -> Dict[str, Any]:
    """
    Returns current supervisory workload distribution across all eligible
    section supervisors for the specified plant, section, and month.
    """
    pool_users, _all_section_users, _has_explicit = _resolve_section_supervisor_pool(
        treatment_plant_id, section_id
    )
    roster_weeks = MonthlyDutyRoster.get_weeks_in_month(year, month)
    shifts = list(
        Shift.objects.filter(
            treatment_plant_id=treatment_plant_id,
            is_deleted=False,
            section_requirements__section_id=section_id,
            section_requirements__section__is_active=True,
        )
        .distinct()
        .order_by("start_time", "name")
    )

    if not roster_weeks or not shifts:
        return {
            "total_supervisors": len(pool_users),
            "total_slots": 0,
            "assigned_slots": 0,
            "supervisors": [],
            "fairness_spread": 0,
        }

    total_slots = len(roster_weeks) * len(shifts)
    month_start = date(year, month, 1)
    if month == 12:
        month_end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        month_end = date(year, month + 1, 1) - timedelta(days=1)

    weekly_designations = list(
        WeeklyShiftTeam.objects.filter(
            duty_roster__treatment_plant_id=treatment_plant_id,
            section_id=section_id,
            week_start__range=(month_start, month_end),
            supervisor__isnull=False,
        ).select_related("supervisor", "shift")
    )

    workload_by_user = {u.pk: [] for u in pool_users}
    for des in weekly_designations:
        workload_by_user.setdefault(des.supervisor_id, []).append({
            "shift_id": des.shift_id,
            "shift_name": des.shift.name if des.shift else "Unknown",
            "week_start": des.week_start.isoformat(),
            "week_end": des.week_end.isoformat(),
        })

    tracked_users = {u.pk: u for u in pool_users}
    for des in weekly_designations:
        if des.supervisor_id not in tracked_users and des.supervisor:
            tracked_users[des.supervisor_id] = des.supervisor

    summary_list = []
    for u in tracked_users.values():
        assigned = workload_by_user.get(u.pk, [])
        summary_list.append({
            "user_id": u.pk,
            "username": u.username,
            "full_name": u.get_full_name() or u.username,
            "standing_shift": None,
            "weeks_count": len(assigned),
            "assignments": assigned,
        })

    counts = [len(workload_by_user.get(u.pk, [])) for u in pool_users]
    fairness_spread = (max(counts) - min(counts)) if counts else 0

    return {
        "total_supervisors": len(pool_users),
        "total_slots": total_slots,
        "assigned_slots": len(weekly_designations),
        "supervisors": summary_list,
        "fairness_spread": fairness_spread,
    }


def _ensure_candidate_has_shift_assignment(
    user: CustomUser,
    shift: Shift,
    section_id: int,
    treatment_plant_id: int,
    week_start: date,
    week_end: date,
    actor_user: Optional[CustomUser] = None,
) -> bool:
    """
    Ensures the supervisor candidate has an active, non-conflicting ShiftAssignment
    on the designated shift during the given roster week, and aligns any existing
    assignments of this user during this week to the designated shift.
    """
    # Fast path: user is already cleanly assigned to this shift during the week
    other_assignments = list(
        ShiftAssignment.objects.filter(
            staff_id=user.pk,
            staff__section_id=section_id,
            date__range=(week_start, week_end),
            is_deleted=False,
        ).exclude(shift_id=shift.pk)
    )
    if not other_assignments and _has_valid_shift_assignment_for_week(
        user_id=user.pk,
        shift_id=shift.pk,
        section_id=section_id,
        week_start=week_start,
        week_end=week_end,
    ):
        return True

    # 1. Align any assignments this user has in this week that are on other shifts to this shift
    for other_asg in other_assignments:
        day_type = (
            ShiftAssignment.DAYTYPE_WEEKEND
            if other_asg.date.weekday() >= 5
            else ShiftAssignment.DAYTYPE_WEEKDAY
        )
        try:
            other_asg._weekly_team_change_allowed = True
            other_asg.move_assignment(
                target_shift=shift,
                target_date=other_asg.date,
                day_type=day_type,
                moved_by=actor_user or user,
                remarks=f"Dynamically aligned to supervised {shift.name}.",
            )
        except ValidationError:
            # A designation cannot bypass roster section capacity or eligibility rules.
            continue
        finally:
            if hasattr(other_asg, "_weekly_team_change_allowed"):
                del other_asg._weekly_team_change_allowed

    # A weekly supervisor must belong to every category crew in the week.
    week_dates = []
    current_date = week_start
    while current_date <= week_end:
        week_dates.append(current_date)
        current_date += timedelta(days=1)
    holiday_dates = set(ShiftAssignment.objects.filter(
        shift__treatment_plant_id=treatment_plant_id,
        staff__section_id=section_id,
        date__range=(week_start, week_end),
        day_type=ShiftAssignment.DAYTYPE_HOLIDAY,
        is_deleted=False,
    ).values_list("date", flat=True))
    assignment_dates = week_dates
    existing_target_rows = list(ShiftAssignment.objects.filter(
        staff_id=user.pk,
        shift_id=shift.pk,
        staff__section_id=section_id,
        date__range=(week_start, week_end),
        is_deleted=False,
    ))
    existing_by_date = {assignment.date: assignment for assignment in existing_target_rows}
    if all(day in existing_by_date for day in assignment_dates):
        return True

    duty_roster = MonthlyDutyRoster.objects.filter(
        treatment_plant_id=treatment_plant_id,
        year=week_start.year,
        month=week_start.month,
    ).first()

    if duty_roster is None:
        duty_roster, _created = MonthlyDutyRoster.objects.get_or_create(
            treatment_plant_id=treatment_plant_id,
            year=week_start.year,
            month=week_start.month,
        )

    if all(
        shift.can_accept_assignment(
            section_id,
            day,
            day_type=(
                ShiftAssignment.DAYTYPE_WEEKEND
                if day.weekday() >= 5
                else ShiftAssignment.DAYTYPE_HOLIDAY
                if day in holiday_dates
                else ShiftAssignment.DAYTYPE_WEEKDAY
            ),
            exclude_assignment_id=existing_by_date[day].pk if day in existing_by_date else None,
        )[0]
        and shift.is_staff_eligible(
            user,
            day,
            section=section_id,
            exclude_assignment_id=existing_by_date[day].pk if day in existing_by_date else None,
        )[0]
        for day in assignment_dates
    ):
        try:
            with transaction.atomic():
                weekly_team, _created = WeeklyShiftTeam.get_for_date(
                    duty_roster=duty_roster,
                    shift=shift,
                    section=user.section,
                    target_date=week_start,
                    create=True,
                )
                existing_team_ids = set(weekly_team.members.values_list("pk", flat=True))
                existing_assignment_staff_ids = set(ShiftAssignment.objects.filter(
                    duty_roster=duty_roster,
                    shift=shift,
                    staff__section_id=section_id,
                    date__range=(week_start, week_end),
                    is_deleted=False,
                ).values_list("staff_id", flat=True))
                weekly_team.replace_staff_ids(
                    existing_team_ids | existing_assignment_staff_ids | {user.pk},
                    reconciled=False,
                )
                for day in assignment_dates:
                    if day in existing_by_date:
                        continue
                    day_type = (
                        ShiftAssignment.DAYTYPE_WEEKEND
                        if day.weekday() >= 5
                        else ShiftAssignment.DAYTYPE_HOLIDAY
                        if day in holiday_dates
                        else ShiftAssignment.DAYTYPE_WEEKDAY
                    )
                    ShiftAssignment.objects.create(
                        duty_roster=duty_roster,
                        shift=shift,
                        staff=user,
                        date=day,
                        day_type=day_type,
                        supervisor=user,
                    )
                weekly_team.refresh_reconciliation()
            return True
        except Exception:
            pass

    return False


def balance_supervisors_for_roster(
    treatment_plant_id: int,
    section_id: int,
    year: int,
    month: int,
    designated_by: Optional[CustomUser] = None,
    overwrite_existing: bool = False,
) -> Dict[str, Any]:
    """
    Dynamically balances supervisory workload among all available standing pool
    supervisors for a given treatment plant, section, and month.

    Rules & Invariants:
    1. Pool supervisors: all active standing ShiftSupervisor records (week_start is null).
    2. Rotation: distributes weekly supervision slots across all supervisors to equalize workload.
    3. Exclusions: respects AnnualLeave, non-overlapping weekly supervisor constraints (max 1 shift per week per user).
    4. Compliance: ensures each supervisor has a valid ShiftAssignment on that shift during that week.
    5. Propagates supervisor FK to all ShiftAssignments in that shift, section, and week.
    """
    roster_weeks = MonthlyDutyRoster.get_weeks_in_month(year, month)
    if not roster_weeks:
        return {
            "success": False,
            "message": f"No valid roster weeks found for {year}-{month:02d}.",
            "slots_assigned": 0,
        }

    shifts = list(
        Shift.objects.filter(
            treatment_plant_id=treatment_plant_id,
            is_deleted=False,
            section_requirements__section_id=section_id,
            section_requirements__section__is_active=True,
        )
        .distinct()
        .order_by("start_time", "name")
    )
    if not shifts:
        return {
            "success": False,
            "message": "No active shifts configured for this section.",
            "slots_assigned": 0,
        }

    primary_pool_users, all_section_users, has_explicit_pool = _resolve_section_supervisor_pool(
        treatment_plant_id, section_id
    )
    if not primary_pool_users and not all_section_users:
        return {
            "success": False,
            "message": "No active staff are assigned to this plant and section.",
            "slots_assigned": 0,
        }

    month_start = date(year, month, 1)
    if month == 12:
        month_end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        month_end = date(year, month + 1, 1) - timedelta(days=1)

    from core.models import Section
    section_obj = Section.objects.filter(pk=section_id).first()
    if not section_obj:
        return {
            "success": False,
            "message": "Section not found.",
            "slots_assigned": 0,
        }

    duty_roster, _created = MonthlyDutyRoster.objects.get_or_create(
        treatment_plant_id=treatment_plant_id,
        year=year,
        month=month,
    )

    with transaction.atomic():
        # Track weekly assignments already established
        existing_weekly = list(
            WeeklyShiftTeam.objects.filter(
                duty_roster__treatment_plant_id=treatment_plant_id,
                section_id=section_id,
                week_start__range=(month_start, month_end),
                supervisor__isnull=False,
            )
            .select_related("supervisor", "shift")
        )

        combined_users = list({u.pk: u for u in (primary_pool_users + all_section_users)}.values())
        workload_counter = {u.pk: 0 for u in combined_users}
        existing_by_shift_week = {}
        for des in existing_weekly:
            if overwrite_existing:
                des.supervisor = None
                des.supervisor_designated_by = None
                des.save(update_fields=("supervisor", "supervisor_designated_by"))
            else:
                existing_by_shift_week[(des.shift_id, des.week_start)] = des
                workload_counter[des.supervisor_id] = workload_counter.get(des.supervisor_id, 0) + 1

        assigned_count = 0
        primary_ids = {u.pk for u in primary_pool_users}

        for week_idx, (week_start, week_end) in enumerate(roster_weeks):
            # Rotate shift processing order by week so standing supervisors
            # without crew assignments yet never default to the same shift weekly.
            week_shifts = shifts[week_idx % len(shifts):] + shifts[:week_idx % len(shifts)]

            # Snapshot existing weekly shift memberships for this week so crew
            # rotations already built on the roster are preserved whenever possible.
            user_shifts_in_week: Dict[int, Set[int]] = {}
            for uid, sid in ShiftAssignment.objects.filter(
                staff_id__in=[u.pk for u in combined_users],
                staff__section_id=section_id,
                date__range=(week_start, week_end),
                is_deleted=False,
            ).values_list("staff_id", "shift_id"):
                user_shifts_in_week.setdefault(uid, set()).add(sid)

            # Track who is already supervising any shift in this specific week
            supervisors_in_week = set()
            for shift in week_shifts:
                existing_des = existing_by_shift_week.get((shift.id, week_start))
                if existing_des and existing_des.supervisor_id:
                    supervisors_in_week.add(existing_des.supervisor_id)

            for shift in week_shifts:
                if (shift.id, week_start) in existing_by_shift_week and not overwrite_existing:
                    continue

                # Score every active non-incharge user in the section dynamically:
                # 1. Keep existing crew intact: avoid pulling someone off another
                #    already-rostered shift in this same week.
                # 2. Explicit pool member first (when a standing pool is configured)
                # 3. Fewest supervisory weeks this month (workload fairness)
                # 4. Already assigned to this shift crew this week
                # 5. Deterministic round-robin tie-breaker across users & weeks
                eligible_candidates = []
                for sup_user in combined_users:
                    if sup_user.pk in supervisors_in_week:
                        continue

                    is_on_leave = AnnualLeave.objects.filter(
                        staff_id=sup_user.pk,
                        treatment_plant_id=treatment_plant_id,
                        status__in=AnnualLeave.UNAVAILABLE_STATUSES,
                        start_date__lte=week_end,
                        end_date__gte=week_start,
                    ).exists()
                    if is_on_leave:
                        continue

                    has_assignment = _has_valid_shift_assignment_for_week(
                        user_id=sup_user.pk,
                        shift_id=shift.pk,
                        section_id=section_id,
                        week_start=week_start,
                        week_end=week_end,
                    )
                    assigned_shifts = user_shifts_in_week.get(sup_user.pk, set())
                    assigned_elsewhere = bool(assigned_shifts and shift.pk not in assigned_shifts)

                    score = (
                        1 if assigned_elsewhere else 0,
                        0 if (not has_explicit_pool or sup_user.pk in primary_ids) else 1,
                        workload_counter[sup_user.pk],
                        0 if has_assignment else 1,
                        (sup_user.pk + week_idx * len(shifts) + shift.pk) % max(1, len(combined_users)),
                    )
                    eligible_candidates.append((score, sup_user))

                if not eligible_candidates:
                    continue

                eligible_candidates.sort(key=lambda item: item[0])

                selected_user = None
                for _score, candidate in eligible_candidates:
                    has_or_made_assignment = _ensure_candidate_has_shift_assignment(
                        user=candidate,
                        shift=shift,
                        section_id=section_id,
                        treatment_plant_id=treatment_plant_id,
                        week_start=week_start,
                        week_end=week_end,
                        actor_user=designated_by,
                    )
                    if has_or_made_assignment:
                        selected_user = candidate
                        break

                if not selected_user:
                    continue

                # Clear any other shift designation for this user in this week
                WeeklyShiftTeam.objects.filter(
                    supervisor_id=selected_user.pk,
                    week_start__lte=week_end,
                    week_end__gte=week_start,
                ).exclude(shift_id=shift.pk, section_id=section_id).update(
                    supervisor=None,
                    supervisor_designated_by=None,
                )

                weekly_team, _created = WeeklyShiftTeam.get_for_date(
                    duty_roster=duty_roster,
                    shift=shift,
                    section=section_obj,
                    target_date=week_start,
                    create=True,
                )
                weekly_team.supervisor = selected_user
                weekly_team.supervisor_designated_by = designated_by
                weekly_team.save()

                ShiftAssignment.objects.filter(
                    shift=shift,
                    staff__section_id=section_id,
                    date__range=(week_start, week_end),
                    is_deleted=False,
                ).update(supervisor=selected_user)

                workload_counter[selected_user.pk] += 1
                supervisors_in_week.add(selected_user.pk)
                existing_by_shift_week[(shift.id, week_start)] = weekly_team
                assigned_count += 1

        summary = get_supervisor_workload_summary(treatment_plant_id, section_id, year, month)
        pool_label = len(primary_pool_users) if has_explicit_pool else len(all_section_users)
        return {
            "success": True,
            "message": f"Successfully balanced workload across {pool_label} section supervisors for {len(roster_weeks)} weeks.",
            "slots_assigned": assigned_count,
            "total_slots": len(roster_weeks) * len(shifts),
            "summary": summary,
        }

