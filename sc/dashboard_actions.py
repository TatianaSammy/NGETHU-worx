import json
from collections import Counter, defaultdict
from calendar import monthrange
from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core.models import Section
from core.plant_section_scope import section_scope_q, user_plant_section
from sc.models import (
    AnnualLeave,
    AuditLog,
    INCHARGE_GROUPS,
    MonthlyDutyRoster,
    PublicHoliday,
    Shift,
    ShiftAssignment,
    ShiftHandover,
    ShiftSectionRequirement,
    ShiftSupervisor,
    is_user_incharge,
)
from t.models import TreatmentPlant
from accounts.models import CustomUser
from weeklytasks.services.roster_sync import batch_roster_changes


DAY_TYPES = {choice for choice, _label in ShiftAssignment.DAYTYPE_CHOICES}


def _allowed(user, permission):
    return user.is_superuser or user.has_perm(permission)


def _json_body(request):
    try:
        return json.loads(request.body or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _json_error(message, status=400):
    return JsonResponse({"ok": False, "message": message}, status=status)


def _scoped_assignment_queryset(user):
    queryset = ShiftAssignment.objects.select_related(
        "staff", "staff__section", "shift", "duty_roster", "supervisor", "temp_supervisor"
    ).filter(is_deleted=False)
    if user.is_superuser:
        return queryset
    plant_id, section_id = user_plant_section(user)
    if not plant_id or not section_id:
        return queryset.none()
    return queryset.filter(
        shift__treatment_plant_id=plant_id,
        duty_roster__treatment_plant_id=plant_id,
        staff__assigned_treatment_plant_id=plant_id,
        staff__section_id=section_id,
        shift__section_requirements__section_id=section_id,
    ).distinct()


def _parse_range(data):
    try:
        start = date.fromisoformat(data.get("week_start", ""))
        end = date.fromisoformat(data.get("week_end", ""))
    except (TypeError, ValueError):
        return None, None
    if end < start or (end - start).days > 6:
        return None, None
    return start, end


def _is_roster_week(start, end):
    return (start, end) in MonthlyDutyRoster.get_weeks_in_month(start.year, start.month)


def _dates_for_type(start, end, day_type):
    holiday_dates = _holiday_dates_for_range(start, end)
    days = []
    current = start
    while current <= end:
        if day_type == ShiftAssignment.DAYTYPE_HOLIDAY and current in holiday_dates:
            days.append(current)
        elif day_type == ShiftAssignment.DAYTYPE_WEEKDAY and current.weekday() < 5 and current not in holiday_dates:
            days.append(current)
        elif day_type == ShiftAssignment.DAYTYPE_WEEKEND and current.weekday() >= 5 and current not in holiday_dates:
            days.append(current)
        current += timedelta(days=1)
    return days


def _holiday_dates_for_range(start, end, *, plant_id=None, lock=False):
    rows = PublicHoliday.objects.filter(date__range=(start, end))
    if lock:
        rows = rows.select_for_update()
    return set(rows.values_list("date", flat=True))


def _section_for_actor(request, plant_id, section_id):
    if request.user.is_superuser:
        return True
    actor_plant_id, actor_section_id = user_plant_section(request.user)
    return actor_plant_id == plant_id and actor_section_id == section_id


def _can_manage_shift_supervisors(user):
    return user.is_superuser or any(
        user.has_perm(permission)
        for permission in (
            "sc.add_shiftsupervisor",
            "sc.change_shiftsupervisor",
        )
    )


def _can_manage_temporary_supervisors(user):
    return _can_manage_shift_supervisors(user) or _allowed(user, "sc.change_shiftassignment")


@login_required
@require_GET
def temporary_supervisor_options(request):
    if not _can_manage_temporary_supervisors(request.user):
        return _json_error("You do not have permission to appoint a temporary supervisor.", 403)
    try:
        plant_id = int(request.GET.get("plant_id", ""))
        section_id = int(request.GET.get("section_id", ""))
        shift_id = int(request.GET.get("shift_id", ""))
        assignment_date = date.fromisoformat(request.GET.get("date", ""))
    except (TypeError, ValueError):
        return _json_error("Choose a plant, section, shift, and date.")
    if assignment_date != timezone.localdate():
        return _json_error("Temporary supervisors can only be appointed for today's active duty.", 409)
    if not _section_for_actor(request, plant_id, section_id):
        return _json_error("The selected section is outside your assigned scope.", 403)

    shift = Shift.objects.filter(
        pk=shift_id,
        treatment_plant_id=plant_id,
        is_deleted=False,
        section_requirements__section_id=section_id,
        section_requirements__section__is_active=True,
    ).first()
    if not shift:
        return _json_error("The selected shift is not configured for this section.", 409)

    candidates = CustomUser.objects.filter(is_active=True).filter(
        Q(is_superuser=True)
        | Q(assigned_treatment_plant_id=plant_id, section_id=section_id)
    ).exclude(
        annual_leave_records__status__in=AnnualLeave.UNAVAILABLE_STATUSES,
        annual_leave_records__start_date__lte=assignment_date,
        annual_leave_records__end_date__gte=assignment_date,
    ).exclude(
        shift_assignments__date=assignment_date,
        shift_assignments__is_deleted=False,
    ).exclude(
        temp_supervised_assignments__date=assignment_date,
        temp_supervised_assignments__is_deleted=False,
        temp_supervised_assignments__temp_supervisor_start__lte=timezone.now(),
        temp_supervised_assignments__temp_supervisor_end__gt=timezone.now(),
    )
    from weeklytasks.models import DailyTaskAssignment
    candidates = candidates.exclude(pk__in=DailyTaskAssignment.objects.filter(
        date=assignment_date,
    ).values("user_id"))

    users = candidates.distinct().order_by("last_name", "first_name", "username")
    return JsonResponse({
        "ok": True,
        "users": [{"id": user.pk, "label": user.get_full_name() or user.get_username()} for user in users],
    })


def _assign_temporary_supervisor(request, data):
    if not _can_manage_temporary_supervisors(request.user):
        return _json_error("You do not have permission to appoint a temporary supervisor.", 403)
    try:
        assignment_id = int(data.get("assignment_id"))
        user_id = int(data.get("user_id"))
        duration_hours = float(data.get("duration_hours", 3))
    except (TypeError, ValueError):
        return _json_error("Choose a roster assignment, supervisor, and valid duration.")
    try:
        with transaction.atomic():
            if not _scoped_assignment_queryset(request.user).filter(pk=assignment_id).exists():
                return _json_error("The roster entry was not found in your scope.", 404)
            assignment = ShiftAssignment.objects.select_for_update().select_related(
                "staff", "staff__section", "shift"
            ).filter(pk=assignment_id, is_deleted=False).first()
            if not assignment or not _scoped_assignment_queryset(request.user).filter(pk=assignment_id).exists():
                return _json_error("The roster entry was not found in your scope.", 404)
            supervisor = CustomUser.objects.select_for_update().filter(pk=user_id, is_active=True).first()
            if not supervisor:
                return _json_error("The selected temporary supervisor is inactive or unavailable.", 404)
            assignment.assign_temp_supervisor(supervisor, duration_hours=duration_hours)
    except (IntegrityError, ValidationError) as error:
        detail = "; ".join(error.messages) if isinstance(error, ValidationError) else "Could not appoint the temporary supervisor."
        return _json_error(detail, 409)
    return JsonResponse({
        "ok": True,
        "message": f"{supervisor.get_full_name() or supervisor.get_username()} is temporary supervisor until {assignment.temp_supervisor_end:%H:%M}.",
    })


def _assign_duty_supervisor(request, data):
    if not _can_manage_shift_supervisors(request.user):
        return _json_error("You do not have permission to assign a supervisor.", 403)
    try:
        shift_id, section_id, plant_id, user_id = (int(data.get(k)) for k in
            ("shift_id", "section_id", "plant_id", "user_id"))
    except (TypeError, ValueError):
        return _json_error("Choose a shift, plant, section, and supervisor.")
    start, end = _parse_range(data)
    if not start or not end or not _is_roster_week(start, end):
        return _json_error("Choose a valid roster week.")
    if not _section_for_actor(request, plant_id, section_id):
        return _json_error("The section is outside your scope.", 403)
    with transaction.atomic():
        staff = CustomUser.objects.select_for_update().filter(pk=user_id, is_active=True).first()
        if not staff or is_user_incharge(staff, section_id=section_id) or not ShiftSupervisor.objects.filter(
            user_id=user_id, treatment_plant_id=plant_id, section_id=section_id, is_active=True).exists():
            return _json_error("Choose an active supervisor for this plant and section.", 409)
        rows = ShiftAssignment.objects.select_for_update().filter(shift_id=shift_id,
            shift__treatment_plant_id=plant_id, staff__section_id=section_id,
            date__range=(start,end), is_deleted=False)
        if data.get("date"):
            try:
                chosen = date.fromisoformat(str(data["date"]))
            except ValueError:
                return _json_error("Choose a valid duty date.")
            rows = rows.filter(date=chosen)
        dates = set(rows.filter(staff_id=user_id).values_list("date",flat=True))
        dates = {d for d in dates if not AnnualLeave.is_unavailable(user_id,d)}
        if not dates:
            return _json_error("The supervisor must be rostered on this shift on the dates being assigned.",409)
        rows.filter(date__in=dates).update(supervisor_id=user_id)
    return JsonResponse({"ok":True,"message":f"Supervisor assigned for {len(dates)} roster date(s).",
        "user_id":user_id,"shift_id":shift_id,"section_id":section_id,
        "week_start":start.isoformat(),"week_end":end.isoformat()})


def _balance_supervisors_action(request, data):
    if not _can_manage_shift_supervisors(request.user):
        return _json_error("You do not have permission to balance shift supervisors.", 403)
    try:
        plant_id = int(data.get("plant_id"))
        section_id = int(data.get("section_id"))
        year = int(data.get("year"))
        month = int(data.get("month"))
    except (TypeError, ValueError):
        return _json_error("A valid plant, section, year, and month must be provided.")

    if not _section_for_actor(request, plant_id, section_id):
        return _json_error("The selected section is outside your assigned scope.", 403)

    from sc.services.supervisor_balance_service import balance_supervisors_for_roster

    overwrite_existing = bool(data.get("overwrite_existing", False))
    try:
        result = balance_supervisors_for_roster(
            treatment_plant_id=plant_id,
            section_id=section_id,
            year=year,
            month=month,
            designated_by=request.user,
            overwrite_existing=overwrite_existing,
        )
    except Exception as exc:
        return _json_error(f"Balancing failed: {str(exc)}", 500)

    if not result.get("success"):
        return _json_error(result.get("message", "Balancing failed."), 409)

    return JsonResponse({
        "ok": True,
        "message": result.get("message"),
        "slots_assigned": result.get("slots_assigned"),
        "total_slots": result.get("total_slots"),
        "summary": result.get("summary"),
    })


@login_required
@require_GET
def shift_supervisor_options(request):
    if not (
        request.user.is_superuser
        or request.user.has_perm("sc.add_shiftsupervisor")
        or request.user.has_perm("sc.change_shiftsupervisor")
    ):
        return _json_error("You do not have permission to manage shift supervisors.", 403)

    plant_id = (request.GET.get("plant_id") or "").strip()
    if not plant_id.isdecimal():
        return _json_error("Choose a treatment plant.")
    plant_id = int(plant_id)
    actor_plant_id, actor_section_id = user_plant_section(request.user)
    if not request.user.is_superuser and (
        actor_plant_id != plant_id or not actor_section_id
    ):
        return _json_error("The selected plant is outside your assigned scope.", 403)

    profile_sections = Section.objects.filter(is_active=True).filter(
        section_scope_q("treatment_plant_id", plant_id)
    )
    if not request.user.is_superuser:
        profile_sections = profile_sections.filter(pk=actor_section_id)

    section_id = (request.GET.get("section_id") or "").strip()
    if section_id:
        if not section_id.isdecimal() or not profile_sections.filter(pk=section_id).exists():
            return _json_error("The selected section is not available for this plant.", 409)
        profile_sections = profile_sections.filter(pk=section_id)

    users = CustomUser.objects.filter(
        is_active=True,
        section__is_active=True,
        section__in=profile_sections,
    ).filter(
        Q(is_superuser=True) | Q(assigned_treatment_plant_id=plant_id)
    )
    if not request.user.is_superuser:
        users = users.filter(
            assigned_treatment_plant_id=actor_plant_id,
            section_id=actor_section_id,
        )
    users = [
        user
        for user in users.select_related("section").prefetch_related("groups").order_by("last_name", "first_name", "username")
        if not is_user_incharge(user, section_id=user.section_id)
    ]

    return JsonResponse({
        "ok": True,
        "sections": [
            {"id": item.pk, "label": f"{item.name} ({item.code})" if item.code else item.name}
            for item in profile_sections.order_by("name")
        ],
        "users": [{
            "id": user.pk,
            "label": user.get_full_name() or user.get_username(),
            "section_id": user.section_id,
            "section_label": (
                f"{user.section.name} ({user.section.code})" if user.section.code else user.section.name
            ),
        } for user in users],
    })


@login_required
@require_GET
def roster_assignment_options(request):
    if not (_allowed(request.user, "sc.add_shiftassignment") or _allowed(request.user, "sc.change_shiftassignment")):
        return _json_error("You do not have permission to add roster assignments.", 403)
    try:
        shift_id = int(request.GET.get("shift_id", ""))
    except (TypeError, ValueError):
        return _json_error("Choose a valid shift.")
    shift = Shift.objects.filter(is_deleted=False).select_related("treatment_plant").filter(pk=shift_id).first()
    if not shift:
        return _json_error("The selected shift is unavailable.", 404)
    requested_plant = (request.GET.get("plant_id") or "").strip()
    if not requested_plant or not requested_plant.isdecimal():
        return _json_error("Choose a treatment plant before loading roster options.")
    if int(requested_plant) != shift.treatment_plant_id:
        return _json_error("The selected shift does not belong to this treatment plant.", 409)
    start, end = _parse_range({"week_start": request.GET.get("week_start"), "week_end": request.GET.get("week_end")})
    day_type = request.GET.get("day_type")
    if not start or not end or not _is_roster_week(start, end) or day_type not in DAY_TYPES:
        return _json_error("Choose a valid roster week and day type.")

    plant_id = shift.treatment_plant_id
    actor_plant_id, actor_section_id = user_plant_section(request.user)
    if not request.user.is_superuser:
        if actor_plant_id != plant_id or not actor_section_id:
            return _json_error("This shift is outside your assigned treatment plant and section.", 403)

    requirements = ShiftSectionRequirement.objects.filter(
        shift_id=shift.pk,
        shift__treatment_plant_id=plant_id,
        section__is_active=True,
    ).filter(section_scope_q("section__treatment_plant_id", plant_id)).select_related("section").order_by("section__name")
    requested_section = (request.GET.get("section_id") or "").strip()
    if requested_section:
        if not requested_section.isdecimal():
            return _json_error("Choose a valid section.")
        if not request.user.is_superuser and int(requested_section) != actor_section_id:
            return _json_error("The requested section is outside your assigned scope.", 403)
        requirements = requirements.filter(section_id=requested_section)
        if not requirements.exists():
            return _json_error("The selected section is not configured for this shift.", 403)
    if not request.user.is_superuser:
        requirements = requirements.filter(section_id=actor_section_id)
    preferred_section = (request.GET.get("preferred_section_id") or "").strip()
    if preferred_section and (
        not preferred_section.isdecimal()
        or not requirements.filter(section_id=preferred_section).exists()
    ):
        preferred_section = ""
    locked_section_id = None if request.user.is_superuser else actor_section_id

    dates = []
    current_date = start
    while current_date <= end:
        dates.append(current_date)
        current_date += timedelta(days=1)
    requested_date = (request.GET.get("date") or "").strip()
    if requested_date:
        try:
            requested_date = date.fromisoformat(requested_date)
        except ValueError:
            return _json_error("Choose a valid duty date.")
        if requested_date not in dates:
            return _json_error("The selected date is outside this roster week.", 409)
    if not dates:
        day_label = "weekdays" if day_type == ShiftAssignment.DAYTYPE_WEEKDAY else "weekend days" if day_type == ShiftAssignment.DAYTYPE_WEEKEND else "dates"
        return JsonResponse({"ok": True, "slots": [], "plant": {"id": shift.treatment_plant_id, "name": shift.treatment_plant.name}, "locked_section_id": locked_section_id, "preferred_section_id": preferred_section or None, "can_select_section": request.user.is_superuser, "message": f"No {day_label} fall within this duty week."})

    requirements = list(requirements)
    if not requirements:
        return JsonResponse({
            "ok": True,
            "slots": [],
            "plant": {"id": shift.treatment_plant_id, "name": shift.treatment_plant.name},
            "locked_section_id": locked_section_id,
            "preferred_section_id": preferred_section or None,
            "can_select_section": request.user.is_superuser,
            "message": "No active section is configured for this shift within the selected treatment plant.",
        })

    holiday_dates = _holiday_dates_for_range(start, end, plant_id=plant_id)
    if day_type == ShiftAssignment.DAYTYPE_WEEKDAY:
        dates = [day for day in dates if day.weekday() < 5 and day not in holiday_dates]
    elif day_type == ShiftAssignment.DAYTYPE_WEEKEND:
        dates = [day for day in dates if day.weekday() >= 5 and day not in holiday_dates]
    else:
        dates = [day for day in dates if day in holiday_dates]
    if not dates:
        message = (
            "No public holiday dates are recorded in this roster week."
            if day_type == ShiftAssignment.DAYTYPE_HOLIDAY
            else "No dates in this roster week match the selected staffing category."
        )
        return JsonResponse({
            "ok": True,
            "slots": [],
            "plant": {"id": shift.treatment_plant_id, "name": shift.treatment_plant.name},
            "locked_section_id": locked_section_id,
            "preferred_section_id": preferred_section or None,
            "can_select_section": request.user.is_superuser,
            "message": message,
        })
    if requested_date and requested_date not in dates:
        return _json_error("The selected date does not match a recorded date in this staffing category.", 409)
    if requested_date:
        dates = [requested_date]
    assigned_counts = {
        (row["date"], row["staff__section_id"]): row["total"]
        for row in ShiftAssignment.objects.filter(
            shift_id=shift.pk,
            date__range=(start, end),
            staff__section_id__in=[requirement.section_id for requirement in requirements],
            is_deleted=False,
        ).values("date", "staff__section_id").annotate(total=Count("pk"))
    }

    slots = []
    capacity_messages = []
    for assignment_date in dates:
        sections = []
        for requirement in requirements:
            assignment_day_type = (
                ShiftAssignment.DAYTYPE_HOLIDAY
                if assignment_date in holiday_dates
                else ShiftAssignment.DAYTYPE_WEEKEND
                if assignment_date.weekday() >= 5
                else ShiftAssignment.DAYTYPE_WEEKDAY
            )
            can_accept, capacity_message = shift.can_accept_assignment(
                requirement.section,
                assignment_date,
                day_type=assignment_day_type,
            )
            assigned_count = assigned_counts.get((assignment_date, requirement.section_id), 0)
            candidates = shift.get_available_staff(assignment_date, section=requirement.section) if can_accept else []
            staffing_limit = (requirement.get_required_staff(assignment_day_type)
                if assignment_day_type in (ShiftAssignment.DAYTYPE_WEEKEND, ShiftAssignment.DAYTYPE_HOLIDAY)
                else requirement.maximum_allowed)
            if capacity_message:
                capacity_messages.append(capacity_message)
            sections.append({
                "id": requirement.section_id,
                "name": requirement.section.name,
                "capacity_available": can_accept,
                "capacity_message": capacity_message or "",
                "max_selectable": max(0, staffing_limit - assigned_count),
                "users": [{
                    "id": person.pk,
                    "name": person.get_full_name() or person.get_username(),
                } for person in candidates],
            })
        slots.append({
            "date": assignment_date.isoformat(),
            "label": assignment_date.strftime("%a, %d %b"),
            "day_type": assignment_day_type,
            "sections": sections,
        })
    has_active_staff = CustomUser.objects.filter(
        is_active=True,
        assigned_treatment_plant_id=plant_id,
        section_id__in=[requirement.section_id for requirement in requirements],
    ).exists()
    has_candidates = any(section["users"] for slot in slots for section in slot["sections"])
    capacity_open = any(section["capacity_available"] for slot in slots for section in slot["sections"])
    if has_candidates:
        message = ""
    elif not has_active_staff:
        message = "No active staff are assigned to the configured section."
    elif not capacity_open:
        message = capacity_messages[0] if capacity_messages else "The shift is at capacity."
    else:
        message = "No staff are eligible for these dates; check current assignments, leave or off-duty records, and shift capacity."
    return JsonResponse({
        "ok": True,
        "slots": slots,
        "plant": {"id": shift.treatment_plant_id, "name": shift.treatment_plant.name},
        "locked_section_id": locked_section_id,
        "preferred_section_id": preferred_section or None,
        "can_select_section": request.user.is_superuser,
        "message": message,
    })


def _assign_leave(request, data):
    if not (request.user.is_superuser or request.user.has_perm("sc.change_shiftassignment")
            or request.user.has_perm("sc.add_annualleave") or request.user.has_perm("sc.manage_staff_availability")):
        return _json_error("You do not have permission to manage staff availability.",403)
    try:
        staff_id, plant_id = int(data.get("staff_id")), int(data.get("plant_id"))
    except (TypeError, ValueError):
        return _json_error("Choose a treatment plant and staff member.")
    status = str(data.get("status") or AnnualLeave.STATUS_ANNUAL_LEAVE)
    start,end = _parse_range(data)
    if status not in AnnualLeave.EXEMPT_FROM_ROUTINE_STATUSES or not start or not end or not _is_roster_week(start,end):
        return _json_error("Choose a valid availability status and roster week.")
    try:
        with transaction.atomic(), batch_roster_changes():
            plant = TreatmentPlant.objects.select_for_update().filter(pk=plant_id).first()
            staff = CustomUser.objects.select_for_update().filter(pk=staff_id,is_active=True).first()
            if not plant or not staff or (not staff.is_superuser and staff.assigned_treatment_plant_id!=plant_id):
                return _json_error("The staff member is not active in this plant.",409)
            if not _section_for_actor(request,plant_id,staff.section_id):
                return _json_error("The staff member is outside your scope.",403)
            rows=ShiftAssignment.objects.select_for_update().filter(date__range=(start,end),is_deleted=False)
            for row in rows.filter(staff_id=staff_id):
                row.delete()
            if status != AnnualLeave.STATUS_IN_CHARGE:
                rows.filter(supervisor_id=staff_id).update(supervisor=None)
                rows.filter(temp_supervisor_id=staff_id).update(temp_supervisor=None,temp_supervisor_start=None,temp_supervisor_end=None)
                rows.filter(handover_to_id=staff_id).update(handover_to=None)
                ShiftHandover.objects.filter(date__range=(start,end),incoming_supervisor_id=staff_id).update(incoming_supervisor=None)
                ShiftHandover.objects.filter(date__range=(start,end),outgoing_supervisor_id=staff_id).update(outgoing_supervisor=None)
            from weeklytasks.models import DailyTaskAssignment
            DailyTaskAssignment.objects.filter(user_id=staff_id,date__range=(start,end)).delete()
            leave=AnnualLeave.objects.filter(staff=staff,treatment_plant=plant,start_date=start,end_date=end).first()
            if not leave:
                leave=AnnualLeave(staff=staff,treatment_plant=plant,start_date=start,end_date=end,created_by=request.user)
            leave.status=status
            leave.updated_by=request.user
            leave.reason=f"Availability set from duty roster by {request.user.get_username()}."
            leave.full_clean()
            leave.save()
    except (IntegrityError,ValidationError) as error:
        return _json_error("; ".join(error.messages) if isinstance(error,ValidationError) else "Availability conflicts with an existing record.",409)
    return JsonResponse({"ok":True,"message":f"{staff.get_full_name() or staff.get_username()} marked {leave.get_status_display().lower()}.",
        "staff_id":staff_id,"leave_id":leave.pk})




def _fill_roster_week_action(request, data):
    if not _allowed(request.user,"sc.change_shiftassignment"):
        return _json_error("You do not have permission to fill the roster.",403)
    start,end=_parse_range(data)
    try:
        plant_id,section_id=int(data.get("plant_id")),int(data.get("section_id"))
    except (TypeError,ValueError):
        return _json_error("Choose a plant and section.")
    if not start or not end or not _is_roster_week(start,end) or not _section_for_actor(request,plant_id,section_id):
        return _json_error("Choose a roster week in your scope.",403)
    section=Section.objects.filter(pk=section_id,is_active=True).first()
    if not section:
        return _json_error("Section not found.",404)
    roster,_=MonthlyDutyRoster.objects.get_or_create(treatment_plant_id=plant_id,month=start.month,year=start.year)
    result = MonthlyDutyRoster.assign_monthly_shifts_bulk(roster,section,start_date=start,end_date=end)
    missing = sum(item["missing"] for item in result["shortages"])
    return JsonResponse({"ok":True,"message":f"Added {result['created']} assignments. {missing} required slot(s) remain open."})


def _autopopulate_year_action(request, data):
    if not _allowed(request.user, "sc.change_shiftassignment"):
        return _json_error("You do not have permission to generate the duty roster.", 403)
    try:
        year = int(data.get("year"))
    except (TypeError, ValueError):
        return _json_error("Choose a valid roster year.")
    if not 2000 <= year <= 2100:
        return _json_error("Choose a year between 2000 and 2100.")
    def optional_id(name):
        value = data.get(name)
        if value in (None, ""):
            return None
        return int(value)

    try:
        plant_filter = optional_id("plant_id")
        section_filter = optional_id("section_id")
    except (TypeError, ValueError):
        return _json_error("Choose a valid treatment plant or section filter.")

    if not request.user.is_superuser:
        actor_plant_id, actor_section_id = user_plant_section(request.user)
        if not actor_plant_id or not actor_section_id:
            return _json_error("Your account does not have a valid treatment plant and section scope.", 403)
        if plant_filter and plant_filter != actor_plant_id:
            return _json_error("The selected treatment plant is outside your assigned scope.", 403)
        if section_filter and section_filter != actor_section_id:
            return _json_error("The selected section is outside your assigned scope.", 403)
        plant_filter, section_filter = actor_plant_id, actor_section_id

    requirements = ShiftSectionRequirement.objects.filter(
        section__is_active=True,
        shift__is_deleted=False,
    ).filter(section_scope_q(
        "section__treatment_plant_id",
        F("shift__treatment_plant_id"),
    ))
    if plant_filter:
        requirements = requirements.filter(shift__treatment_plant_id=plant_filter)
    if section_filter:
        requirements = requirements.filter(section_id=section_filter)
    scopes = list(requirements.order_by().values_list(
        "shift__treatment_plant_id", "section_id"
    ).distinct().order_by("shift__treatment_plant_id", "section_id"))
    if not scopes:
        return _json_error("No active shift requirements are configured in the selected roster scope.", 409)

    completed_scopes = []
    failures = []
    assignment_count = 0
    unfilled_slots = 0
    for plant_id, section_id in scopes:
        plant = TreatmentPlant.objects.filter(pk=plant_id).first()
        section = Section.objects.filter(pk=section_id, is_active=True).filter(
            section_scope_q("treatment_plant_id", plant_id)
        ).first()
        if not plant or not section:
            failures.append(f"Plant {plant_id}, section {section_id}: scope is no longer active.")
            continue
        if not CustomUser.objects.filter(
            is_active=True,
            assigned_treatment_plant_id=plant_id,
            section_id=section_id,
        ).exists():
            failures.append(f"{section.name} ({plant.name}): no active staff are assigned.")
            continue

        current_month = 1
        try:
            # Each scope is atomic across all twelve months. A conflict in one
            # week rolls that section's year back without blocking other scopes.
            with transaction.atomic():
                for current_month in range(1, 13):
                    roster, _created = MonthlyDutyRoster.objects.get_or_create(
                        treatment_plant=plant,
                        year=year,
                        month=current_month,
                        defaults={"created_by": request.user},
                    )
                    roster = MonthlyDutyRoster.objects.select_for_update().get(pk=roster.pk)
                    result = MonthlyDutyRoster.assign_monthly_shifts_bulk(
                        roster, section, rotation_start_date=date(year, 1, 1))
                    unfilled_slots += sum(item["missing"] for item in result["shortages"])
            assignment_count += ShiftAssignment.objects.filter(
                duty_roster__treatment_plant_id=plant_id,
                duty_roster__year=year,
                staff__section_id=section_id,
                is_deleted=False,
            ).count()
            completed_scopes.append((plant.name, section.name))
        except (IntegrityError, ValidationError) as error:
            detail = "; ".join(error.messages) if isinstance(error, ValidationError) else "a database conflict occurred"
            month_label = date(year, current_month, 1).strftime("%B")
            failures.append(f"{section.name} ({plant.name}), {month_label}: {detail}")

    if not completed_scopes:
        return _json_error("No yearly rosters were generated. " + " ".join(failures[:3]), 409)

    scope_summary = ", ".join(f"{section_name} · {plant_name}" for plant_name, section_name in completed_scopes[:3])
    if len(completed_scopes) > 3:
        scope_summary += f" and {len(completed_scopes) - 3} more scope(s)"
    message = (
        f"Generated all 12 monthly rosters for {len(completed_scopes)} plant/section scope(s) "
        f"in {year}: {scope_summary} ({assignment_count} active duty assignments)."
    )
    if unfilled_slots:
        message += f" {unfilled_slots} required staff slot(s) remain open."
    if failures:
        message += f" {len(failures)} scope(s) could not be generated: " + " ".join(failures[:3])
    populated_months = len(completed_scopes) * 12
    return JsonResponse({
        "ok": True,
        "message": message,
        "year": year,
        "months": populated_months,
        "assignments": assignment_count,
        "failed_scopes": failures,
    })






def _move_staff_to_off_shift(request,data):
    if not _allowed(request.user,"sc.change_shiftassignment"):
        return _json_error("You do not have permission to change the roster.",403)
    try:
        staff_id,plant_id,section_id=(int(data.get(k)) for k in ("staff_id","plant_id","section_id"))
        day=date.fromisoformat(str(data.get("date","")))
    except (TypeError,ValueError):
        return _json_error("Choose a staff member and a valid off-day date.")
    start,end=_parse_range(data)
    if not start or not end or not _is_roster_week(start,end) or not start<=day<=end:
        return _json_error("Choose a date within this roster week.")
    if not _section_for_actor(request,plant_id,section_id):
        return _json_error("The section is outside your scope.",403)
    if day.weekday()<5 and day not in _holiday_dates_for_range(day,day):
        return _json_error("Choose a weekend or public holiday.")
    with transaction.atomic(), batch_roster_changes():
        rows=list(ShiftAssignment.objects.select_for_update().filter(staff_id=staff_id,date=day,
            shift__treatment_plant_id=plant_id,staff__section_id=section_id,is_deleted=False))
        if any(r.handover_to_id or r.temp_supervisor_id for r in rows):
            return _json_error("Resolve active handover coverage first.",409)
        for row in rows:
            row.delete()
            ShiftAssignment.objects.filter(shift_id=row.shift_id,date=day,supervisor_id=staff_id,is_deleted=False).update(supervisor=None)
    return JsonResponse({"ok":True,"message":"Staff moved to the selected off day.","removed_assignments":len(rows)})


@login_required
@require_POST
def roster_assignment_action(request):
    data=_json_body(request)
    if data is None:
        return _json_error("The request body is not valid JSON.")
    action=data.get("action")
    handlers={"off_shift":_move_staff_to_off_shift,"supervisor":_assign_duty_supervisor,
        "temporary_supervisor":_assign_temporary_supervisor,"balance_supervisors":_balance_supervisors_action,
        "leave":_assign_leave,"rebuild_week":_fill_roster_week_action,"autopopulate_year":_autopopulate_year_action}
    if action in handlers:
        return handlers[action](request,data)
    if action not in {"add","move","move_team"}:
        return _json_error("Choose an add or move action.")
    if not _allowed(request.user,"sc.add_shiftassignment" if action=="add" else "sc.change_shiftassignment"):
        return _json_error("You do not have permission to change the roster.",403)
    try:
        day=date.fromisoformat(str(data.get("date","")))
        shift_id,plant_id,section_id=(int(data.get(k)) for k in ("shift_id","plant_id","section_id"))
        staff_ids=[int(v) for v in (data.get("staff_ids") or [data.get("staff_id")])]
    except (TypeError,ValueError):
        return _json_error("Choose a valid date, shift, section, and staff.")
    start,end=_parse_range(data)
    if not start or not end or not _is_roster_week(start,end) or not start<=day<=end:
        return _json_error("Choose a date within this roster week.")
    if data.get("day_type")!=ShiftAssignment.determine_day_type(day):
        return _json_error("The selected date has a different calendar day type.",409)
    if not staff_ids or min(staff_ids)<=0 or len(set(staff_ids))!=len(staff_ids):
        return _json_error("Choose each staff member once.")
    if not _section_for_actor(request,plant_id,section_id):
        return _json_error("The section is outside your scope.",403)
    try:
        with transaction.atomic(), batch_roster_changes():
            shift=Shift.objects.select_for_update().filter(pk=shift_id,treatment_plant_id=plant_id,is_deleted=False).first()
            req=ShiftSectionRequirement.objects.select_for_update().filter(shift_id=shift_id,
                section_id=section_id,section__is_active=True).first()
            if not shift or not req:
                return _json_error("This shift and section are not available.",409)
            staff=list(CustomUser.objects.select_for_update().filter(pk__in=staff_ids,is_active=True,
                assigned_treatment_plant_id=plant_id,section_id=section_id))
            if len(staff)!=len(staff_ids):
                return _json_error("Selected staff are outside this plant or section.",409)
            if action=="add":
                roster,_=MonthlyDutyRoster.objects.get_or_create(treatment_plant_id=plant_id,month=day.month,year=day.year)
                rows=[]
                for person in staff:
                    rows.append(ShiftAssignment.create_assignment(staff=person,shift=shift,date=day,
                        duty_roster=roster,created_by=request.user,remarks="Added from the duty roster."))
                return JsonResponse({"ok":True,"message":f"Added {len(rows)} staff for {day:%d %b}.",
                    "assignment_id":rows[0].pk,"assignments":[{"id":r.pk,"staff_id":r.staff_id,"shift_id":shift_id,
                    "section_id":section_id,"plant_id":plant_id,"week_start":start.isoformat(),"week_end":end.isoformat(),
                    "staff_name":r.staff.get_full_name() or r.staff.get_username(),"date":day.isoformat(),
                    "day_type":r.day_type,"supervisor_eligible":False} for r in rows]})
            try:
                source_day=date.fromisoformat(str(data.get("source_date") or data.get("date")))
                source_shift_id=int(data.get("source_shift_id"))
            except (TypeError,ValueError):
                return _json_error("Choose the source shift and date.")
            source_shift=Shift.objects.filter(pk=source_shift_id,treatment_plant_id=plant_id,is_deleted=False).first()
            if not source_shift or (source_shift_id==shift_id and source_day==day):
                return _json_error("Choose a different destination.")
            rows=list(ShiftAssignment.objects.select_for_update().filter(staff_id__in=staff_ids,shift=source_shift,
                date=source_day,staff__section_id=section_id,is_deleted=False))
            if len(rows)!=len(staff_ids):
                return _json_error("Some staff are no longer on the source duty date.",409)
            target_rows=list(ShiftAssignment.objects.select_for_update().filter(shift=shift,date=day,
                staff__section_id=section_id,is_deleted=False).select_related("staff"))
            day_type=ShiftAssignment.determine_day_type(day)
            limit=req.get_required_staff(day_type) if day_type in {ShiftAssignment.DAYTYPE_WEEKEND,ShiftAssignment.DAYTYPE_HOLIDAY} else req.maximum_allowed
            excess=max(0,len(target_rows)+len(rows)-limit)
            swap_ids=data.get("swap_staff_ids")
            if excess and swap_ids is None:
                return JsonResponse({"ok":False,"swap_required":True,"swap_count":excess,"message":"The destination is full. Choose staff to swap.",
                    "swap_candidates":[{"id":r.staff_id,"staff_id":r.staff_id,
                    "name":r.staff.get_full_name() or r.staff.get_username()} for r in target_rows]},status=409)
            if swap_ids is not None:
                try:
                    swap_ids=[int(v) for v in swap_ids]
                except (TypeError,ValueError):
                    return _json_error("Choose valid staff to swap.")
                if not excess or len(swap_ids)!=excess or len(set(swap_ids))!=len(swap_ids):
                    return _json_error("Choose the required number of destination staff.")
            else:
                swap_ids=[]
            outgoing=[r for r in target_rows if r.staff_id in swap_ids]
            if len(outgoing)!=len(swap_ids):
                return _json_error("Selected swap staff are no longer on the destination duty.",409)
            all_ids={r.pk for r in rows+outgoing}
            for row,target,target_day in [(r,shift,day) for r in rows]+[(r,source_shift,source_day) for r in outgoing]:
                eligible,reason=target.is_staff_eligible(row.staff,target_day,section=section_id,
                    exclude_assignment_id=row.pk,exclude_assignment_ids=all_ids)
                if not eligible:
                    raise ValidationError(reason)
            source_req=ShiftSectionRequirement.objects.filter(shift=source_shift,section_id=section_id).first()
            source_type=ShiftAssignment.determine_day_type(source_day)
            source_limit=(source_req.get_required_staff(source_type) if source_type in {ShiftAssignment.DAYTYPE_WEEKEND,ShiftAssignment.DAYTYPE_HOLIDAY}
                          else source_req.maximum_allowed) if source_req else 0
            source_count=ShiftAssignment.objects.filter(shift=source_shift,date=source_day,staff__section_id=section_id,is_deleted=False).count()
            if source_count-len(rows)+len(outgoing)>source_limit:
                raise ValidationError("The source duty cannot accommodate the swap.")
            for row,target,target_day in [(r,shift,day) for r in rows]+[(r,source_shift,source_day) for r in outgoing]:
                row._allow_capacity_override=bool(outgoing)
                row.move_assignment(target_shift=target,target_date=target_day,moved_by=request.user,exclude_assignment_ids=all_ids)
            return JsonResponse({"ok":True,"message":"Duty assignments moved."})
    except (IntegrityError,ValidationError) as error:
        return _json_error("; ".join(error.messages) if isinstance(error,ValidationError) else "A concurrent roster change was detected.",409)


def _can_manage_public_holidays(user):
    return user.is_superuser or user.has_perm("sc.add_shiftassignment") or user.has_perm("sc.change_shiftassignment")


@login_required
@require_GET
def public_holiday_calendar(request):
    if not _can_manage_public_holidays(request.user):
        return _json_error("You do not have permission to manage public holidays.", 403)
    try:
        year = int(request.GET.get("year", ""))
        month = int(request.GET.get("month", ""))
        month_start = date(year, month, 1)
    except (TypeError, ValueError):
        return _json_error("Choose a valid calendar month.")
    month_end = date(year, month, monthrange(year, month)[1])

    holidays = {
        item.date: {
            "date": item.date.isoformat(),
            "name": item.name,
            "notes": item.notes,
            "declared": True,
        }
        for item in PublicHoliday.objects.filter(date__range=(month_start, month_end))
    }
    legacy_dates = ShiftAssignment.objects.filter(
        date__range=(month_start, month_end),
        day_type=ShiftAssignment.DAYTYPE_HOLIDAY,
        is_deleted=False,
    ).values_list("date", flat=True).distinct()
    for holiday_date in legacy_dates:
        holidays.setdefault(holiday_date, {
            "date": holiday_date.isoformat(),
            "name": "Public holiday",
            "notes": "",
            "declared": False,
        })
    return JsonResponse({
        "ok": True,
        "year": year,
        "month": month,
        "holidays": sorted(holidays.values(), key=lambda item: item["date"]),
    })


@login_required
@require_POST
def public_holiday_action(request):
    if not _can_manage_public_holidays(request.user):
        return _json_error("You do not have permission to manage public holidays.", 403)
    data = _json_body(request)
    if data is None:
        return _json_error("The request body is not valid JSON.")
    try:
        holiday_date = date.fromisoformat(str(data.get("date", "")))
    except (TypeError, ValueError):
        return _json_error("Choose a valid public holiday date.")

    action = data.get("action")
    if action not in {"declare", "remove"}:
        return _json_error("Choose whether to declare or remove this public holiday.")

    with transaction.atomic():
        assignment_rows = ShiftAssignment.objects.select_for_update().filter(
            date=holiday_date,
            is_deleted=False,
        )
        holiday = PublicHoliday.objects.select_for_update().filter(date=holiday_date).first()
        if action == "declare":
            name = str(data.get("name") or "Public holiday").strip()[:160] or "Public holiday"
            notes = str(data.get("notes") or "").strip()[:4000]
            if holiday is None:
                holiday, created = PublicHoliday.objects.get_or_create(
                    date=holiday_date,
                    defaults={
                        "name": name,
                        "notes": notes,
                        "declared_by": request.user,
                    },
                )
            else:
                created = False
            if not created:
                holiday.name = name
                holiday.notes = notes
                holiday.declared_by = request.user
                holiday.save(update_fields=("name", "notes", "declared_by", "updated_at"))
            assignment_rows.set_calendar_day_type(ShiftAssignment.DAYTYPE_HOLIDAY)
            message = f"{holiday_date:%A, %d %B %Y} declared as {holiday.name}."
        else:
            if holiday is not None:
                holiday.delete()
            restored_type = (
                ShiftAssignment.DAYTYPE_WEEKEND
                if holiday_date.weekday() >= 5
                else ShiftAssignment.DAYTYPE_WEEKDAY
            )
            assignment_rows.filter(day_type=ShiftAssignment.DAYTYPE_HOLIDAY).set_calendar_day_type(restored_type)
            message = f"{holiday_date:%A, %d %B %Y} removed from public holidays."


    return JsonResponse({
        "ok": True,
        "message": message,
        "date": holiday_date.isoformat(),
        "declared": action == "declare",
    })
