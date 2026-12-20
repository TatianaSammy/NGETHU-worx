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
    PublicHoliday,
    Shift,
    ShiftAssignment,
    ShiftSectionRequirement,
    ShiftSupervisor,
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


def _month_bounds(year, month):
    start = date(year, month, 1)
    end = (date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)) - timedelta(days=1)
    return start, end

def get_supervisor_workload_summary(treatment_plant_id, section_id, year, month):
    pool, all_users, _ = _resolve_section_supervisor_pool(treatment_plant_id, section_id)
    start, end = _month_bounds(year, month)
    rows = list(ShiftAssignment.objects.filter(shift__treatment_plant_id=treatment_plant_id,
        staff__section_id=section_id, date__range=(start,end), is_deleted=False)
        .select_related("shift", "supervisor").order_by("date", "shift_id"))
    slots = {(r.date, r.shift_id) for r in rows}
    designations = {(r.date, r.shift_id, r.supervisor_id) for r in rows if r.supervisor_id}
    users = {u.pk: u for u in all_users}
    for r in rows:
        if r.supervisor_id:
            users[r.supervisor_id] = r.supervisor
    assignments = {uid: [] for uid in users}
    shift_names = {r.shift_id: r.shift.name for r in rows}
    weeks = {}
    for day, shift_id, uid in sorted(designations):
        week_start, week_end = MonthlyDutyRoster.get_week_bounds(day)
        key = (uid, shift_id, week_start, week_end)
        weeks.setdefault(key, []).append(day)
    for (uid, shift_id, week_start, week_end), days in weeks.items():
        assignments[uid].append({"shift_id": shift_id, "shift_name": shift_names[shift_id],
            "week_start": week_start.isoformat(), "week_end": week_end.isoformat(),
            "dates": [d.isoformat() for d in days]})
    supervisors = [{"user_id": uid, "username": u.username,
        "full_name": u.get_full_name() or u.username, "standing_shift": None,
        "weeks_count": len({a["week_start"] for a in assignments[uid]}),
        "assignments": assignments[uid]} for uid, u in users.items()]
    counts = [sum(1 for _day, _shift, uid in designations if uid == u.pk) for u in pool]
    return {"total_supervisors": len(pool), "total_slots": len(slots),
        "assigned_slots": len({(d, sh) for d, sh, _uid in designations}),
        "supervisors": supervisors, "fairness_spread": max(counts)-min(counts) if counts else 0}

def balance_supervisors_for_roster(treatment_plant_id, section_id, year, month,
                                   designated_by=None, overwrite_existing=False):
    primary, all_users, explicit = _resolve_section_supervisor_pool(treatment_plant_id, section_id)
    start, end = _month_bounds(year, month)
    primary_ids = {u.pk for u in primary}
    eligible_ids = {u.pk for u in all_users + primary}
    counts = {uid: 0 for uid in eligible_ids}
    assigned = 0
    with transaction.atomic():
        rows = list(ShiftAssignment.objects.select_for_update().filter(
            shift__treatment_plant_id=treatment_plant_id, staff__section_id=section_id,
            date__range=(start,end), is_deleted=False).order_by("date","shift_id","pk"))
        groups = {}
        for row in rows:
            groups.setdefault((row.date,row.shift_id), []).append(row)
        for (day, shift_id), group in groups.items():
            existing = {r.supervisor_id for r in group if r.supervisor_id}
            if existing and not overwrite_existing:
                for uid in existing:
                    counts[uid] = counts.get(uid,0) + 1
                continue
            candidates = {r.staff_id for r in group} & eligible_ids
            candidates = {uid for uid in candidates if not AnnualLeave.is_unavailable(uid,day)}
            if not candidates:
                continue
            uid = min(candidates, key=lambda uid: (0 if not explicit or uid in primary_ids else 1,
                counts[uid], (uid + day.toordinal()) % max(1,len(eligible_ids)), uid))
            ShiftAssignment.objects.filter(pk__in=[r.pk for r in group]).update(supervisor_id=uid)
            counts[uid] += 1
            assigned += 1
    return {"success": True, "message": f"Balanced supervision across {assigned} dated shift slot(s).",
        "slots_assigned": assigned, "total_slots": len(groups),
        "summary": get_supervisor_workload_summary(treatment_plant_id,section_id,year,month)}
