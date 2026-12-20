import logging
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)
_pending = ContextVar("pending_roster_changes", default=None)


def _refresh(changes):
    from weeklytasks.models import WeeklyDutyTask
    from weeklytasks.services.auto_assignment import assign_task
    today = timezone.localdate()
    grouped = {}
    for plant_id, section_id, day in changes:
        if plant_id and section_id and day and day >= today:
            grouped.setdefault((plant_id, section_id), set()).add(day)
    for (plant_id, section_id), days in grouped.items():
        task_ids = WeeklyDutyTask.objects.filter(treatment_plant_id=plant_id, section_id=section_id,
            week__start_date__lte=max(days), week__end_date__gte=min(days)).values_list("pk", flat=True)
        for task_id in task_ids:
            try:
                assign_task(task_id, from_date=today)
            except Exception:
                logger.exception("Could not refresh weekly task %s after a roster change", task_id)


def record_roster_change(plant_id, section_id, day):
    if not plant_id or not section_id or not day:
        return
    changes = _pending.get()
    if changes is not None:
        changes.add((plant_id, section_id, day))
    else:
        transaction.on_commit(lambda: _refresh({(plant_id, section_id, day)}))


@contextmanager
def batch_roster_changes():
    existing = _pending.get()
    if existing is not None:
        yield
        return
    changes = set()
    token = _pending.set(changes)
    try:
        yield
    except BaseException:
        raise
    else:
        if changes:
            transaction.on_commit(lambda: _refresh(changes))
    finally:
        _pending.reset(token)
