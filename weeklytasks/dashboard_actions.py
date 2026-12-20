import json
from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core.plant_section_scope import section_belongs_to_plant, user_plant_section
from sc.models import AnnualLeave, Shift
from accounts.models import CustomUser
from weeklytasks.models import DailyTaskAssignment, WeeklyDutyTask


def _allowed(user, permission):
    return user.is_superuser or user.has_perm(permission)


def _json_body(request):
    try:
        return json.loads(request.body or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _json_error(message, status=400):
    return JsonResponse({"ok": False, "message": message}, status=status)


def _task_queryset(user):
    queryset = WeeklyDutyTask.objects.select_related(
        "week", "week__schedule", "task_template", "section", "treatment_plant"
    )
    if user.is_superuser:
        return queryset
    plant_id, section_id = user_plant_section(user)
    if not plant_id or not section_id:
        return queryset.none()
    return queryset.filter(
        treatment_plant_id=plant_id,
        section_id=section_id,
        week__schedule__treatment_plant_id=plant_id,
        week__schedule__section_id=section_id,
    )


def _assignment_queryset(user):
    queryset = DailyTaskAssignment.objects.select_related(
        "task", "task__week", "task__week__schedule", "task__section", "user", "user__section", "shift"
    )
    if user.is_superuser:
        return queryset
    plant_id, section_id = user_plant_section(user)
    if not plant_id or not section_id:
        return queryset.none()
    return queryset.filter(
        task__treatment_plant_id=plant_id,
        task__section_id=section_id,
        task__week__schedule__treatment_plant_id=plant_id,
        task__week__schedule__section_id=section_id,
        user__assigned_treatment_plant_id=plant_id,
        user__section_id=section_id,
    )


def _weekly_candidate_options(task, *, exclude_assignment_id=None):
    """Collect each eligible analyst's rostered shifts across the whole task week."""
    assigned = DailyTaskAssignment.objects.filter(
        task_id=task.pk,
        date__range=(task.start_date, task.end_date),
    )
    if exclude_assignment_id:
        assigned = assigned.exclude(pk=exclude_assignment_id)
    already_assigned_user_ids = set(assigned.values_list("user_id", flat=True))

    candidates_by_user = {}
    current = task.start_date
    while current <= task.end_date:
        for candidate in task.get_eligible_candidates(current):
            user = candidate["user"]
            if user.pk in already_assigned_user_ids:
                continue
            entry = candidates_by_user.setdefault(user.pk, {
                "user": user,
                "shifts": {},
            })
            for shift in candidate["shifts"]:
                has_conflicting_shift_task = DailyTaskAssignment.objects.filter(
                    user_id=user.pk,
                    date=current,
                    shift__isnull=False,
                ).exclude(shift_id=shift.pk).exists()
                if has_conflicting_shift_task:
                    continue
                entry["shifts"].setdefault(shift.pk, {
                    "shift": shift,
                    "date": current,
                })
        current += timedelta(days=1)

    return sorted(
        (item for item in candidates_by_user.values() if item["shifts"]),
        key=lambda item: (
            item["user"].last_name.casefold(),
            item["user"].first_name.casefold(),
            item["user"].get_username().casefold(),
        ),
    )


@login_required
@require_GET
def task_assignment_options(request):
    if not _allowed(request.user, "weeklytasks.add_dailytaskassignment"):
        return _json_error("You do not have permission to assign weekly tasks.", 403)
    try:
        task_id = int(request.GET.get("task_id", ""))
    except (TypeError, ValueError):
        return _json_error("Choose a valid weekly task.")
    task = _task_queryset(request.user).filter(pk=task_id).first()
    if not task:
        return _json_error("The task is not available in your treatment plant and section.", 404)
    if not section_belongs_to_plant(task.section, task.treatment_plant_id) or not task.section.is_active:
        return _json_error("This task has an inactive or mismatched section.", 409)

    users = []
    for candidate in _weekly_candidate_options(task):
        users.append({
            "id": candidate["user"].pk,
            "name": candidate["user"].get_full_name() or candidate["user"].get_username(),
            "default_shift_id": next(iter(candidate["shifts"].keys()), None),
            "shifts": [
                {
                    "id": item["shift"].pk,
                    "name": item["shift"].name,
                }
                for item in candidate["shifts"].values()
            ],
        })
    return JsonResponse({
        "ok": True,
        "task": task.pk,
        "start_date": task.start_date.isoformat(),
        "end_date": task.end_date.isoformat(),
        "users": users,
    })


@login_required
@require_POST
def task_assignment_action(request):
    data = _json_body(request)
    if data is None:
        return _json_error("The request body is not valid JSON.")
    action = data.get("action")
    if action not in {"add", "move"}:
        return _json_error("Choose an add or move action.")
    permission = "weeklytasks.add_dailytaskassignment" if action == "add" else "weeklytasks.change_dailytaskassignment"
    if not _allowed(request.user, permission):
        return _json_error("You do not have permission to change these task assignments.", 403)
    try:
        target_task_id = int(data.get("task_id", ""))
    except (TypeError, ValueError):
        return _json_error("Choose a valid weekly task.")
    target_task = _task_queryset(request.user).filter(pk=target_task_id).first()
    if not target_task:
        return _json_error("The task is not available in your treatment plant and section.", 404)
    if (
        not section_belongs_to_plant(target_task.section, target_task.treatment_plant_id)
        or not target_task.section.is_active
        or target_task.week.schedule.treatment_plant_id != target_task.treatment_plant_id
        or target_task.week.schedule.section_id != target_task.section_id
    ):
        return _json_error("The task plant and section do not match.", 409)

    try:
        with transaction.atomic():
            if action == "add":
                raw_assignments = data.get("assignments")
                if isinstance(raw_assignments, list):
                    requested = raw_assignments
                else:
                    staff_ids = data.get("staff_ids")
                    if not isinstance(staff_ids, list):
                        staff_ids = [data.get("user_id")]
                    shift_ids = data.get("shift_ids")
                    if not isinstance(shift_ids, dict):
                        shift_ids = {}
                    requested = [
                        {
                            "user_id": user_id,
                            "shift_id": shift_ids.get(str(user_id), data.get("shift_id")),
                        }
                        for user_id in staff_ids
                    ]
                if not requested:
                    return _json_error("Select at least one staff member.")

                selections = []
                for item in requested:
                    if not isinstance(item, dict):
                        return _json_error("Each staff selection must identify a staff member.")
                    try:
                        user_id = int(item.get("user_id", item.get("staff_id", "")))
                    except (TypeError, ValueError):
                        return _json_error("Choose a valid staff member.")
                    try:
                        shift_id = int(item.get("shift_id")) if item.get("shift_id") not in (None, "") else None
                    except (TypeError, ValueError):
                        return _json_error("Choose a valid rostered shift.")
                    selections.append((user_id, shift_id))
                selected_ids = [user_id for user_id, _ in selections]
                if len(selected_ids) != len(set(selected_ids)):
                    return _json_error("Select each staff member only once.")

                staff_by_id = {
                    person.pk: person
                    for person in CustomUser.objects.select_for_update().filter(
                        pk__in=selected_ids,
                        is_active=True,
                        assigned_treatment_plant_id=target_task.treatment_plant_id,
                        section_id=target_task.section_id,
                    ).order_by("pk")
                }
                if len(staff_by_id) != len(selected_ids):
                    return _json_error("One or more staff members no longer belong to this plant and section.", 409)

                candidate_by_id = {
                    item["user"].pk: item
                    for item in _weekly_candidate_options(target_task)
                }
                prepared = []
                for user_id, shift_id in selections:
                    candidate = candidate_by_id.get(user_id)
                    shift_option = candidate["shifts"].get(shift_id) if candidate and shift_id else None
                    if candidate and not shift_option:
                        shift_option = next(iter(candidate["shifts"].values()), None)
                    if not shift_option:
                        staff_name = staff_by_id[user_id].get_full_name() or staff_by_id[user_id].get_username()
                        return _json_error(
                            f"{staff_name} or the selected shift is no longer available in this weekly window.",
                            409,
                        )
                    prepared.append((staff_by_id[user_id], shift_option))

                # Resolve every selected staff/shift pair before writing. The
                # enclosing transaction rolls the crew back if any model-level
                # eligibility check fails during creation.
                created = []
                for staff, shift_option in prepared:
                    assignment = DailyTaskAssignment.create_assignment(
                        task=target_task,
                        user=staff,
                        date=shift_option["date"],
                        shift=shift_option["shift"],
                        remarks=f"Assigned from the weekly schedule by {request.user.get_username()}.",
                        created_by=request.user,
                    )
                    created.append(assignment)
                assignment = created[0]
            else:
                try:
                    assignment_id = int(data.get("assignment_id", ""))
                except (TypeError, ValueError):
                    return _json_error("Choose a valid assignment to move.")
                # The queryset joins the nullable SC shift FK with
                # select_related(). Lock only the weekly assignment row;
                # PostgreSQL cannot apply FOR UPDATE to the nullable side of
                # that outer join.
                assignment = (
                    _assignment_queryset(request.user)
                    .select_for_update(of=("self",))
                    .filter(pk=assignment_id)
                    .first()
                )
                if not assignment:
                    return _json_error("The assignment was not found in your treatment plant and section.", 404)
                if assignment.task_id == target_task.pk:
                    return JsonResponse({
                        "ok": True,
                        "message": "This analyst is already assigned to that weekly task.",
                        "assignment_id": assignment.pk,
                    })

                try:
                    requested_shift_id = int(data.get("shift_id") or assignment.shift_id or "")
                except (TypeError, ValueError):
                    requested_shift_id = None
                candidate = next((
                    item for item in _weekly_candidate_options(
                        target_task,
                        exclude_assignment_id=assignment.pk,
                    )
                    if item["user"].pk == assignment.user_id
                ), None)
                if not candidate:
                    return _json_error("The analyst already has this weekly task or is not available in the target week.", 409)
                shift_option = candidate["shifts"].get(requested_shift_id) if requested_shift_id else None
                if not shift_option:
                    shift_option = next(iter(candidate["shifts"].values()), None)
                if not shift_option:
                    return _json_error("No rostered shift is available for this analyst in the target week.", 409)

                # Move the weekly assignment to an eligible roster date in the
                # destination week while keeping the analyst's shift context.
                note = f"Moved on the weekly schedule by {request.user.get_username()} at {timezone.localtime():%Y-%m-%d %H:%M}."
                assignment.move_assignment(
                    target_task=target_task,
                    target_date=shift_option["date"],
                    shift=shift_option["shift"],
                    moved_by=request.user,
                    remarks=note,
                )
            return JsonResponse({
                "ok": True,
                "message": (
                    f"{len(created)} staff members assigned to the weekly task."
                    if action == "add" and len(created) > 1
                    else "Weekly task assignment updated."
                ),
                "assignment_id": assignment.pk,
                "task_id": assignment.task_id,
                "user_id": assignment.user_id,
                "user": assignment.user.get_full_name() or assignment.user.get_username(),
                "shift": assignment.shift.name if assignment.shift else "",
                "assignments": [
                    {
                        "assignment_id": item.pk,
                        "user_id": item.user_id,
                        "user": item.user.get_full_name() or item.user.get_username(),
                        "shift": item.shift.name if item.shift else "",
                        "date": item.date.isoformat(),
                    }
                    for item in created
                ] if action == "add" else [],
            })
    except (IntegrityError, ValidationError) as error:
        if isinstance(error, ValidationError):
            detail = "; ".join(error.messages)
        else:
            detail = "This analyst already has a conflicting weekly task or shift assignment."
        return _json_error(detail, 409)
