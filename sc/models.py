#sc/models.py
from __future__ import annotations
import threading
from datetime import  timedelta as py_timedelta
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.fields import GenericForeignKey
from typing import Optional, List, Dict, Tuple
from django.db import models, transaction
from django.db.models import Count
from calendar import monthrange
from django.contrib.auth import get_user_model
from collections import defaultdict
from typing import List, Optional
from django.utils import timezone
from core.plant_section_scope import section_belongs_to_plant
from t.models import TreatmentPlant
from inventory.models import (Equipment, Status)
from django.conf import settings
from datetime import datetime, date, time, timedelta
from django.core.exceptions import ValidationError
from django.db import models
from django.contrib.postgres.fields import DateTimeRangeField

INCHARGE_GROUPS = (
    "CHEMIST OFFICER",
    "QUALITY ASSURANCE MANAGER",
    "QUALITY ASSURANCE CO-ORDINATOR",
    "PRODUCTION MANAGER",
    "TREATMENT WORKS CO-ORDINATOR",
    "TREATMENT WORKS OFFICER",
    "MAINTENANCE SUPERVISOR",
    "STORES SUPERVISOR",
    "WSP CO-ORDINATOR",
)


def is_user_incharge(user, section_id=None, section=None) -> bool:
    """Returns True if the user is a section incharge / overall supervisor."""
    if not user:
        return False
    sec_id = section_id or (section.pk if hasattr(section, "pk") else section)
    if sec_id and getattr(user, "section_id", None) != sec_id:
        return False
    groups = set(user.groups.values_list("name", flat=True))
    return bool(groups.intersection(INCHARGE_GROUPS))


def is_user_temporarily_supervising(user_id, target_date, at=None) -> bool:
    """Whether the user currently has a temporary supervisor duty on this date."""
    if not user_id or not target_date:
        return False
    at = at or timezone.now()
    return ShiftAssignment.objects.filter(
        temp_supervisor_id=getattr(user_id, "pk", user_id),
        date=target_date,
        is_deleted=False,
        temp_supervisor_start__lte=at,
        temp_supervisor_end__gt=at,
    ).exists()


class SafeDateTimeRangeField(DateTimeRangeField):
    """PostgreSQL timestamp range field used by weekly shift assignments."""
    def get_placeholder(self, value, compiler, connection):
        return '%s::tstzrange'

User = get_user_model()

# -------------------------------
_STATUS_CACHE: Dict[str, Status] = {}
_STATUS_CACHE_LOCK = threading.Lock()
_STATUS_CACHE_TTL = 60  # seconds
_STATUS_CACHE_TS: Dict[str, float] = {}


def get_status_by_name(name: str) -> Optional[Status]:
    """Retrieve Status by name with cache and TTL."""
    if not name:
        return None
    key = name.strip().lower()
    now_ts = timezone.now().timestamp()
    with _STATUS_CACHE_LOCK:
        if key in _STATUS_CACHE and now_ts - _STATUS_CACHE_TS.get(key, 0) < _STATUS_CACHE_TTL:
            return _STATUS_CACHE[key]
    status = Status.objects.filter(name__iexact=name).first()
    if status:
        with _STATUS_CACHE_LOCK:
            _STATUS_CACHE[key] = status
            _STATUS_CACHE_TS[key] = now_ts
    return status

def invalidate_status_cache(name: Optional[str] = None) -> None:
    """Invalidate cache optionally for a single name."""
    with _STATUS_CACHE_LOCK:
        if name:
            key = name.strip().lower()
            _STATUS_CACHE.pop(key, None)
            _STATUS_CACHE_TS.pop(key, None)
        else:
            _STATUS_CACHE.clear()
            _STATUS_CACHE_TS.clear()

# -------------------------------
# Audit Mixin
# -------------------------------
TRACKED_MODELS: set[str] = set()

class AuditMixin:
    """Add as a base for models you want audited manually."""
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        try:
            TRACKED_MODELS.add(cls._meta.model_name)
        except Exception:
            pass

    @staticmethod
    def create_audit(
        user: Optional[settings.AUTH_USER_MODEL],
        action: str,
        instance: models.Model,
        before: Optional[dict] = None,
        after: Optional[dict] = None
    ) -> None:
        ct = ContentType.objects.get_for_model(instance.__class__)
        AuditLog.objects.create(
            user=user,
            action=action,
            content_type=ct,
            object_id=str(getattr(instance, "pk", "")),
            object_repr=str(instance)[:512],
            changes={"before": before, "after": after} if (before or after) else None,
        )

# -------------------------------
# AuditLog
# -------------------------------
class AuditLog(models.Model):
    ACTION_CHOICES = [("create", "Create"), ("update", "Update"), ("delete", "Delete")]

    timestamp: datetime = models.DateTimeField(auto_now_add=True)
    user: Optional[settings.AUTH_USER_MODEL] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="sc_audit_logs"
    )
    action: str = models.CharField(max_length=10, choices=ACTION_CHOICES)
    content_type: ContentType = models.ForeignKey(ContentType, on_delete=models.CASCADE, related_name="sc_audit_logs")
    object_id: str = models.CharField(max_length=255)
    content_object: GenericForeignKey = GenericForeignKey("content_type", "object_id")
    object_repr: str = models.CharField(max_length=512)
    changes: Optional[dict] = models.JSONField(blank=True, null=True)

    class Meta:
        ordering = ["-timestamp"]
        verbose_name = "Audit Log"
        verbose_name_plural = "Audit Logs"

    def __str__(self) -> str:
        return f"[{self.timestamp}] {self.action.upper()} {self.content_type.app_label}.{self.content_type.model}({self.object_id})"

# -------------------------------
# SoftDeleteMixin
# -------------------------------
class SoftDeleteQuerySet(models.QuerySet):
    def active(self) -> models.QuerySet:
        return self.filter(is_deleted=False)

class SoftDeleteMixin(models.Model):
    is_deleted: bool = models.BooleanField(default=False)
    deleted_at: Optional[datetime] = models.DateTimeField(null=True, blank=True)

    objects: SoftDeleteQuerySet = SoftDeleteQuerySet.as_manager()

    class Meta:
        abstract = True

    def delete(self, using=None, keep_parents=False) -> None:
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.save(update_fields=['is_deleted', 'deleted_at'])

# -------------------------------
# Shift Manager
# -------------------------------
class ShiftQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Update shifts individually so roster and scheduling rules can be validated.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Create shifts individually so scheduling rules can be validated.")

    def delete(self):
        if ShiftAssignment.objects.filter(
            shift_id__in=self.values("pk"),
            is_deleted=False,
        ).exists():
            raise ValidationError("Move or remove active roster assignments before deleting a shift.")
        return super().delete()


class ShiftManager(models.Manager.from_queryset(ShiftQuerySet)):
    def active(self) -> models.QuerySet:
        return self.get_queryset().filter(is_deleted=False)

    def for_treatment_plant(self, tp: TreatmentPlant) -> models.QuerySet:
        return self.active().filter(treatment_plant=tp)

# -------------------------------
# MonthlyDutyRosterManager
# -------------------------------
class MonthlyDutyRosterManager(models.Manager):
    def for_month_year(self, month: int, year: int, treatment_plant: Optional[TreatmentPlant] = None) -> models.QuerySet:
        qs = self.get_queryset().filter(month=month, year=year)
        if treatment_plant:
            qs = qs.filter(treatment_plant=treatment_plant)
        return qs

# ==========================================================
# SHIFT
# ==========================================================

def _minutes(t):
    return t.hour * 60 + t.minute


class Shift(SoftDeleteMixin, models.Model):
    name = models.CharField(max_length=50)
    start_time = models.TimeField()
    end_time = models.TimeField()
    handover_time = models.TimeField(
        null=True,
        blank=True,)
    takeover_time = models.TimeField(
        null=True,
        blank=True,)
    treatment_plant = models.ForeignKey(
        TreatmentPlant,
        on_delete=models.CASCADE,
        related_name="shifts",
    )

    time_range = SafeDateTimeRangeField(
        null=True,
        blank=True,
        editable=False,
    )

    objects = ShiftManager()

    class Meta:
        ordering = [
            "treatment_plant",
            "start_time",
        ]

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "treatment_plant",
                    "name",
                ],
                name="unique_shift_name_per_plant",
            ),
        ]

    def __str__(self):
        return (
            f"{self.name} "
            f"({self.start_time:%H:%M}"
            f" → "
            f"{self.end_time:%H:%M})"
        )

    @property
    def is_overnight(self):
        return self.end_time <= self.start_time

    @property
    def extends_past_midnight(self):
        return self.is_overnight and self.end_time > time(0, 0)

    @property
    def duration(self):
        start = datetime.combine(date.today(), self.start_time)
        end = datetime.combine(date.today(), self.end_time)

        if self.is_overnight:
            end += timedelta(days=1)

        return end - start

    @classmethod
    def get_shift_for_time(
            cls,
            sample_time,
            treatment_plant=None,
    ):

        qs = cls.objects.active()

        if treatment_plant:
            qs = qs.filter(
                treatment_plant=treatment_plant
            )

        if isinstance(sample_time, datetime):

            if timezone.is_aware(sample_time):
                current_datetime = timezone.localtime(sample_time)
            else:
                current_datetime = timezone.make_aware(sample_time)

            current_time = current_datetime.time()

        else:
            current_time = sample_time

        shifts = list(
            qs.order_by(
                "start_time"
            )
        )

        for shift in shifts:

            start = shift.start_time
            end = shift.end_time

            # ------------------------------
            # Normal shift
            # Example:
            # 08:00 - 16:00
            # ------------------------------
            if not shift.is_overnight:

                if start <= current_time < end:
                    return shift


            # ------------------------------
            # Overnight shift
            # Example:
            # 16:00 - 00:00
            # 22:00 - 06:00
            # ------------------------------
            else:

                if (
                        current_time >= start
                        or
                        current_time < end
                ):
                    return shift

        return None

    @classmethod
    def get_shift_map(
            cls,
            times,
            treatment_plant=None,
    ):

        qs = cls.objects.active()

        if treatment_plant:
            qs = qs.filter(
                treatment_plant=treatment_plant
            )

        shifts = list(qs)

        mapping = {}

        for item in times:

            if isinstance(item, datetime):

                if timezone.is_aware(item):
                    current_time = timezone.localtime(item).time()
                else:
                    current_time = item.time()

            else:
                current_time = item

            mapping[item] = None

            for shift in shifts:

                start = shift.start_time
                end = shift.end_time

                if not shift.is_overnight:

                    if start <= current_time < end:
                        mapping[item] = shift
                        break


                else:

                    if (
                            current_time >= start
                            or
                            current_time < end
                    ):
                        mapping[item] = shift
                        break

        return mapping


    def _minutes(t):
        return (
                t.hour * 60
                +
                t.minute
        )

    def clean(self):

        if self.pk and self.treatment_plant_id:
            previous_plant_id = type(self).objects.filter(pk=self.pk).values_list(
                "treatment_plant_id", flat=True
            ).first()
            if previous_plant_id and previous_plant_id != self.treatment_plant_id:
                if ShiftAssignment.objects.filter(shift_id=self.pk, is_deleted=False).exists():
                    raise ValidationError({
                        "treatment_plant": "Move or remove active roster assignments before changing a shift's treatment plant."
                    })
                requirements = ShiftSectionRequirement.objects.filter(shift_id=self.pk).select_related("section")
                if any(
                    not section_belongs_to_plant(requirement.section, self.treatment_plant_id)
                    for requirement in requirements
                ):
                    raise ValidationError({
                        "treatment_plant": "Update or remove shift section requirements before changing to a plant that does not include their sections."
                    })

        if self.is_deleted and self.pk and ShiftAssignment.objects.filter(
            shift_id=self.pk,
            is_deleted=False,
        ).exists():
            raise ValidationError({
                "is_deleted": "Remove active roster assignments before deactivating this shift."
            })

        if self.start_time == self.end_time:
            raise ValidationError(
                "Start and end time cannot be identical."
            )

        start = _minutes(self.start_time)
        end = _minutes(self.end_time)

        if end <= start:
            end += 1440

        for other in (
                Shift.objects.active()
                        .filter(
                    treatment_plant=self.treatment_plant
                )
                        .exclude(pk=self.pk)
        ):

            other_start = _minutes(
                other.start_time
            )

            other_end = _minutes(
                other.end_time
            )

            if other_end <= other_start:
                other_end += 1440

            ranges = [
                (start, end),
                (other_start, other_end),
                (other_start + 1440, other_end + 1440),
            ]

            if any(
                    a < d and c < b
                    for a, b in [(start, end)]
                    for c, d in [
                        (other_start, other_end),
                        (other_start + 1440, other_end + 1440),
                    ]
            ):
                raise ValidationError(
                    f"Shift overlaps with '{other.name}'."
                )

    def save(self, *args, **kwargs):

        self.full_clean()

        start = datetime.combine(
            date.today(),
            self.start_time,
        )

        end = datetime.combine(
            date.today(),
            self.end_time,
        )
        if self.is_overnight:
            end += timedelta(days=1)

        from django.db import connection
        if connection.vendor == 'postgresql':
            self.time_range = (start, end)
        else:
            self.time_range = None

        super().save(*args, **kwargs)

    def get_requirement(self, section):

        return self.section_requirements.filter(
            section=section
        ).first()

    def get_required_staff(
        self,
        section,
        day_type,
    ):

        requirement = self.get_requirement(section)

        if requirement is None:
            return 0

        return requirement.get_required_staff(
            day_type
        )

    def get_window(self, assignment_date: date) -> tuple[datetime, datetime]:
        """Returns the start and end datetime for this shift on a specific date."""
        start_dt = datetime.combine(assignment_date, self.start_time)
        end_dt = datetime.combine(assignment_date, self.end_time)
        if self.is_overnight:
            end_dt += timedelta(days=1)
        return start_dt, end_dt

    def overlaps_with(self, assignment_date: date, other_shift, other_date: date) -> bool:
        """Determines if this shift overlaps in time with another shift on specified dates."""
        start1, end1 = self.get_window(assignment_date)
        start2, end2 = other_shift.get_window(other_date)
        return max(start1, start2) < min(end1, end2)

    def check_staff_conflict(
        self,
        staff_id: int,
        assignment_date: date,
        exclude_assignment_id: Optional[int] = None,
        exclude_assignment_ids=None,
    ) -> tuple[bool, Optional[str]]:
        """
        Gates shift logic directly from models.py:
        1. Total shift hours in a single day cannot exceed 8 hours.
        2. A staff member can only work in one shift per day and cannot work across shifts on that date.
        3. If staff completed an overnight shift yesterday extending into today, they cannot work today.
        4. If this shift is overnight, it extends into tomorrow; staff cannot work another shift tomorrow.
        5. Adjacent shift window time overlap check.
        """
        shift_duration = self.duration
        if shift_duration and (shift_duration.total_seconds() / 3600.0) > 8.0:
            return True, (
                f"A user can only work for 8 hours in a single day. "
                f"{self.name} duration is {shift_duration.total_seconds() / 3600.0:.1f} hours."
            )

        excluded_assignment_ids = set(exclude_assignment_ids or ())
        if exclude_assignment_id:
            excluded_assignment_ids.add(exclude_assignment_id)

        def exclude_mutable_assignments(queryset):
            if excluded_assignment_ids:
                return queryset.exclude(pk__in=excluded_assignment_ids)
            return queryset

        # 1. Staff cannot work across shifts on the same day (must only work in one shift)
        same_day_assignments = exclude_mutable_assignments(ShiftAssignment.objects.filter(
            staff_id=staff_id,
            date=assignment_date,
            is_deleted=False,
            shift__is_deleted=False,
        ))
        existing_same_day = same_day_assignments.select_related("shift").first()
        if existing_same_day:
            return True, (
                f"A staff member can appear only once on the roster per day and cannot work across shifts. "
                f"Staff is already assigned to {existing_same_day.shift.name} on {assignment_date:%Y-%m-%d}."
            )

        same_day_supervisory_duties = exclude_mutable_assignments(ShiftAssignment.objects.filter(
            date=assignment_date,
            is_deleted=False,
            shift__is_deleted=False,
        ).filter(
            models.Q(supervisor_id=staff_id)
            | models.Q(temp_supervisor_id=staff_id)
            | models.Q(handover_to_id=staff_id)
        ).exclude(shift_id=self.pk))
        existing_supervisory_duty = same_day_supervisory_duties.select_related("shift").first()
        if existing_supervisory_duty:
            return True, (
                f"A staff member can work only one shift per day. They already supervise "
                f"{existing_supervisory_duty.shift.name} on {assignment_date:%Y-%m-%d}."
            )

        # 2. Check if staff worked an overnight shift yesterday extending into today
        yesterday = assignment_date - timedelta(days=1)
        yesterday_assignments = exclude_mutable_assignments(ShiftAssignment.objects.filter(
            date=yesterday,
            is_deleted=False,
            shift__is_deleted=False,
        ).filter(
            models.Q(staff_id=staff_id)
            | models.Q(supervisor_id=staff_id)
            | models.Q(temp_supervisor_id=staff_id)
            | models.Q(handover_to_id=staff_id)
        ))
        for prev in yesterday_assignments.select_related("shift"):
            if prev.shift.extends_past_midnight:
                return True, (
                    f"A user can only work for 8 hours in a single day and cannot work across shifts. "
                    f"Staff already completed an overnight shift ({prev.shift.name}) extending into {assignment_date:%Y-%m-%d}."
                )

        # 3. If current shift is overnight, it extends into tomorrow; staff cannot work another shift tomorrow
        if self.extends_past_midnight:
            tomorrow = assignment_date + timedelta(days=1)
            tomorrow_assignments = exclude_mutable_assignments(ShiftAssignment.objects.filter(
                date=tomorrow,
                is_deleted=False,
                shift__is_deleted=False,
            ).filter(
                models.Q(staff_id=staff_id) | models.Q(supervisor_id=staff_id)
                | models.Q(temp_supervisor_id=staff_id) | models.Q(handover_to_id=staff_id)
            ))
            first_tomorrow = tomorrow_assignments.select_related("shift").first()
            if first_tomorrow:
                return True, (
                    f"A user can only work for 8 hours in a single day. "
                    f"This overnight shift extends into {tomorrow:%Y-%m-%d}, where staff is already assigned to {first_tomorrow.shift.name}."
                )

        # 4. Adjacent window overlap
        adjacent_assignments = exclude_mutable_assignments(ShiftAssignment.objects.filter(
            date__range=(assignment_date - timedelta(days=1), assignment_date + timedelta(days=1)),
            is_deleted=False,
            shift__is_deleted=False,
        ).filter(
            models.Q(staff_id=staff_id) | models.Q(supervisor_id=staff_id)
            | models.Q(temp_supervisor_id=staff_id) | models.Q(handover_to_id=staff_id)
        ).exclude(date=assignment_date, shift_id=self.pk))
        for other in adjacent_assignments.select_related("shift"):
            if self.overlaps_with(assignment_date, other.shift, other.date):
                return True, f"Shift overlaps in time with {other.shift.name} on {other.date:%Y-%m-%d}."

        return False, None

    def is_staff_eligible(
        self,
        staff,
        assignment_date: date,
        section=None,
        exclude_assignment_id: Optional[int] = None,
        exclude_assignment_ids=None,
    ) -> tuple[bool, Optional[str]]:
        """
        Validates if staff member is eligible to be assigned to this shift on assignment_date.
        Gated by: active status, plant scope, section requirement, leave/unavailability, conflict checks.
        """
        if not staff.is_active:
            return False, f"Staff member '{staff.get_username()}' is inactive."
        if self.is_deleted:
            return False, "Assignments cannot be made to an inactive shift."

        if is_user_incharge(staff, section=section or staff.section_id):
            return False, f"Staff member '{staff.get_username()}' is the section incharge and is not assigned to shifts."

        target_section_id = section.pk if hasattr(section, "pk") else (section or staff.section_id)
        if staff.assigned_treatment_plant_id != self.treatment_plant_id:
            return False, "The staff member and shift must belong to the same treatment plant."
        if not target_section_id or staff.section_id != target_section_id:
            return False, "The staff member does not belong to the target section."
        if not section_belongs_to_plant(staff.section, self.treatment_plant_id):
            return False, "The staff member's section must belong to the shift's treatment plant."

        req_exists = self.section_requirements.filter(
            section_id=target_section_id,
            section__is_active=True,
        ).exists()
        if not req_exists:
            try:
                ShiftSectionRequirement.objects.get_or_create(
                    shift=self,
                    section_id=target_section_id,
                    defaults={
                        "minimum_required": 1,
                        "preferred_required": 2,
                        "maximum_allowed": 20,
                    }
                )
                req_exists = True
            except Exception:
                pass
        if not req_exists:
            return False, "The shift must be configured for the staff member's assigned section."

        if AnnualLeave.is_unavailable(staff.pk, assignment_date):
            return False, "This staff member is marked on annual leave or off duty for the selected date."

        if AnnualLeave.objects.filter(
            staff_id=staff.pk,
            status=AnnualLeave.STATUS_IN_CHARGE,
            start_date__lte=assignment_date,
            end_date__gte=assignment_date,
        ).exists():
            return False, "This staff member is marked in charge and is exempt from routine shift work."

        if is_user_temporarily_supervising(staff.pk, assignment_date):
            return False, "This staff member is temporarily supervising and is exempt from routine shift work."

        has_conflict, reason = self.check_staff_conflict(
            staff.pk,
            assignment_date,
            exclude_assignment_id=exclude_assignment_id,
            exclude_assignment_ids=exclude_assignment_ids,
        )
        if has_conflict:
            return False, reason

        return True, None

    def get_available_staff(
        self,
        assignment_date: date,
        section=None,
        exclude_assignment_id: Optional[int] = None,
    ):
        """
        Returns a list of CustomUser instances available to be assigned to this shift
        on assignment_date within the specified section.
        """
        User = get_user_model()
        qs = User.objects.filter(
            is_active=True,
            assigned_treatment_plant_id=self.treatment_plant_id,
        )
        target_section_id = section.pk if hasattr(section, "pk") else section
        if target_section_id:
            qs = qs.filter(section_id=target_section_id)

        candidates = []
        for staff in qs.order_by("last_name", "first_name", "username"):
            is_eligible, _ = self.is_staff_eligible(
                staff, assignment_date, section=section, exclude_assignment_id=exclude_assignment_id
            )
            if is_eligible:
                candidates.append(staff)
        return candidates

    def can_accept_assignment(self, section, assignment_date, day_type=None, exclude_assignment_id=None):
        section_id = section.pk if hasattr(section, "pk") else section
        requirement = self.get_requirement(section_id)
        if not requirement or not requirement.section.is_active:
            return False, "This shift is not configured for the selected section."
        if not section_belongs_to_plant(requirement.section, self.treatment_plant_id):
            return False, "The section is not available to this treatment plant."
        actual_type = ShiftAssignment.determine_day_type(assignment_date)
        limit = (requirement.get_required_staff(actual_type) if actual_type in
                 (ShiftAssignment.DAYTYPE_WEEKEND, ShiftAssignment.DAYTYPE_HOLIDAY)
                 else requirement.maximum_allowed)
        rows = ShiftAssignment.objects.filter(shift=self, date=assignment_date,
            staff__section_id=section_id, is_deleted=False)
        if exclude_assignment_id:
            rows = rows.exclude(pk=exclude_assignment_id)
        if rows.count() >= limit:
            return False, f"Staffing limit ({limit}) reached for {self.name} on {assignment_date:%d %b}."
        return True, None


class ShiftSectionRequirementQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Update shift section requirements individually so active roster limits can be validated.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Create shift section requirements individually so their scope can be validated.")

    def delete(self):
        with transaction.atomic():
            requirement_scopes = list(
                self.select_for_update().values("pk", "shift_id", "section_id")
            )
            for scope in requirement_scopes:
                if ShiftAssignment.objects.filter(
                    shift_id=scope["shift_id"],
                    staff__section_id=scope["section_id"],
                    is_deleted=False,
                ).exists():
                    raise ValidationError(
                        "Move or remove active assignments before deleting a shift section requirement."
                    )
            return super().delete()


class ShiftSectionRequirement(models.Model):
    objects = ShiftSectionRequirementQuerySet.as_manager()

    shift = models.ForeignKey(
        Shift,
        on_delete=models.CASCADE,
        related_name="section_requirements",
    )

    section = models.ForeignKey(
        "core.Section",
        on_delete=models.CASCADE,
        related_name="shift_requirements",)
    weekday_required = models.PositiveSmallIntegerField(default=1,)
    weekend_required = models.PositiveSmallIntegerField(default=1,)
    holiday_required = models.PositiveSmallIntegerField(default=1,)
    minimum_required = models.PositiveSmallIntegerField(default=1,)
    preferred_required = models.PositiveSmallIntegerField(default=1,)
    maximum_allowed = models.PositiveSmallIntegerField(default=20,)
    class Meta:
        ordering = [ "shift","section", ]

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "shift",
                    "section",
                ],
                name="unique_shift_section_requirement",
            ),
        ]

    def __str__(self):

        return (
            f"{self.shift.name} - "
            f"{self.section}"
        )

    def get_required_staff(self, day_type):
        targets = {ShiftAssignment.DAYTYPE_WEEKDAY: self.weekday_required,
                   ShiftAssignment.DAYTYPE_WEEKEND: self.weekend_required,
                   ShiftAssignment.DAYTYPE_HOLIDAY: self.holiday_required}
        return max(self.minimum_required, targets.get(day_type, self.weekday_required))

    def is_understaffed(
        self,
        assigned_count,
        day_type,
    ):

        return (
            assigned_count <
            self.get_required_staff(day_type)
        )

    def is_overstaffed(
        self,
        assigned_count,
        day_type=None,
    ):
        limit = (
            self.get_required_staff(day_type)
            if day_type in {
                ShiftAssignment.DAYTYPE_WEEKEND,
                ShiftAssignment.DAYTYPE_HOLIDAY,
            }
            else self.maximum_allowed
        )
        return assigned_count > limit

    def has_optimal_staff(
        self,
        assigned_count,
        day_type=None,
    ):
        if day_type in {
            ShiftAssignment.DAYTYPE_WEEKEND,
            ShiftAssignment.DAYTYPE_HOLIDAY,
        }:
            return assigned_count == self.get_required_staff(day_type)
        return self.get_required_staff(day_type) <= assigned_count <= self.maximum_allowed

    def get_staffing_status(self, assigned_count: int, day_type: str) -> str:
        """Returns staffing status: empty, understaffed, optimal, or overstaffed."""
        if assigned_count == 0:
            return "empty"
        if self.is_overstaffed(assigned_count, day_type=day_type):
            return "overstaffed"
        if self.is_understaffed(assigned_count, day_type):
            return "understaffed"
        return "optimal"

    def clean(self):
        super().clean()
        errors = {}

        if self.shift_id and self.section_id:
            shift_plant_id = self.shift.treatment_plant_id
            if self.shift.is_deleted:
                errors["shift"] = "An inactive shift cannot have an active section requirement."
            if not section_belongs_to_plant(self.section, shift_plant_id):
                errors["section"] = "The section must be available to the shift's treatment plant."
            if not self.section.is_active:
                errors["section"] = "An inactive section cannot have an active shift requirement."

        if self.weekday_required > self.maximum_allowed:
            errors["weekday_required"] = "Weekday staffing cannot exceed the maximum allowed."
        if self.minimum_required > self.maximum_allowed:
            errors["minimum_required"] = "Minimum staffing cannot exceed the maximum allowed."
        if self.preferred_required < self.minimum_required:
            errors["preferred_required"] = "Preferred staffing cannot be below the minimum required."
        if self.preferred_required > self.maximum_allowed:
            errors["preferred_required"] = "Preferred staffing cannot exceed the maximum allowed."
        if self.weekend_required > self.maximum_allowed:
            errors["weekend_required"] = "Weekend staffing cannot exceed the maximum allowed."
        if self.holiday_required > self.maximum_allowed:
            errors["holiday_required"] = "Holiday staffing cannot exceed the maximum allowed."

        # Creating or editing a requirement must not leave any roster date outside its limits.
        if self.shift_id and self.section_id and not errors:
            existing_rows = ShiftAssignment.objects.filter(
                shift_id=self.shift_id,
                staff__section_id=self.section_id,
                is_deleted=False,
            ).values("date", "day_type").annotate(assigned_count=Count("pk"))
            cell_counts = {}
            for row in existing_rows:
                cell_date = row["date"]
                if row["day_type"] not in {choice for choice, _label in ShiftAssignment.DAYTYPE_CHOICES}:
                    errors["maximum_allowed"] = f"Roster cell {cell_date:%Y-%m-%d} has an invalid duty day type."
                cell_counts[cell_date] = cell_counts.get(cell_date, 0) + row["assigned_count"]

            for cell_date, assigned_count in cell_counts.items():
                day_type = ShiftAssignment.determine_day_type(cell_date)
                cell_limit = (
                    self.get_required_staff(day_type)
                    if day_type in {
                        ShiftAssignment.DAYTYPE_WEEKEND,
                        ShiftAssignment.DAYTYPE_HOLIDAY,
                    }
                    else self.maximum_allowed
                )
                limit_field = "maximum_allowed"
                if assigned_count > cell_limit:
                    errors[limit_field] = (
                        f"Roster cell {cell_date:%Y-%m-%d} already has {assigned_count} active assignments; "
                        f"the applicable staffing limit would be {cell_limit}."
                    )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        with transaction.atomic():
            previous_scope = None
            if self.pk:
                previous_scope = type(self).objects.select_for_update().filter(pk=self.pk).values(
                    "shift_id", "section_id"
                ).first()
            if previous_scope and (
                previous_scope["shift_id"] != self.shift_id
                or previous_scope["section_id"] != self.section_id
            ) and ShiftAssignment.objects.filter(
                shift_id=previous_scope["shift_id"],
                staff__section_id=previous_scope["section_id"],
                is_deleted=False,
            ).exists():
                raise ValidationError({
                    "section": "Move or remove active assignments before changing a shift section requirement's scope."
                })
            self.full_clean()
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        using = kwargs.get("using") or self._state.db
        return type(self).objects.using(using).filter(pk=self.pk).delete()

class ShiftSupervisor(AuditMixin, models.Model):
    treatment_plant: TreatmentPlant = models.ForeignKey(
        TreatmentPlant,
        on_delete=models.CASCADE,
        related_name="supervisors",
        help_text="Treatment plant served by this shift supervisor designation."
    )
    section = models.ForeignKey(
        "core.Section",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="shift_supervisors",
        help_text="Section covered by this supervisor pool member.",
    )
    user: settings.AUTH_USER_MODEL = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="shift_supervisor",
        help_text="User designated as shift supervisor."
    )
    is_active: bool = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Active supervisors can be dynamically scheduled across any shift in their section.",
    )

    class Meta:
        verbose_name = "Shift Supervisor"
        verbose_name_plural = "Shift Supervisors"
        ordering = ("treatment_plant__name", "section__name", "user__username")
        constraints = [
            models.UniqueConstraint(
                fields=("user",),
                condition=models.Q(is_active=True),
                name="sc_active_sup_one_section",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(is_active=False)
                    | models.Q(section__isnull=False)
                ),
                name="sc_active_supervisor_requires_section",
            ),
        ]
        indexes = [
            models.Index(fields=["treatment_plant", "is_active"], name="sc_shiftsup_plant_act_idx"),
            models.Index(fields=["treatment_plant", "section", "is_active"], name="sc_shiftsup_sec_act_idx"),
        ]

    def __str__(self) -> str:
        sec_label = f" [{self.section.name}]" if self.section else ""
        user_name = self.user.get_full_name() or getattr(self.user, "username", "Unknown")
        plant_name = getattr(self.treatment_plant, "name", "Unknown Plant")
        return f"{user_name}{sec_label} @ {plant_name}"

    def clean(self):
        super().clean()
        errors = {}

        if self.is_active and not self.section_id:
            errors["section"] = "An active supervisor must be assigned to a section."

        if not self.user_id:
            if errors:
                raise ValidationError(errors)
            return

        if not self.user.is_active:
            errors["user"] = f"Inactive user '{self.user.username}' cannot be designated as a shift supervisor."

        is_superuser = bool(self.user.is_superuser)
        if self.section_id:
            if not section_belongs_to_plant(self.section, self.treatment_plant_id):
                errors["section"] = "The section is not available to the designated treatment plant."
            if hasattr(self.section, "is_active") and not self.section.is_active:
                errors["section"] = f"Section '{self.section.name}' is inactive and cannot have supervisors assigned."
        elif not is_superuser:
            errors["section"] = "A section is required for non-superuser shift supervisors."

        if is_user_incharge(self.user, section_id=self.section_id):
            errors["user"] = "The overall section in-charge cannot be designated as a routine shift supervisor."

        if self.is_active and self.user_id:
            if ShiftSupervisor.objects.filter(
                user_id=self.user_id,
                is_active=True,
            ).exclude(pk=self.pk).exists():
                errors["user"] = "A supervisor can have only one active section supervisor designation at a time."

        if not is_superuser:
            if self.user.assigned_treatment_plant_id != self.treatment_plant_id:
                errors["treatment_plant"] = "The supervisor and treatment plant must match the user's assigned plant."
            if not self.user.section_id or self.user.section_id != self.section_id:
                errors["section"] = "The supervisor section must match the user's assigned section."

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    @classmethod

    def get_active_supervisor(cls, treatment_plant_id, section_id=None, shift_id=None, assignment_date=None):
        """Resolve supervision from the assignments for the actual duty date."""
        if shift_id and assignment_date:
            rows = ShiftAssignment.objects.filter(shift_id=shift_id,
                shift__treatment_plant_id=treatment_plant_id, date=assignment_date,
                is_deleted=False, supervisor__isnull=False, supervisor__is_active=True)
            if section_id:
                rows = rows.filter(staff__section_id=section_id)
            users = list(rows.values_list("supervisor_id", flat=True).distinct())
            if len(users) == 1 and not AnnualLeave.is_unavailable(users[0], assignment_date):
                return User.objects.filter(pk=users[0], is_active=True).first()
        qs = cls.objects.filter(treatment_plant_id=treatment_plant_id, is_active=True,
            user__is_active=True, section__is_active=True).filter(
            models.Q(user__is_superuser=True) | models.Q(user__assigned_treatment_plant_id=treatment_plant_id,
                                                       user__section_id=models.F("section_id")))
        if section_id:
            qs = qs.filter(section_id=section_id)
        candidates = list(qs.select_related("user").order_by("pk"))
        if len({item.user_id for item in candidates}) != 1:
            return None
        candidate = candidates[0].user
        if assignment_date and AnnualLeave.is_unavailable(candidate.pk, assignment_date):
            return None
        if shift_id and assignment_date and not ShiftAssignment.objects.filter(
            staff_id=candidate.pk, shift_id=shift_id, date=assignment_date, is_deleted=False,
            staff__section_id=candidates[0].section_id).exists():
            return None
        return candidate

    @classmethod
    def get_supervisors_map(cls, treatment_plant_ids=None, section_ids=None):
        valid_user_scope = models.Q(user__is_superuser=True) | models.Q(
            section_id__isnull=False,
            user__assigned_treatment_plant_id=models.F("treatment_plant_id"),
            user__section_id=models.F("section_id"),
        )
        qs = cls.objects.filter(
            is_active=True,
            user__is_active=True,
        ).filter(valid_user_scope).filter(
            section__is_active=True
        ).filter(
            models.Q(section__treatment_plant_id__isnull=True)
            | models.Q(section__treatment_plant_id=models.F("treatment_plant_id"))
        ).select_related("user", "section", "treatment_plant").distinct()
        if treatment_plant_ids:
            qs = qs.filter(treatment_plant_id__in=treatment_plant_ids)
        if section_ids:
            qs = qs.filter(section_id__in=section_ids)
        mapping = {}
        for item in qs.order_by("pk"):
            mapping.setdefault((item.treatment_plant_id, item.section_id), item.user)
        return mapping



class AnnualLeave(AuditMixin, models.Model):
    STATUS_ANNUAL_LEAVE = "annual_leave"
    STATUS_APPROVED = "approved"
    STATUS_OFF_DUTY = "off_duty"
    STATUS_IN_CHARGE = "in_charge"
    STATUS_CHOICES = [
        (STATUS_ANNUAL_LEAVE, "Annual leave"),
        (STATUS_OFF_DUTY, "Off duty"),
        (STATUS_IN_CHARGE, "In charge"),
    ]
    UNAVAILABLE_STATUSES = (STATUS_ANNUAL_LEAVE, STATUS_OFF_DUTY)
    EXEMPT_FROM_ROUTINE_STATUSES = (*UNAVAILABLE_STATUSES, STATUS_IN_CHARGE)

    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="annual_leave_records",
    )
    treatment_plant = models.ForeignKey(
        TreatmentPlant,
        on_delete=models.CASCADE,
        related_name="annual_leave_records",
    )
    start_date = models.DateField(db_index=True)
    end_date = models.DateField(db_index=True)
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_ANNUAL_LEAVE,
        db_index=True,
    )
    reason = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_sc_annual_leaves",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_sc_annual_leaves",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Staff availability"
        verbose_name_plural = "Staff availability"
        ordering = ["start_date", "staff__last_name", "staff__first_name"]
        permissions = [
            ("manage_staff_availability", "Can manage staff availability periods"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="sc_leave_end_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["treatment_plant", "status", "start_date"],
                name="sc_leave_plant_status_idx",
            ),
            models.Index(
                fields=["staff", "status", "start_date", "end_date"],
                name="sc_leave_staff_period_idx",
            ),
        ]

    def __str__(self):
        staff_name = self.staff.get_full_name() or self.staff.get_username()
        return f"{staff_name}: {self.start_date}–{self.end_date} ({self.get_status_display()})"

    @property
    def duration_days(self):
        if not self.start_date or not self.end_date:
            return 0
        return (self.end_date - self.start_date).days + 1

    @classmethod
    def is_unavailable(cls, staff_id, target_date):
        if not staff_id or not target_date:
            return False
        return cls.objects.filter(
            staff_id=staff_id,
            status__in=cls.UNAVAILABLE_STATUSES,
            start_date__lte=target_date,
            end_date__gte=target_date,
        ).exists()

    @classmethod
    def is_exempt_from_routine_work(cls, staff_id, target_date, at=None):
        if not staff_id or not target_date:
            return False
        if cls.objects.filter(
            staff_id=staff_id,
            status__in=cls.EXEMPT_FROM_ROUTINE_STATUSES,
            start_date__lte=target_date,
            end_date__gte=target_date,
        ).exists():
            return True
        return is_user_temporarily_supervising(staff_id, target_date, at=at)

    def clean(self):
        super().clean()
        errors = {}

        if self.status not in self.EXEMPT_FROM_ROUTINE_STATUSES:
            errors["status"] = "Choose annual leave, off duty, or in charge."

        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "The end date cannot be earlier than the start date."

        if self.staff_id and self.treatment_plant_id and not self.staff.is_superuser:
            assigned_plant_id = self.staff.assigned_treatment_plant_id
            if (
                assigned_plant_id != self.treatment_plant_id
                or not section_belongs_to_plant(self.staff.section, self.treatment_plant_id)
            ):
                errors["staff"] = "The staff member, section, and annual leave must belong to the same treatment plant."
            if not self.staff.section_id:
                errors["staff"] = "A section assignment is required before staff availability can be recorded."

        if self.staff_id and self.start_date and self.end_date:
            overlapping_leave = AnnualLeave.objects.filter(
                staff_id=self.staff_id,
                start_date__lte=self.end_date,
                end_date__gte=self.start_date,
            )
            if self.pk:
                overlapping_leave = overlapping_leave.exclude(pk=self.pk)
            if overlapping_leave.exists():
                errors["start_date"] = "This staff member already has an overlapping availability period."

            existing_duties = ShiftAssignment.objects.filter(
                is_deleted=False,
                date__range=(self.start_date, self.end_date),
            )
            if self.status == self.STATUS_IN_CHARGE:
                existing_duties = existing_duties.filter(staff_id=self.staff_id)
            else:
                existing_duties = existing_duties.filter(
                    models.Q(staff_id=self.staff_id)
                    | models.Q(supervisor_id=self.staff_id)
                    | models.Q(temp_supervisor_id=self.staff_id)
                    | models.Q(handover_to_id=self.staff_id)
                )
            conflict_messages = []
            if existing_duties.exists():
                conflict_messages.append("Reassign or remove overlapping shift duties before setting this status.")

            from django.apps import apps

            daily_task_assignment = apps.get_model("weeklytasks", "DailyTaskAssignment")
            existing_tasks = daily_task_assignment.objects.filter(
                user_id=self.staff_id,
                date__range=(self.start_date, self.end_date),
            )
            if existing_tasks.exists():
                conflict_messages.append("Reassign or remove overlapping task duties before setting this status.")

            if self.status != self.STATUS_IN_CHARGE:
                existing_handovers = ShiftHandover.objects.filter(
                    date__range=(self.start_date, self.end_date),
                ).filter(
                    models.Q(outgoing_supervisor_id=self.staff_id)
                    | models.Q(incoming_supervisor_id=self.staff_id)
                )
                if existing_handovers.exists():
                    conflict_messages.append("Reassign or remove overlapping shift handovers before setting this status.")
            if conflict_messages:
                errors["start_date"] = " ".join(conflict_messages)

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        with transaction.atomic():
            previous = None
            if self.pk:
                previous = AnnualLeave.objects.filter(pk=self.pk).values(
                    "staff_id", "treatment_plant_id", "start_date", "end_date", "status"
                ).first()
                if previous:
                    previous["start_date"] = previous["start_date"].isoformat()
                    previous["end_date"] = previous["end_date"].isoformat()
            staff_ids = {self.staff_id} if self.staff_id else set()
            if previous and previous["staff_id"]:
                staff_ids.add(previous["staff_id"])
            list(User.objects.select_for_update().filter(pk__in=sorted(staff_ids)).order_by("pk"))
            self.full_clean()
            super().save(*args, **kwargs)
            AuditMixin.create_audit(
                user=self.updated_by or self.created_by,
                action="update" if previous else "create",
                instance=self,
                before=previous,
                after={
                    "staff_id": self.staff_id,
                    "treatment_plant_id": self.treatment_plant_id,
                    "start_date": self.start_date.isoformat() if self.start_date else None,
                    "end_date": self.end_date.isoformat() if self.end_date else None,
                    "status": self.status,
                },
            )


class ShiftAssignmentQuerySet(SoftDeleteQuerySet):
    placement_fields = {
        "staff", "staff_id", "shift", "shift_id", "date", "day_type",
        "duty_roster", "duty_roster_id", "is_deleted",
    }

    def update(self, **kwargs):
        if self.placement_fields.intersection(kwargs):
            raise ValidationError("Change roster placement through ShiftAssignment.save() so shift requirements are enforced.")
        return super().update(**kwargs)

    def set_calendar_day_type(self, day_type):
        """Update only calendar classification after a system-wide holiday declaration."""
        valid_types = {value for value, _label in ShiftAssignment.DAYTYPE_CHOICES}
        if day_type not in valid_types:
            raise ValidationError("Choose a valid roster day type.")
        # Calendar declarations intentionally reclassify assignments on a date,
        # including weekends. Keep the general update guard for all other changes.
        return models.QuerySet.update(self, day_type=day_type)

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Create dated shift assignments individually so requirements are enforced.")


    def delete(self):
        deleted_count = 0
        with transaction.atomic():
            assignments = self.filter(is_deleted=False).select_for_update().select_related(
                "staff", "shift", "duty_roster"
            ).order_by("pk")
            for assignment in assignments:
                assignment.delete()
                deleted_count += 1
        return deleted_count, {"sc.ShiftAssignment": deleted_count}


class PublicHoliday(models.Model):
    """A declared public holiday shared by all treatment plants."""

    date = models.DateField(unique=True)
    name = models.CharField(max_length=160, default="Public holiday")
    notes = models.TextField(blank=True)
    declared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="declared_public_holidays",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.date:%d %b %Y} · {self.name}"


class ShiftAssignment(AuditMixin, SoftDeleteMixin, models.Model):
    objects = ShiftAssignmentQuerySet.as_manager()

    # -----------------------------
    # Attendance
    # -----------------------------
    ATTENDANCE_PRESENT = 'present'
    ATTENDANCE_ABSENT = 'absent'
    ATTENDANCE_LATE = 'late'
    ATTENDANCE_EXCUSED = 'excused'
    ATTENDANCE_CHOICES = [
        (ATTENDANCE_PRESENT, 'Present'),
        (ATTENDANCE_ABSENT, 'Absent'),
        (ATTENDANCE_LATE, 'Late'),
        (ATTENDANCE_EXCUSED, 'Excused')
    ]

    # -----------------------------
    # Day type
    # -----------------------------
    DAYTYPE_WEEKDAY = 'weekday'
    DAYTYPE_WEEKEND = 'weekend'
    DAYTYPE_HOLIDAY = 'holiday'
    DAYTYPE_CHOICES = [
        (DAYTYPE_WEEKDAY, 'Weekday'),
        (DAYTYPE_WEEKEND, 'Weekend'),
        (DAYTYPE_HOLIDAY, 'Holiday')
    ]

    # -----------------------------
    # Fields
    # -----------------------------
    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='shift_assignments'
    )
    shift = models.ForeignKey(
        'Shift',
        on_delete=models.CASCADE,
        related_name='assignments'
    )
    date = models.DateField()
    day_type = models.CharField(
        max_length=10,
        choices=DAYTYPE_CHOICES,
        default=DAYTYPE_WEEKDAY,
        help_text="Automatically populated: weekday, weekend, or holiday"
    )
    attendance_status = models.CharField(max_length=10, choices=ATTENDANCE_CHOICES, default=ATTENDANCE_PRESENT)
    remarks = models.TextField(blank=True, null=True)
    duty_roster = models.ForeignKey(
        'MonthlyDutyRoster',
        on_delete=models.CASCADE,
        related_name='assignments'
    )
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supervised_assignments'
    )
    reassigned_from = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reassignments'
    )
    handover_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+'
    )
    reassigned_at = models.DateTimeField(null=True, blank=True)
    temp_supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='temp_supervised_assignments'
    )
    temp_supervisor_start = models.DateTimeField(null=True, blank=True)
    temp_supervisor_end = models.DateTimeField(null=True, blank=True)

    # -----------------------------
    # Meta
    # -----------------------------
    class Meta:
        ordering = ['date', 'shift']
        constraints = [
            models.UniqueConstraint(
                fields=['staff', 'date'],
                condition=models.Q(is_deleted=False),
                name='unique_active_staff_assignment_per_day',
            ),
        ]

    def _assignment_period_changed(self):
        if self._state.adding:
            return True
        previous = type(self).objects.filter(pk=self.pk).values(
            "staff_id", "shift_id", "date", "duty_roster_id", "supervisor_id", "handover_to_id",
            "temp_supervisor_id", "reassigned_from_id", "day_type", "is_deleted"
        ).first()
        return previous is None or any(
            previous[field] != value
            for field, value in (
                ("staff_id", self.staff_id),
                ("shift_id", self.shift_id),
                ("date", self.date),
                ("duty_roster_id", self.duty_roster_id),
                ("supervisor_id", self.supervisor_id),
                ("handover_to_id", self.handover_to_id),
                ("temp_supervisor_id", self.temp_supervisor_id),
                ("reassigned_from_id", self.reassigned_from_id),
                ("day_type", self.day_type),
                ("is_deleted", self.is_deleted),
            )
        )

    def clean(self):
        super().clean()
        errors = {}
        period_changed = self._assignment_period_changed()

        if not self.is_deleted and self.date:
            if PublicHoliday.objects.filter(date=self.date).exists():
                self.day_type = self.DAYTYPE_HOLIDAY
            elif self.date.weekday() >= 5:
                self.day_type = self.DAYTYPE_WEEKEND
            else:
                self.day_type = self.DAYTYPE_WEEKDAY

        # Rule: No user should appear in multiple shifts in a single day. A user can only work for a single shift in any given day.
        # During inter-shift moves, excluded assignment IDs are set so the move
        # is not blocked by the assignments being relocated.
        if not self.is_deleted and self.staff_id and self.date and period_changed:
            existing_same_day = ShiftAssignment.objects.filter(
                staff_id=self.staff_id,
                date=self.date,
                is_deleted=False,
            )
            if self.pk:
                existing_same_day = existing_same_day.exclude(pk=self.pk)
            excluded_ids = getattr(self, "_eligibility_excluded_assignment_ids", None)
            if excluded_ids:
                existing_same_day = existing_same_day.exclude(pk__in=excluded_ids)
            conflict_assignment = existing_same_day.select_related("shift").first()
            if conflict_assignment:
                errors["staff"] = (
                    f"A user can only work for a single shift in any given day. "
                    f"Staff is already assigned to {conflict_assignment.shift.name} on {self.date:%Y-%m-%d}."
                )

        if self.staff_id and self.shift_id:
            if not self.is_deleted and self.shift.is_deleted:
                errors["shift"] = "An inactive shift cannot receive active duty assignments."
            if not self.is_deleted and not self.staff.is_active:
                errors["staff"] = "Inactive staff cannot receive active duty assignments."
            if not self.is_deleted and self.staff.assigned_treatment_plant_id != self.shift.treatment_plant_id:
                errors["staff"] = "The staff member and shift must belong to the same treatment plant."
            if not self.is_deleted and self.staff.section_id and not section_belongs_to_plant(
                self.staff.section,
                self.shift.treatment_plant_id,
            ):
                errors["staff"] = "The staff member's section must belong to the shift's treatment plant."
            if not self.is_deleted:
                if not self.staff.section_id:
                    errors["staff"] = "The staff member must belong to a section."
                elif not ShiftSectionRequirement.objects.filter(
                    shift_id=self.shift_id,
                    section_id=self.staff.section_id,
                    section__is_active=True,
                ).exists():
                    try:
                        ShiftSectionRequirement.objects.get_or_create(
                            shift=self.shift,
                            section_id=self.staff.section_id,
                            defaults={
                                "minimum_required": 1,
                                "preferred_required": 2,
                                "maximum_allowed": 20,
                            }
                        )
                    except Exception:
                        errors["staff"] = "The shift must have an active section requirement for the staff member's assigned section."

        if self.duty_roster_id and self.shift_id:
            if self.duty_roster.treatment_plant_id != self.shift.treatment_plant_id:
                errors["duty_roster"] = "The roster and shift must belong to the same treatment plant."
            if self.date and (self.date.month != self.duty_roster.month or self.date.year != self.duty_roster.year):
                errors["date"] = "The assignment date must fall within the roster month."

        assignment_section_id = getattr(self.staff, "section_id", None) if self.staff_id else None
        for field_name in ("supervisor", "temp_supervisor", "handover_to"):
            person = getattr(self, field_name, None)
            if not person:
                continue
            if not person.is_superuser:
                if self.shift_id and person.assigned_treatment_plant_id != self.shift.treatment_plant_id:
                    errors[field_name] = "The assigned supervisor must belong to the shift's treatment plant."
                if not assignment_section_id or person.section_id != assignment_section_id:
                    errors[field_name] = "The assigned supervisor must belong to the staff member's section."
            if self.shift_id and self.date and period_changed and not self.is_deleted:
                if field_name in ("temp_supervisor", "handover_to"):
                    conflicting_duty = ShiftAssignment.objects.filter(
                        date=self.date,
                        is_deleted=False,
                    ).exclude(pk=self.pk).exclude(shift_id=self.shift_id).filter(
                        models.Q(staff_id=person.pk)
                        | models.Q(supervisor_id=person.pk)
                        | models.Q(temp_supervisor_id=person.pk)
                        | models.Q(handover_to_id=person.pk)
                    ).exists()
                    if conflicting_duty:
                        errors[field_name] = "A temporary supervisor cannot work across multiple shifts on the same day."
                conflicting_duty = ShiftAssignment.objects.filter(
                    date=self.date, is_deleted=False,
                ).exclude(pk=self.pk).exclude(shift_id=self.shift_id).filter(
                    models.Q(staff_id=person.pk) | models.Q(supervisor_id=person.pk)
                    | models.Q(temp_supervisor_id=person.pk) | models.Q(handover_to_id=person.pk)
                ).exists()
                if conflicting_duty:
                    errors[field_name] = "A supervisor cannot work across multiple shifts on the same day."
            if field_name == "temp_supervisor" and self.shift_id and self.date:
                if not person.is_active:
                    errors[field_name] = "An inactive user cannot be appointed as temporary supervisor."
                elif not person.is_superuser and (
                    person.assigned_treatment_plant_id != self.shift.treatment_plant_id
                    or person.section_id != assignment_section_id
                ):
                    errors[field_name] = "The temporary supervisor must belong to this treatment plant and section."

        if self.temp_supervisor_id and not self.is_deleted:
            if not self.temp_supervisor_start or not self.temp_supervisor_end:
                errors["temp_supervisor_end"] = "A temporary supervisor must have a defined start and end time."
            elif self.temp_supervisor_end <= self.temp_supervisor_start:
                errors["temp_supervisor_end"] = "The temporary supervisor end time must be after the start time."
            elif self.temp_supervisor_end - self.temp_supervisor_start > timedelta(hours=3):
                errors["temp_supervisor_end"] = "A temporary supervisor duty cannot exceed three hours."
            elif self.date and (
                timezone.localtime(self.temp_supervisor_start).date() != self.date
                or timezone.localtime(self.temp_supervisor_end).date() != self.date
            ):
                errors["temp_supervisor_start"] = "Temporary supervisor times must fall on the roster assignment date."

        if self.reassigned_from_id and self.shift_id:
            source = self.reassigned_from
            if source.shift.treatment_plant_id != self.shift.treatment_plant_id:
                errors["reassigned_from"] = "The source assignment must belong to the same treatment plant."
            if source.staff.section_id != assignment_section_id:
                errors["reassigned_from"] = "The source assignment must belong to the same section."

        if (
            not self.is_deleted
            and self.staff_id
            and self.date
            and period_changed
            and AnnualLeave.is_unavailable(self.staff_id, self.date)
        ):
            errors["staff"] = "This staff member is marked on annual leave or off duty for the selected date."
        if not self.is_deleted and self.date and period_changed:
            for field_name in ("supervisor", "temp_supervisor"):
                user_id = getattr(self, f"{field_name}_id")
                if user_id and AnnualLeave.is_unavailable(user_id, self.date):
                    errors[field_name] = "A staff member marked on annual leave or off duty cannot supervise a duty on this date."
                if user_id and field_name == "temp_supervisor":
                    if ShiftAssignment.objects.filter(
                        staff_id=user_id,
                        date=self.date,
                        is_deleted=False,
                    ).exists():
                        errors[field_name] = "A temporary supervisor cannot also be rostered for routine shift work that day."
                    active_temporary_supervisor = ShiftAssignment.objects.filter(
                        temp_supervisor_id=user_id,
                        date=self.date,
                        is_deleted=False,
                        temp_supervisor_start__lte=timezone.now(),
                        temp_supervisor_end__gt=timezone.now(),
                    ).exclude(pk=self.pk).exists()
                    if active_temporary_supervisor:
                        errors[field_name] = "This staff member is already temporarily supervising another duty."
                    from django.apps import apps
                    if apps.get_model("weeklytasks", "DailyTaskAssignment").objects.filter(
                        user_id=user_id,
                        date=self.date,
                    ).exists():
                        errors[field_name] = "A temporary supervisor cannot also have a routine task assignment that day."

        # Recheck capacity and all staff eligibility rules at the model boundary,
        # so admin, service, and direct model saves use the same shift requirement.
        if self.shift_id and self.staff_id and self.date and period_changed and not self.is_deleted:
            is_eligible, eligibility_reason = self.shift.is_staff_eligible(
                self.staff,
                self.date,
                section=self.staff.section_id,
                exclude_assignment_id=self.pk,
                exclude_assignment_ids=getattr(self, "_eligibility_excluded_assignment_ids", None),
            )
            if not is_eligible:
                errors["staff"] = eligibility_reason

            can_accept, capacity_reason = self.shift.can_accept_assignment(
                self.staff.section_id,
                self.date,
                day_type=self.day_type,
                exclude_assignment_id=self.pk,
            )
            if not can_accept and not getattr(self, "_allow_capacity_override", False):
                errors["shift"] = capacity_reason
        elif not self.is_deleted and self.shift_id:
            shift_duration = getattr(self.shift, "duration", None)
            if shift_duration:
                shift_hours = shift_duration.total_seconds() / 3600.0
                if shift_hours > 8.0:
                    errors["shift"] = (
                        f"A user can only work for 8 hours in a single day. "
                        f"{self.shift.name} duration is {shift_hours:.1f} hours."
                    )

        if errors:
            raise ValidationError(errors)


    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if not self.is_deleted and self.date:
            day_type = self.determine_day_type(self.date)
            if self.day_type != day_type:
                self.day_type = day_type
                if fields is not None:
                    fields = set(fields) | {"day_type"}
                    kwargs["update_fields"] = fields
        placement_fields = {"staff", "staff_id", "shift", "shift_id", "date", "duty_roster",
            "duty_roster_id", "day_type", "supervisor", "supervisor_id", "temp_supervisor",
            "temp_supervisor_id", "handover_to", "handover_to_id", "reassigned_from",
            "reassigned_from_id", "is_deleted"}
        validate = fields is None or bool(placement_fields.intersection(fields))
        with transaction.atomic():
            if validate:
                ids = sorted({v for v in (self.staff_id, self.supervisor_id,
                    self.temp_supervisor_id, self.handover_to_id) if v})
                if self.shift_id:
                    list(Shift.objects.select_for_update().filter(pk=self.shift_id).values_list("pk", flat=True))
                if self.shift_id and self.staff_id:
                    list(ShiftSectionRequirement.objects.select_for_update().filter(
                        shift_id=self.shift_id, section_id=self.staff.section_id).values_list("pk", flat=True)[:1])
                list(User.objects.select_for_update().filter(pk__in=ids).order_by("pk"))
                self.full_clean()
            return super().save(*args, **kwargs)


    def delete(self, using=None, keep_parents=False):
        return super().delete(using=using, keep_parents=keep_parents)

    # -----------------------------
    # Properties
    # -----------------------------
    @property
    def week(self):
        return self.date.isocalendar()[1] if self.date else None

    @property
    def section(self):
        return self.staff.section if self.staff else None

    @property
    def is_supervised(self):
        return self.supervisor is not None

    @property
    def duration(self):
        if self.shift and self.shift.start_time and self.shift.end_time:
            start_dt = datetime.combine(date.min, self.shift.start_time)
            end_dt = datetime.combine(date.min, self.shift.end_time)
            if end_dt <= start_dt:
                end_dt += timedelta(days=1)
            return (end_dt - start_dt).total_seconds() / 3600
        return None

    @property

    def effective_supervisor(self):
        self.check_revert_temp_supervisor()
        return self.temp_supervisor or self.supervisor

    # -----------------------------
    # Methods
    # -----------------------------
    def assign_temp_supervisor(self, new_supervisor, duration_hours=3):
        if self.attendance_status != self.ATTENDANCE_PRESENT:
            raise ValidationError(f"{self.staff} is not present and cannot be temporarily supervised.")

        try:
            duration_hours = float(duration_hours)
        except (TypeError, ValueError):
            raise ValidationError("Choose a temporary supervisor duration from 0 to 3 hours.")
        if duration_hours <= 0 or duration_hours > 3:
            raise ValidationError("A temporary supervisor duty must be longer than 0 and no more than 3 hours.")
        if self.date != timezone.localdate():
            raise ValidationError("A temporary supervisor can only be assigned to today's active duty.")
        if not new_supervisor or not new_supervisor.is_active:
            raise ValidationError("Choose an active temporary supervisor.")
        if not new_supervisor.is_superuser and (
            new_supervisor.assigned_treatment_plant_id != self.shift.treatment_plant_id
            or new_supervisor.section_id != self.staff.section_id
        ):
            raise ValidationError("The temporary supervisor must belong to this shift's treatment plant and section.")
        if new_supervisor.pk == self.staff_id:
            raise ValidationError("The assigned staff member cannot temporarily supervise their own duty.")
        if AnnualLeave.is_unavailable(new_supervisor.pk, self.date):
            raise ValidationError("A staff member on annual leave or off duty cannot temporarily supervise.")
        if is_user_temporarily_supervising(new_supervisor.pk, self.date):
            raise ValidationError("This staff member is already temporarily supervising another duty.")
        if ShiftAssignment.objects.filter(staff_id=new_supervisor.pk, date=self.date, is_deleted=False).exists():
            raise ValidationError("A temporary supervisor cannot also be rostered for routine shift work that day.")
        other_supervisory_duty = ShiftAssignment.objects.filter(
            date=self.date,
            is_deleted=False,
        ).exclude(shift_id=self.shift_id).filter(
            models.Q(supervisor_id=new_supervisor.pk)
            | models.Q(handover_to_id=new_supervisor.pk)
        ).exists()
        if other_supervisory_duty:
            raise ValidationError("A temporary supervisor cannot supervise or hand over another shift that day.")
        from django.apps import apps
        if apps.get_model("weeklytasks", "DailyTaskAssignment").objects.filter(
            user_id=new_supervisor.pk,
            date=self.date,
        ).exists():
            raise ValidationError("Reassign this staff member's routine task before appointing them temporary supervisor.")

        is_designated = ShiftSupervisor.objects.filter(
            treatment_plant_id=self.shift.treatment_plant_id,
            section_id=self.staff.section_id,
            user_id=new_supervisor.pk,
            is_active=True,
            user__is_active=True,
            section__is_active=True,
        ).exists()
        if not is_designated and not is_user_incharge(new_supervisor, section=self.staff.section_id):
            raise ValidationError("Choose an active shift supervisor or in-charge staff member.")

        now = timezone.now()
        end_time = now + timedelta(hours=duration_hours)
        old_temp = self.temp_supervisor

        self.attendance_status = self.ATTENDANCE_EXCUSED
        self.temp_supervisor = new_supervisor
        self.temp_supervisor_start = now
        self.temp_supervisor_end = end_time
        self.save(update_fields=['attendance_status', 'temp_supervisor', 'temp_supervisor_start', 'temp_supervisor_end'])

        AuditMixin.create_audit(
            user=new_supervisor,
            action="update",
            instance=self,
            before={"temp_supervisor": old_temp.id if old_temp else None, "supervisor_status": self.ATTENDANCE_PRESENT},
            after={"temp_supervisor": new_supervisor.id, "duration_hours": duration_hours, "supervisor_status": self.ATTENDANCE_EXCUSED}
        )

    def check_revert_temp_supervisor(self):
        if self.temp_supervisor and self.temp_supervisor_end and timezone.now() >= self.temp_supervisor_end:
            old_temp = self.temp_supervisor
            self.temp_supervisor = None
            self.temp_supervisor_start = None
            self.temp_supervisor_end = None
            self.attendance_status = self.ATTENDANCE_PRESENT
            self.save(update_fields=['temp_supervisor', 'temp_supervisor_start', 'temp_supervisor_end', 'attendance_status'])

            AuditMixin.create_audit(
                user=self.staff,
                action="update",
                instance=self,
                before={"temp_supervisor": old_temp.id},
                after={"temp_supervisor": None, "attendance_status": self.ATTENDANCE_PRESENT}
            )

    def mark_attendance(self, status, remarks=None):
        old_status = self.attendance_status
        old_remarks = self.remarks
        self.attendance_status = status
        if remarks is not None:
            self.remarks = remarks
        self.save(update_fields=['attendance_status', 'remarks'])

        AuditMixin.create_audit(
            user=self.staff,
            action='update',
            instance=self,
            before={'attendance_status': old_status, 'remarks': old_remarks},
            after={'attendance_status': status, 'remarks': self.remarks}
        )

    def record_handover(self, handover=None, taken_over_by=None, notes="", merge_pending=True):
        from sc.models import ShiftHandover

        if handover is None:
            pending_summary = f"Remarks: {self.remarks or 'No remarks'}" if merge_pending else ""
            handover = ShiftHandover.objects.create(
                shift=self.shift,
                date=self.date,
                outgoing_supervisor=self.staff,
                incoming_supervisor=taken_over_by,
                handover_notes=notes,
                pending_work=pending_summary,
                is_taken_over=True,
                taken_over_at=timezone.now()
            )
            AuditMixin.create_audit(
                user=self.staff,
                action="create",
                instance=handover,
                after={
                    "incoming_supervisor": taken_over_by.id if taken_over_by else None,
                    "handover_notes": notes,
                    "is_taken_over": True,
                    "pending_work": pending_summary
                }
            )

        old_handover_to = self.handover_to
        self.handover_to = handover.incoming_supervisor
        self.save(update_fields=['handover_to'])

        AuditMixin.create_audit(
            user=self.staff,
            action="update",
            instance=self,
            before={"handover_to": old_handover_to.id if old_handover_to else None},
            after={"handover_to": handover.incoming_supervisor.id if handover.incoming_supervisor else None}
        )

        return handover

    @classmethod
    def bulk_record_handover(cls, assignments, handover):
        if not handover.incoming_supervisor:
            return

        assignment_ids = [a.id for a in assignments]
        assignments_qs = cls.objects.filter(id__in=assignment_ids)
        if not handover.incoming_supervisor.is_superuser:
            assignments_qs = assignments_qs.filter(
                shift__treatment_plant_id=handover.shift.treatment_plant_id,
                staff__assigned_treatment_plant_id=handover.shift.treatment_plant_id,
                staff__section_id=handover.incoming_supervisor.section_id,
                shift__section_requirements__section_id=handover.incoming_supervisor.section_id,
            ).distinct()
        with transaction.atomic():
            assignments = list(assignments_qs.select_for_update().select_related("staff", "handover_to"))
            audit_logs = []
            now = timezone.now()
            content_type_id = ContentType.objects.get_for_model(cls).id
            for assignment in assignments:
                old_val = assignment.handover_to_id
                assignment.handover_to = handover.incoming_supervisor
                assignment.save(update_fields=("handover_to",))
                audit_logs.append(AuditLog(
                    user=assignment.staff,
                    action='update',
                    content_type_id=content_type_id,
                    object_id=assignment.pk,
                    object_repr=str(assignment),
                    changes={'handover_to': {'before': old_val, 'after': handover.incoming_supervisor.pk}},
                    timestamp=now,
                ))
            AuditLog.objects.bulk_create(audit_logs)

    def reassign_to_shift(self, new_shift):
        if self.shift == new_shift:
            return self

        if AnnualLeave.is_unavailable(self.staff_id, self.date):
            raise ValidationError("A staff member marked on annual leave or off duty cannot be assigned to a duty shift.")

        old_shift = self.shift
        old_handover_to = self.handover_to

        self.delete()
        self.reassigned_at = timezone.now()
        AuditMixin.create_audit(
            user=self.staff,
            action="update",
            instance=self,
            before={
                "shift": old_shift.id,
                "handover_to": old_handover_to.id if old_handover_to else None
            },
            after={
                "shift": new_shift.id,
                "handover_to": None,
                "is_deleted": True,
                "reassigned_at": self.reassigned_at.isoformat()
            }
        )

        new_assignment = ShiftAssignment.objects.create(
            staff=self.staff,
            shift=new_shift,
            date=self.date,
            duty_roster=self.duty_roster,
            reassigned_from=self
        )
        AuditMixin.create_audit(
            user=self.staff,
            action="create",
            instance=new_assignment
        )

        return new_assignment

    @classmethod
    def determine_day_type(cls, target_date: date, holidays=None) -> str:
        """Authoritative calculation of day_type (holiday, weekend, weekday)."""
        if PublicHoliday.objects.filter(date=target_date).exists():
            return cls.DAYTYPE_HOLIDAY
        if holidays is not None and target_date in holidays:
            return cls.DAYTYPE_HOLIDAY
        if target_date.weekday() in (5, 6):
            return cls.DAYTYPE_WEEKEND
        return cls.DAYTYPE_WEEKDAY

    @classmethod
    def create_assignment(
        cls,
        *,
        staff,
        shift,
        date,
        duty_roster=None,
        day_type=None,
        supervisor=None,
        remarks="",
        created_by=None,
    ):
        """
        Creates a new ShiftAssignment directly gated by the sc domain model invariants.
        Enforces shift eligibility, capacity, single active supervisor, and generates audit logs.
        """
        effective_day_type = cls.determine_day_type(
            date,
            holidays={date} if day_type == cls.DAYTYPE_HOLIDAY else None,
        )
        if effective_day_type == cls.DAYTYPE_HOLIDAY or date.weekday() >= 5 or day_type is None:
            day_type = effective_day_type
        can_accept, capacity_reason = shift.can_accept_assignment(staff.section_id, date, day_type=day_type)
        if not can_accept:
            raise ValidationError({"shift": capacity_reason})

        is_eligible, eligibility_reason = shift.is_staff_eligible(staff, date, section=staff.section_id)
        if not is_eligible:
            raise ValidationError({"staff": eligibility_reason})

        if duty_roster is None:
            duty_roster, _ = MonthlyDutyRoster.objects.get_or_create(
                treatment_plant_id=shift.treatment_plant_id,
                month=date.month,
                year=date.year,
            )
        if supervisor is None:
            supervisor = ShiftSupervisor.get_active_supervisor(
                shift.treatment_plant_id,
                staff.section_id,
                shift_id=shift.pk,
                assignment_date=date,
            )
            if supervisor and AnnualLeave.is_unavailable(supervisor.pk, date):
                supervisor = None

        assignment = cls(
            staff=staff,
            shift=shift,
            date=date,
            day_type=day_type,
            duty_roster=duty_roster,
            supervisor=supervisor,
            remarks=remarks,
        )
        assignment.full_clean()
        assignment.save()

        if created_by:
            AuditMixin.create_audit(
                user=created_by,
                action="create",
                instance=assignment,
                after={
                    "staff": staff.pk,
                    "shift": shift.pk,
                    "date": date.isoformat(),
                    "day_type": day_type,
                    "supervisor": supervisor.pk if supervisor else None,
                }
            )
        return assignment


    def move_assignment(self, *, target_shift, target_date, day_type=None, moved_by=None,
                        remarks="", exclude_assignment_ids=None):
        old_shift, old_date = self.shift, self.date
        if target_shift.treatment_plant_id != old_shift.treatment_plant_id:
            raise ValidationError("Duty assignments cannot be moved between treatment plants.")
        if old_shift.pk == target_shift.pk and old_date == target_date:
            return self
        with transaction.atomic():
            roster, _ = MonthlyDutyRoster.objects.get_or_create(
                treatment_plant_id=target_shift.treatment_plant_id,
                month=target_date.month, year=target_date.year)
            self.shift = target_shift
            self.date = target_date
            self.duty_roster = roster
            self.day_type = self.determine_day_type(target_date)
            self.supervisor = ShiftSupervisor.get_active_supervisor(target_shift.treatment_plant_id,
                self.staff.section_id, shift_id=target_shift.pk, assignment_date=target_date)
            if remarks:
                self.remarks = (self.remarks + "\n" if self.remarks else "") + remarks
            self._eligibility_excluded_assignment_ids = set(exclude_assignment_ids or ())
            try:
                self.save()
            finally:
                del self._eligibility_excluded_assignment_ids
            if not ShiftAssignment.objects.filter(staff_id=self.staff_id, shift=old_shift,
                    date=old_date, is_deleted=False).exists():
                ShiftAssignment.objects.filter(shift=old_shift, date=old_date,
                    supervisor_id=self.staff_id, is_deleted=False).update(supervisor=None)
            if moved_by:
                AuditMixin.create_audit(user=moved_by, action="update", instance=self,
                    before={"shift": old_shift.pk, "date": old_date.isoformat()},
                    after={"shift": target_shift.pk, "date": target_date.isoformat(), "day_type": self.day_type})
        return self


class MonthlyDutyRoster(AuditMixin, models.Model):
    month = models.PositiveIntegerField(choices=[(i, i) for i in range(1, 13)])
    year = models.PositiveIntegerField()
    treatment_plant = models.ForeignKey(
        TreatmentPlant,
        on_delete=models.CASCADE,
        related_name='monthly_rosters'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_rosters"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True, null=True)

    objects = MonthlyDutyRosterManager()

    class Meta:
        unique_together = ('month', 'year', 'treatment_plant')
        ordering = ['-year', '-month']

    def clean(self) -> None:
        """Ensure month/year is valid."""
        try:
            date(self.year, self.month, 1)
        except ValueError:
            raise ValidationError("Invalid month/year combination")

    def save(self, *args, **kwargs) -> None:
        self.full_clean()
        with transaction.atomic():
            super().save(*args, **kwargs)

    @classmethod
    def get_or_create_roster(cls, treatment_plant_id: int, year: int, month: int):
        return cls.objects.get_or_create(
            treatment_plant_id=treatment_plant_id,
            year=year,
            month=month,
        )

    @staticmethod
    def get_weeks_in_month(year: int, month: int) -> list[tuple[date, date]]:
        """Return list of (week_start, week_end) tuples for the month (Monday → Sunday)."""
        weeks = []
        first_day = date(year, month, 1)
        last_day = date(year, month, monthrange(year, month)[1])
        current_monday = first_day - timedelta(days=first_day.weekday())

        while current_monday <= last_day:
            week_start = max(current_monday, first_day)
            week_end = min(current_monday + timedelta(days=6), last_day)
            weeks.append((week_start, week_end))
            current_monday += timedelta(days=7)
        return weeks

    @classmethod
    def get_week_bounds(cls, target_date: date) -> tuple[date, date]:
        for week_start, week_end in cls.get_weeks_in_month(target_date.year, target_date.month):
            if week_start <= target_date <= week_end:
                return week_start, week_end
        raise ValueError(f"No roster week found for {target_date:%Y-%m-%d}.")

    @staticmethod

    def assign_monthly_shifts_bulk(duty_roster, section, holidays=None, start_date=None,
                                   end_date=None, rotation_start_date=None):
        """Fill each date independently using its own staffing requirement."""
        if not section.is_active or not section_belongs_to_plant(section, duty_roster.treatment_plant_id):
            raise ValidationError("Choose an active section belonging to this treatment plant.")
        first = max(date(duty_roster.year, duty_roster.month, 1), start_date or date.min)
        last = min(date(duty_roster.year, duty_roster.month, monthrange(duty_roster.year, duty_roster.month)[1]),
                   end_date or date.max)
        if first > last:
            return {"created": 0, "shortages": []}
        declared = set(holidays or ()) | set(PublicHoliday.objects.filter(
            date__range=(first,last)).values_list("date",flat=True))
        from weeklytasks.services.roster_sync import batch_roster_changes
        created, shortages = 0, []
        with transaction.atomic(), batch_roster_changes():
            MonthlyDutyRoster.objects.select_for_update().get(pk=duty_roster.pk)
            shifts = list(Shift.objects.filter(treatment_plant_id=duty_roster.treatment_plant_id,
                is_deleted=False, section_requirements__section=section).distinct().order_by("start_time","pk"))
            requirements = {r.shift_id: r for r in ShiftSectionRequirement.objects.filter(shift__in=shifts, section=section)}
            staff = list(User.objects.filter(assigned_treatment_plant_id=duty_roster.treatment_plant_id,
                section=section, is_active=True).order_by("pk"))
            load = defaultdict(int)
            for uid, count in ShiftAssignment.objects.filter(duty_roster=duty_roster, staff__section=section,
                    is_deleted=False).values("staff_id").annotate(total=models.Count("pk")).values_list("staff_id","total"):
                load[uid] = count
            day = first
            while day <= last:
                day_type = (ShiftAssignment.DAYTYPE_HOLIDAY if day in declared else
                            ShiftAssignment.DAYTYPE_WEEKEND if day.weekday() >= 5 else ShiftAssignment.DAYTYPE_WEEKDAY)
                for shift in shifts:
                    needed = requirements[shift.pk].get_required_staff(day_type)
                    assigned = set(ShiftAssignment.objects.filter(shift=shift, date=day,
                        staff__section=section,is_deleted=False).values_list("staff_id",flat=True))
                    rotation_day = (day - rotation_start_date).days if rotation_start_date else day.toordinal()
                    candidates = sorted(staff,key=lambda u:(load[u.pk],(u.pk+rotation_day) % max(1,len(staff)),u.pk))
                    for person in candidates:
                        if len(assigned) >= needed:
                            break
                        if person.pk in assigned:
                            continue
                        try:
                            ShiftAssignment(staff=person,shift=shift,date=day,duty_roster=duty_roster,
                                day_type=day_type,remarks="Automatically assigned for this duty date.").save()
                        except ValidationError:
                            continue
                        assigned.add(person.pk)
                        load[person.pk] += 1
                        created += 1
                    if assigned:
                        supervisor = ShiftSupervisor.get_active_supervisor(duty_roster.treatment_plant_id,
                            section.pk, shift_id=shift.pk, assignment_date=day)
                        if supervisor:
                            ShiftAssignment.objects.filter(shift=shift,date=day,staff__section=section,
                                is_deleted=False,supervisor__isnull=True).update(supervisor_id=supervisor.pk)
                    if len(assigned) < needed:
                        shortages.append({"date":day.isoformat(),"shift_id":shift.pk,"missing":needed-len(assigned)})
                day += timedelta(days=1)
        return {"created":created,"shortages":shortages}


class ShiftHandover(AuditMixin, models.Model):
    shift = models.ForeignKey(
        'Shift',
        on_delete=models.CASCADE,
        related_name='handovers'
    )
    date = models.DateField()

    outgoing_supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='handovers_given'
    )
    incoming_supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='handovers_taken'
    )

    handover_notes = models.TextField(blank=True, null=True)
    pending_work = models.TextField(blank=True, null=True)

    handed_over_at = models.DateTimeField(auto_now_add=True)
    takeover_notes = models.TextField(blank=True, null=True)
    taken_over_at = models.DateTimeField(blank=True, null=True)

    is_taken_over = models.BooleanField(default=False)

    class Meta:
        unique_together = ('shift', 'date')
        ordering = ['-date', 'shift']

    def __str__(self):
        return f"Handover ({self.date}) - {self.shift.name} [{self.outgoing_supervisor} ➔ {self.incoming_supervisor}]"

    @property
    def expected_handover_time(self):
        return self.shift.handover_time

    @property
    def expected_takeover_time(self):
        return self.shift.takeover_time

    def clean(self):
        """Ensure handover/takeover occur within ±15 minutes of expected shift times."""
        self.validate_scope_integrity()
        for dt_field, expected_time, label in [
            ('handed_over_at', self.expected_handover_time, "Handover"),
            ('taken_over_at', self.expected_takeover_time, "Takeover")
        ]:
            actual = getattr(self, dt_field)
            if actual and expected_time:
                expected_dt = datetime.combine(self.date, expected_time)
                if timezone.is_aware(actual):
                    expected_dt = timezone.make_aware(expected_dt, timezone.get_current_timezone())
                window_start = expected_dt - timedelta(minutes=15)
                window_end = expected_dt + timedelta(minutes=15)
                if not (window_start <= actual <= window_end):
                    raise ValidationError(
                        f"{label} must occur within ±15 minutes of {expected_time.strftime('%H:%M')}."
                    )

    def validate_scope_integrity(self):
        errors = {}
        if self.shift_id:
            ordinary_sections = set()
            for field_name in ("outgoing_supervisor", "incoming_supervisor"):
                person = getattr(self, field_name, None)
                if not person or person.is_superuser:
                    continue
                if person.assigned_treatment_plant_id != self.shift.treatment_plant_id:
                    errors[field_name] = "The supervisor must belong to the shift's treatment plant."
                if not person.section_id or not ShiftSectionRequirement.objects.filter(
                    shift_id=self.shift_id,
                    section_id=person.section_id,
                ).exists():
                    errors[field_name] = "The supervisor must belong to a section configured for this shift."
                else:
                    ordinary_sections.add(person.section_id)
            if len(ordinary_sections) > 1:
                errors["incoming_supervisor"] = "Both supervisors must belong to the same treatment plant section."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        user_ids = sorted({
            user_id
            for user_id in (self.outgoing_supervisor_id, self.incoming_supervisor_id)
            if user_id
        })
        with transaction.atomic():
            list(User.objects.select_for_update().filter(pk__in=user_ids).order_by("pk"))
            self.validate_scope_integrity()
            if self.date:
                for user_id in user_ids:
                    if AnnualLeave.is_unavailable(user_id, self.date):
                        raise ValidationError("A staff member marked on annual leave or off duty cannot be assigned a shift handover.")
            super().save(*args, **kwargs)

    @classmethod
    def create_for_shift_bulk(cls, shift, date_, outgoing_supervisor=None, incoming_supervisor=None, notes=""):
        """
        Fully bulked handover creation: autopick supervisors and bulk-update all assignments.
        """
        assignments_qs = ShiftAssignment.objects.filter(
            shift=shift,
            date=date_,
            is_deleted=False
        ).select_related('staff', 'supervisor')

        assignments = list(assignments_qs)
        assignment_sections = {assignment.staff.section_id for assignment in assignments}
        if len(assignment_sections) > 1:
            raise ValidationError("A shift handover cannot combine assignments from multiple sections.")
        assignment_section_id = next(iter(assignment_sections), None)

        # Compile pending work
        pending_summary = "\n".join(
            f"{a.staff.get_full_name()}: {getattr(a, 'remarks', 'No remarks')}"
            for a in assignments
        ) or "No pending work."

        # Auto-pick outgoing supervisor if missing
        if not outgoing_supervisor and assignments:
            outgoing_supervisor = ShiftSupervisor.get_active_supervisor(
                treatment_plant_id=shift.treatment_plant_id,
                section_id=assignment_section_id,
                shift_id=shift.pk,
                assignment_date=date_,
            )

        # Default incoming supervisor
        if not incoming_supervisor:
            incoming_supervisor = outgoing_supervisor

        supervisor_sections = {
            person.section_id
            for person in (outgoing_supervisor, incoming_supervisor)
            if person and not person.is_superuser and person.section_id
        }
        if assignment_section_id and any(section_id != assignment_section_id for section_id in supervisor_sections):
            raise ValidationError("The handover supervisors must belong to the assigned staff section.")
        if len(supervisor_sections) > 1:
            raise ValidationError("Both handover supervisors must belong to the same section.")

        with transaction.atomic():
            # Create handover
            handover = cls.objects.create(
                shift=shift,
                date=date_,
                outgoing_supervisor=outgoing_supervisor,
                incoming_supervisor=incoming_supervisor,
                handover_notes=notes,
                pending_work=pending_summary,
                is_taken_over=bool(incoming_supervisor)
            )

            if assignments:
                for assignment in assignments_qs.select_for_update().select_related("staff", "handover_to"):
                    old_handover_to_id = assignment.handover_to_id
                    assignment.handover_to = incoming_supervisor
                    assignment.save(update_fields=("handover_to",))
                    AuditMixin.create_audit(
                        user=incoming_supervisor,
                        action="update",
                        instance=assignment,
                        before={"handover_to": old_handover_to_id},
                        after={"handover_to": incoming_supervisor.pk if incoming_supervisor else None},
                    )

            # Audit the handover creation
            AuditMixin.create_audit(
                user=outgoing_supervisor,
                action="create",
                instance=handover,
                after={"pending_work": pending_summary}
            )

        return handover

class Apparatus(AuditMixin, models.Model):
    name = models.CharField(max_length=100, unique=True)
    equipment = models.OneToOneField(Equipment, on_delete=models.CASCADE, related_name='apparatus')
    description = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.equipment_id and (
            not self.equipment.section_id
            or not self.equipment.section.treatment_plant_id
        ):
            raise ValidationError({"equipment": "Apparatus equipment must belong to a section and treatment plant."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

APPARATUS_STATUS_CHOICES = [
    ('working', 'Working'),
    ('needs_repair', 'Needs Repair'),
    ('out_of_service', 'Out of Service'),
]
class ApparatusCondition(AuditMixin, models.Model):
    handover = models.ForeignKey(
        ShiftHandover,
        on_delete=models.CASCADE,
        related_name='apparatus_conditions'
    )
    apparatus = models.ForeignKey(
        Apparatus,
        on_delete=models.CASCADE,
        related_name='conditions'
    )
    status = models.CharField(
        max_length=20,
        choices=APPARATUS_STATUS_CHOICES,
        default='working'
    )
    remarks = models.TextField(blank=True, null=True)

    class Meta:
        unique_together = ('handover', 'apparatus')
        ordering = ['handover', 'apparatus']

    def __str__(self):
        return f"{self.apparatus.name}: {self.status}"

    def clean(self):
        super().clean()
        if not self.handover_id or not self.apparatus_id:
            return
        equipment = self.apparatus.equipment
        section = equipment.section
        if (
            not section.treatment_plant_id
            or section.treatment_plant_id != self.handover.shift.treatment_plant_id
            or not ShiftSectionRequirement.objects.filter(
                shift_id=self.handover.shift_id,
                section_id=section.pk,
            ).exists()
        ):
            raise ValidationError({"apparatus": "The apparatus and handover must belong to the same treatment plant and section."})
        supervisor_sections = {
            person.section_id
            for person in (self.handover.outgoing_supervisor, self.handover.incoming_supervisor)
            if person and not person.is_superuser and person.section_id
        }
        if supervisor_sections and section.pk not in supervisor_sections:
            raise ValidationError({"apparatus": "The apparatus must belong to the handover supervisors' section."})

    def save(self, *args, **kwargs):
        self.full_clean()
        with transaction.atomic():
            # Capture previous status for audit
            previous_status = None
            if self.pk:
                prev = ApparatusCondition.objects.filter(pk=self.pk).first()
                previous_status = prev.status if prev else None

            super().save(*args, **kwargs)

            # Update linked equipment status if it changed
            if self.apparatus and getattr(self.apparatus, 'equipment', None):
                equipment = self.apparatus.equipment
                new_status = get_status_by_name(self.status)
                old_equipment_status = equipment.status

                if new_status and (not old_equipment_status or old_equipment_status.name.lower() != new_status.name.lower()):
                    equipment.status = new_status
                    equipment.save(update_fields=['status'])

                    # Audit the equipment status change
                    AuditMixin.create_audit(
                        user=None,
                        action='update',
                        instance=equipment,
                        before={'status': old_equipment_status.name if old_equipment_status else None},
                        after={'status': new_status.name}
                    )

            AuditMixin.create_audit(
                user=None,
                action='update' if previous_status else 'create',
                instance=self,
                before={'status': previous_status} if previous_status else None,
                after={'status': self.status}
            )
