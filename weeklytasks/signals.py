import logging

from django.db import transaction
from django.db.models.signals import post_save, pre_save, post_delete
from django.dispatch import receiver

from weeklytasks.models import MonthlyDutySchedule, WeeklyDutyTask


logger = logging.getLogger(__name__)


@receiver(post_save, sender=MonthlyDutySchedule)
def populate_monthly_duty_weeks(sender, instance, raw=False, **kwargs):
    if raw:
        return
    from weeklytasks.services.duty_week_sync import ensure_duty_weeks

    try:
        ensure_duty_weeks(instance.pk)
    except Exception:
        logger.exception("Could not populate duty weeks for weekly schedule %s", instance.pk)


@receiver(post_save, sender="sc.MonthlyDutyRoster")
def queue_shift_control_schedule_sync(sender, instance, raw=False, **kwargs):
    if raw:
        return
    roster_id = instance.pk

    def sync():
        from weeklytasks.services.duty_week_sync import sync_shift_control_roster

        try:
            sync_shift_control_roster(roster_id)
        except Exception:
            logger.exception("Could not synchronize weekly duty weeks from Shift Control roster %s", roster_id)

    transaction.on_commit(sync)


@receiver(post_save, sender=WeeklyDutyTask)
def queue_weekly_task_assignment(sender, instance, raw=False, **kwargs):
    if raw:
        return
    task_id = instance.pk

    def assign():
        from weeklytasks.services.auto_assignment import assign_task

        try:
            assign_task(task_id)
        except Exception:
            logger.exception("Could not queue automatic assignment for weekly task %s", task_id)

    transaction.on_commit(assign)


@receiver(pre_save, sender="sc.ShiftAssignment")
def remember_previous_roster_scope(sender, instance, raw=False, **kwargs):
    if raw or not instance.pk:
        return
    instance._previous_roster_scope = sender.objects.filter(pk=instance.pk).values_list(
        "shift__treatment_plant_id", "staff__section_id", "date").first()


@receiver(post_save, sender="sc.ShiftAssignment")
def sync_tasks_after_roster_save(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw:
        return
    relevant = {"staff", "staff_id", "shift", "shift_id", "date", "is_deleted",
                "temp_supervisor", "temp_supervisor_id", "temp_supervisor_start", "temp_supervisor_end"}
    if update_fields is not None and not relevant.intersection(update_fields):
        return
    from weeklytasks.services.roster_sync import record_roster_change
    previous = getattr(instance, "_previous_roster_scope", None)
    if previous:
        record_roster_change(*previous)
    if instance.shift_id and instance.staff_id:
        record_roster_change(instance.shift.treatment_plant_id, instance.staff.section_id, instance.date)


@receiver(post_delete, sender="sc.ShiftAssignment")
def sync_tasks_after_roster_delete(sender, instance, **kwargs):
    from weeklytasks.services.roster_sync import record_roster_change
    if instance.shift_id and instance.staff_id:
        record_roster_change(instance.shift.treatment_plant_id, instance.staff.section_id, instance.date)
