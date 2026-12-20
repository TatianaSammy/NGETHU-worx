"""Canonical Django model registry for WSP assessments, operations and telemetry.

The former ``models_ops`` and ``models_metrics`` modules re-export models from here
so all WSP model definitions are registered exactly once.
"""

from __future__ import annotations
import uuid
import asyncio
import logging
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.core.exceptions import ValidationError
from django.core.cache import cache
from django.db import models, transaction
from django.db.models import (
    F, Sum, Avg, FloatField, UniqueConstraint, Index, Q
)
from django.utils.text import slugify
from django.utils import timezone
from django.contrib.auth import get_user_model
from django.dispatch import receiver
from django.db.models.signals import post_save
from colorfield.fields import ColorField
from asgiref.sync import async_to_sync, sync_to_async

# Optional Celery integration (if available)
try:
    from wsp.tasks import handle_response_postsave
    CELERY_AVAILABLE = True
except Exception:
    CELERY_AVAILABLE = False

# Channels layer
from channels.layers import get_channel_layer

User = get_user_model()
logger = logging.getLogger(__name__)


# ------------------------------------------------------------------------------
# Abstract Mixins
# ------------------------------------------------------------------------------

class TimeStamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SoftDeleteMixin(models.Model):
    is_active = models.BooleanField(default=True, db_index=True)

    def delete(self, *args, **kwargs):
        """Soft delete to retain data for analytics consistency."""
        self.is_active = False
        self.save(update_fields=["is_active", "updated_at"])

    class Meta:
        abstract = True


class RichDocMixin(models.Model):
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        abstract = True


class BaseUUID(TimeStamped, SoftDeleteMixin, RichDocMixin):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


# ------------------------------------------------------------------------------
# Core Domain Models
# ------------------------------------------------------------------------------

class Category(BaseUUID):
    name = models.CharField(max_length=255, unique=True)
    slug = models.SlugField(max_length=255, unique=True, blank=True)

    class Meta:
        ordering = ["name"]
        indexes = [Index(fields=["slug"])]
        verbose_name_plural = "Categories"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    # --- Cached aggregations (with namespace versioning) ---
    def _cache_key(self, survey=None, metric="total"):
        version = cache.get(f"survey:{getattr(survey, 'id', 'all')}:ver", 1)
        return f"cat:{self.id}:surv:{getattr(survey, 'id', 'all')}:v{version}:{metric}"

    def total_score(self, survey=None) -> Decimal:
        key = self._cache_key(survey, "total")
        if cached := cache.get(key):
            return cached

        qs = Response.objects.filter(question__thematic_area__category=self)
        if survey:
            qs = qs.filter(survey=survey)

        total = qs.annotate(
            avg_score=(F("self_option__score") + F("supervisor_option__score")) / 2
        ).aggregate(total=Sum("avg_score"))["total"] or 0.0

        total = Decimal(total)
        cache.set(key, total, timeout=300)
        return total

    def average_score(self, survey=None) -> Decimal:
        key = self._cache_key(survey, "avg")
        if cached := cache.get(key):
            return cached

        qs = Response.objects.filter(question__thematic_area__category=self)
        if survey:
            qs = qs.filter(survey=survey)

        avg = qs.annotate(
            avg_score=(F("self_option__score") + F("supervisor_option__score")) / 2
        ).aggregate(avg=Avg("avg_score"))["avg"] or 0.0

        avg = Decimal(avg)
        cache.set(key, avg, timeout=300)
        return avg


class ThematicArea(BaseUUID):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="areas")
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, blank=True)

    class Meta:
        ordering = ["name"]
        unique_together = [("category", "name")]
        indexes = [Index(fields=["slug"])]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.category.name} – {self.name}"

    def total_score(self, survey=None) -> Decimal:
        qs = Response.objects.filter(question__thematic_area=self)
        if survey:
            qs = qs.filter(survey=survey)
        total = qs.annotate(
            avg_score=(F("self_option__score") + F("supervisor_option__score")) / 2
        ).aggregate(total=Sum("avg_score"))["total"] or 0.0
        return Decimal(total)

    def average_score(self, survey=None) -> Decimal:
        qs = Response.objects.filter(question__thematic_area=self)
        if survey:
            qs = qs.filter(survey=survey)
        avg = qs.annotate(
            avg_score=(F("self_option__score") + F("supervisor_option__score")) / 2
        ).aggregate(avg=Avg("avg_score"))["avg"] or 0.0
        return Decimal(avg)


class ThematicGroup(BaseUUID):
    name = models.CharField(max_length=255, unique=True)
    areas = models.ManyToManyField(ThematicArea, related_name="groups", blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def total_score(self, survey=None) -> Decimal:
        qs = Response.objects.filter(question__thematic_area__in=self.areas.all())
        if survey:
            qs = qs.filter(survey=survey)
        total = qs.annotate(
            avg_score=(F("self_option__score") + F("supervisor_option__score")) / 2
        ).aggregate(total=Sum("avg_score"))["total"] or 0.0
        return Decimal(total)

    def average_score(self, survey=None) -> Decimal:
        qs = Response.objects.filter(question__thematic_area__in=self.areas.all())
        if survey:
            qs = qs.filter(survey=survey)
        avg = qs.annotate(
            avg_score=(F("self_option__score") + F("supervisor_option__score")) / 2
        ).aggregate(avg=Avg("avg_score"))["avg"] or 0.0
        return Decimal(avg)


class OperationalUnit(BaseUUID):
    name = models.CharField(max_length=255, unique=True)
    slug = models.SlugField(max_length=255, unique=True, blank=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


# ------------------------------------------------------------------------------
# Survey and Analytics Models
# ------------------------------------------------------------------------------

class Survey(BaseUUID):
    unit = models.ForeignKey(OperationalUnit, on_delete=models.CASCADE, related_name="surveys")
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    share_state = models.CharField(
        max_length=20,
        choices=[("disabled", "Disabled"), ("public", "Public")],
        default="disabled",
    )
    share_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    share_expires_at = models.DateTimeField(null=True, blank=True)
    average_score = models.DecimalField(max_digits=6, decimal_places=2, default=0)

    class Meta:
        ordering = ["-created_at"]
        constraints = [UniqueConstraint(fields=["unit", "name"], name="unique_survey_per_unit")]
        indexes = [Index(fields=["slug"]), Index(fields=["share_uuid"])]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def total_score(self) -> Decimal:
        total = self.responses.annotate(
            avg_score=(F("self_option__score") + F("supervisor_option__score")) / 2
        ).aggregate(total=Sum("avg_score"))["total"] or 0.0
        return Decimal(total)

    def recalc_average(self):
        """Recalculate weighted average score."""
        agg = self.responses.annotate(
            weighted_score=((F("self_option__score") + F("supervisor_option__score")) / 2) * F("question__weight")
        ).aggregate(
            total_weighted=Sum("weighted_score"),
            total_weight=Sum("question__weight", output_field=FloatField())
        )
        total_weighted = agg["total_weighted"] or 0.0
        total_weight = agg["total_weight"] or 1.0
        self.average_score = Decimal(total_weighted / total_weight)

    @property
    def completion_rate(self) -> float:
        total_qs = self.responses.values("question").distinct().count()
        answered_qs = self.responses.exclude(Q(self_option=None) & Q(supervisor_option=None)).count()
        return round((answered_qs / total_qs) * 100, 2) if total_qs else 0.0

    def hierarchical_report(self):
        """Nested analytics report for API/GraphQL consumers."""
        report = {}
        areas = (
            ThematicArea.objects
            .filter(questions__responses__survey=self)
            .prefetch_related("questions__options", "category")
            .distinct()
        )
        for area in areas:
            cat_name = area.category.name
            report.setdefault(cat_name, {})
            area_dict = {
                "total_score": float(area.total_score(self)),
                "average_score": float(area.average_score(self)),
                "questions": [
                    {
                        "text": q.text,
                        "weight": float(q.weight),
                        "total_score": float(q.options.aggregate(total=Sum("score"))["total"] or 0.0)
                    }
                    for q in area.questions.all()
                ]
            }
            report[cat_name][area.name] = area_dict
        return report

    def invalidate_cache(self):
        """Increment survey-level cache version."""
        cache.incr(f"survey:{self.id}:ver", ignore_key_check=True)

    def __str__(self):
        return f"{self.name} ({self.unit})"


# ------------------------------------------------------------------------------
# Question Models
# ------------------------------------------------------------------------------

class Question(BaseUUID):
    thematic_area = models.ForeignKey(ThematicArea, on_delete=models.CASCADE, related_name="questions")
    text = models.TextField()
    weight = models.DecimalField(
        max_digits=5, decimal_places=2, default=1,
        validators=[MinValueValidator(Decimal("0.1"))]
    )

    class Meta:
        ordering = ["thematic_area__name", "created_at"]

    def __str__(self):
        return self.text[:60]


class Option(BaseUUID):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="options")
    text = models.CharField(max_length=255)
    score = models.DecimalField(max_digits=5, decimal_places=2)
    color = ColorField(default="#FFFFFF")

    class Meta:
        ordering = ["created_at"]
        constraints = [UniqueConstraint(fields=["question", "text"], name="uniq_option")]

    def __str__(self):
        return f"{self.text} ({self.score})"


# ------------------------------------------------------------------------------
# Response Models
# ------------------------------------------------------------------------------

class Response(BaseUUID):
    survey = models.ForeignKey(Survey, on_delete=models.CASCADE, related_name="responses")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="responses")
    self_option = models.ForeignKey(
        Option, on_delete=models.SET_NULL, null=True, blank=True, related_name="self_responses"
    )
    supervisor_option = models.ForeignKey(
        Option, on_delete=models.SET_NULL, null=True, blank=True, related_name="supervisor_responses"
    )
    respondent = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="submitted_responses"
    )
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="supervised_responses"
    )
    completed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["question__thematic_area__name", "question__text"]
        constraints = [UniqueConstraint(fields=["survey", "question", "respondent"], name="uniq_response_per_user_question")]
        indexes = [Index(fields=["survey", "question"])]

    @property
    def average_score(self) -> Decimal:
        values = [
            self.self_option.score if self.self_option else None,
            self.supervisor_option.score if self.supervisor_option else None
        ]
        values = [v for v in values if v is not None]
        return Decimal(sum(values) / len(values)) if values else Decimal("0")

    async def notify_dashboard(self):
        """Async dashboard notification via Channels."""
        layer = get_channel_layer()
        if not layer:
            return
        group = f"dashboard_updates_{self.survey.unit_id}"
        await layer.group_send(group, {"type": "send_update", "data": {"survey_id": str(self.survey.id)}})

    def save(self, *args, **kwargs):
        """Atomic, async-safe, and optionally Celery-backed save logic."""
        is_new = self._state.adding
        with transaction.atomic():
            super().save(*args, **kwargs)
            self.survey.recalc_average()
            self.survey.save(update_fields=["average_score"])
            self.survey.invalidate_cache()

        if CELERY_AVAILABLE:
            handle_response_postsave.delay(str(self.pk))
        else:
            # Fallback async notification
            async_to_sync(self.notify_dashboard)()

    def __str__(self):
        return f"{self.survey} – {self.question.text[:40]}"


# ------------------------------------------------------------------------------
# Response History + Signals
# ------------------------------------------------------------------------------

class ResponseHistory(BaseUUID):
    response = models.ForeignKey(Response, on_delete=models.CASCADE, related_name="history")
    survey = models.ForeignKey(Survey, on_delete=models.CASCADE, related_name="history")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="history")
    self_option = models.ForeignKey(Option, on_delete=models.SET_NULL, null=True, blank=True, related_name="hist_self_opt")
    supervisor_option = models.ForeignKey(Option, on_delete=models.SET_NULL, null=True, blank=True, related_name="hist_supervisor_opt")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="response_histories")
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at"]
        indexes = [Index(fields=["survey", "question"])]

    def __str__(self):
        return f"History {self.response_id} @ {self.changed_at}"


@receiver(post_save, sender=Response, dispatch_uid="create_response_history_signal")
def create_response_history(sender, instance, **kwargs):
    """Auto-track every change to a response."""
    try:
        ResponseHistory.objects.create(
            response=instance,
            survey=instance.survey,
            question=instance.question,
            self_option=instance.self_option,
            supervisor_option=instance.supervisor_option,
            user=instance.respondent or instance.supervisor,
        )
    except Exception as e:
        logger.warning(f"Failed to create ResponseHistory: {e}")


# ------------------------------------------------------------------------------
# Dashboard Layout
# ------------------------------------------------------------------------------

class DashboardWidgetLayout(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="widget_layouts")
    unit = models.ForeignKey(OperationalUnit, on_delete=models.CASCADE, null=True, blank=True)
    widget_name = models.CharField(max_length=100)
    x = models.PositiveIntegerField(default=0)
    y = models.PositiveIntegerField(default=0)
    width = models.PositiveIntegerField(default=4)
    height = models.PositiveIntegerField(default=4)
    collapsed = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "unit", "widget_name")
        ordering = ["y", "x"]

    def __str__(self):
        return f

# WSP operations and task telemetry share this canonical model module.

class WSPAssessment(models.Model):
    """Stores WSP Development, Implementation, Verification, and Repository assessments."""

    PHASE_CHOICES = [
        ("development", "WSP Development"),
        ("implementation", "WSP Implementation"),
        ("verification", "WSP Verification"),
        ("repository", "WSP Repository"),
    ]
    UNIT_CATEGORY_CHOICES = [
        ("catchment", "Catchment"),
        ("dam", "Dam"),
        ("treatment_plant", "Treatment plant"),
        ("region", "Region"),
    ]
    DEPARTMENT_CHOICES = [
        ("Production", "Production"),
        ("Distribution network", "Distribution network"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    phase = models.CharField(max_length=24, choices=PHASE_CHOICES, default="development", db_index=True)
    unit_category = models.CharField(max_length=32, choices=UNIT_CATEGORY_CHOICES, default="treatment_plant")
    department = models.CharField(max_length=64, choices=DEPARTMENT_CHOICES, default="Production")
    operational_unit_name = models.CharField(max_length=120, default="Ngethu", db_index=True)
    station_head_name = models.CharField(max_length=160, blank=True, default="")
    business_process_owner = models.CharField(max_length=160, blank=True, default="")
    period_from = models.DateField(null=True, blank=True)
    period_to = models.DateField(null=True, blank=True)
    matrix_responses = models.JSONField(default=dict, blank=True)
    section_scores = models.JSONField(default=list, blank=True)
    implementation_data = models.JSONField(default=dict, blank=True)
    total_score = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"))
    evidence_file = models.FileField(upload_to="wsp/assessments/", null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    assessor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_assessments"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "WSP Assessment"
        verbose_name_plural = "WSP Assessments"

    def __str__(self) -> str:
        return f"{self.get_phase_display()} — {self.operational_unit_name} ({self.total_score}%)"


class WaterSafetyIncident(models.Model):
    """Top-10 and historical Water Safety Incidents with FRC/pH alert level rules."""

    CATEGORY_CHOICES = [
        ("water_quality", "Water Quality"),
        ("water_quantity", "Water Quantity"),
    ]
    FACILITY_CHOICES = [
        ("reservoirs", "Reservoirs"),
        ("transmission", "Transmission Network"),
        ("distribution", "Distribution Network"),
        ("catchments", "Catchments"),
        ("treatment_plant", "Treatment Plants"),
    ]
    ZONE_CHOICES = [
        ("green", "Green (Routine)"),
        ("amber", "Amber (1-hr Internal Alert)"),
        ("red_low", "Red Low (<0.20 mg/L FRC)"),
        ("red_high", "Red High (>1.0 mg/L FRC)"),
        ("red", "Red Critical (Regulator + NCR)"),
    ]
    STATUS_CHOICES = [
        ("open", "Open"),
        ("in_progress", "In Progress"),
        ("escalated", "Escalated (TD / MD)"),
        ("resolved", "Resolved"),
    ]

    incident_code = models.CharField(max_length=32, unique=True, blank=True)
    category = models.CharField(max_length=24, choices=CATEGORY_CHOICES, default="water_quality", db_index=True)
    facility_type = models.CharField(max_length=32, choices=FACILITY_CHOICES, default="reservoirs", db_index=True)
    location_name = models.CharField(max_length=160, db_index=True)
    occurrence_date = models.DateField(default=timezone.localdate, db_index=True)
    occurrence_time = models.TimeField(default=timezone.localtime)
    parameter_name = models.CharField(max_length=40, blank=True, default="")
    measured_value = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    alert_zone = models.CharField(max_length=16, choices=ZONE_CHOICES, default="green")
    regulator_report_required = models.BooleanField(default=False)
    internal_report_timeline = models.CharField(max_length=64, blank=True, default="Not applicable")
    description = models.TextField()
    impact_summary = models.TextField(blank=True, default="")
    steps_taken = models.TextField(blank=True, default="")
    resolution_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="open", db_index=True)
    ncr_reference = models.CharField(max_length=64, blank=True, default="")
    alert_recipients = models.CharField(max_length=200, blank=True, default="QAM, PM, TWC")
    alert_sent_at = models.DateTimeField(null=True, blank=True)
    escalated_to_executive = models.BooleanField(default=False)
    reported_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_reported_incidents"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-occurrence_date", "-created_at"]
        verbose_name = "Water Safety Incident"
        verbose_name_plural = "Water Safety Incidents"

    def save(self, *args, **kwargs):
        if not self.incident_code:
            self.incident_code = f"WSP-{timezone.now().strftime('%y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.incident_code} ({self.get_category_display()} @ {self.location_name})"


class ChemicalDosageWorkOrder(models.Model):
    """Chemical dosage calculation, work-order generation, delegation, and 3-stage sign-off."""

    CHEMICAL_CHOICES = [
        ("alum", "Aluminium Sulphate"),
        ("soda_ash", "Soda Ash"),
        ("powder_chlorine", "Powder Chlorine"),
        ("pac", "Polyaluminium Chloride (PAC)"),
    ]
    SEASON_CHOICES = [
        ("rainy", "Rainy Season"),
        ("dry", "Dry Season"),
    ]
    STAGE_CHOICES = [
        ("generated", "Work Order Generated"),
        ("delegated", "Delegated to Operator"),
        ("mixed", "Mixed & Operator Signed"),
        ("verified", "Supervisor Verified"),
        ("closed", "TWO Approved & Closed"),
    ]

    work_order_no = models.CharField(max_length=40, unique=True, blank=True)
    treatment_plant_name = models.CharField(max_length=120, default="Ngethu", db_index=True)
    plant_phase = models.CharField(max_length=80, blank=True, default="Phase I / II")
    chemical_type = models.CharField(max_length=24, choices=CHEMICAL_CHOICES, db_index=True)
    season = models.CharField(max_length=16, choices=SEASON_CHOICES, default="rainy", db_index=True)
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    optimum_dose_mg_l = models.DecimalField(max_digits=10, decimal_places=3)
    plant_flow_m3_hr = models.DecimalField(max_digits=12, decimal_places=2)
    purity_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("100.00"))
    theoretical_kg_hr = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal("0.0000"))
    corrected_kg_hr = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal("0.0000"))
    corrected_kg_day = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    pack_unit = models.CharField(max_length=20, default="bags")
    packs_per_day = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    lab_test_reference = models.CharField(max_length=120, blank=True, default="")

    stage = models.CharField(max_length=20, choices=STAGE_CHOICES, default="generated", db_index=True)
    delegated_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_wo_delegated_by"
    )
    assigned_operator_name = models.CharField(max_length=120, blank=True, default="")
    operator_signed_at = models.DateTimeField(null=True, blank=True)
    operator_signature = models.CharField(max_length=120, blank=True, default="")
    supervisor_verified_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_wo_verified_by"
    )
    supervisor_verified_at = models.DateTimeField(null=True, blank=True)
    two_approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_wo_approved_by"
    )
    two_approved_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-recorded_at"]
        verbose_name = "Chemical Dosage Work Order"
        verbose_name_plural = "Chemical Dosage Work Orders"

    def save(self, *args, **kwargs):
        if not self.work_order_no:
            self.work_order_no = f"WO-{timezone.now().strftime('%y%m%d%H')}-{uuid.uuid4().hex[:4].upper()}"
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.work_order_no} ({self.get_chemical_type_display()} @ {self.treatment_plant_name})"


class ChemicalFlowLog(models.Model):
    """Hourly chemical feed flow-rate tracking with 2-hourly supervisor sign-off."""

    METHOD_CHOICES = [
        ("flow_meter", "Chemical Flow Meter"),
        ("volumetric", "Volumetric Calibration Cylinder"),
    ]
    SHIFT_CHOICES = [
        ("Day", "Day Shift"),
        ("Night", "Night Shift"),
        ("Morning", "Morning Shift"),
        ("Afternoon", "Afternoon Shift"),
    ]

    treatment_plant_name = models.CharField(max_length=120, default="Ngethu", db_index=True)
    chemical_type = models.CharField(
        max_length=24, choices=ChemicalDosageWorkOrder.CHEMICAL_CHOICES, default="alum"
    )
    log_date = models.DateField(default=timezone.localdate, db_index=True)
    hour_slot = models.PositiveSmallIntegerField(help_text="Hour of day 0-23")
    shift_name = models.CharField(max_length=24, choices=SHIFT_CHOICES, default="Day")
    measurement_method = models.CharField(max_length=20, choices=METHOD_CHOICES, default="flow_meter")
    flow_rate_l_hr = models.DecimalField(max_digits=10, decimal_places=2)
    target_rate_l_hr = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    supervisor_confirmed = models.BooleanField(default=False, help_text="Confirmed at 2-hour interval")
    confirmed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_flow_confirmed"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    operator = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_flow_logged"
    )
    shift_report_emailed_at = models.DateTimeField(null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-log_date", "-hour_slot"]
        verbose_name = "Chemical Flow Rate Log"
        verbose_name_plural = "Chemical Flow Rate Logs"

    def __str__(self) -> str:
        return f"{self.treatment_plant_name} {self.get_chemical_type_display()} @ {self.hour_slot:02d}:00 = {self.flow_rate_l_hr} L/hr"


class WSPEquipmentStatus(models.Model):
    """Lab Equipment location, servicing, calibration, and movement tracking."""

    STATUS_CHOICES = [
        ("operational", "Operational"),
        ("maintenance", "Under Maintenance / Repair"),
        ("out_of_service", "Out of Service (QAC Failure)"),
    ]

    equipment = models.ForeignKey(
        "inventory.Equipment", on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_statuses"
    )
    equipment_name = models.CharField(max_length=160, db_index=True)
    serial_number = models.CharField(max_length=120, blank=True, default="")
    current_lab_location = models.CharField(max_length=160, default="Central Lab / Ngethu")
    movement_history = models.TextField(blank=True, default="")
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default="operational", db_index=True)
    servicing_company = models.CharField(max_length=160, blank=True, default="")
    last_calibration_date = models.DateField(null=True, blank=True)
    next_calibration_date = models.DateField(null=True, blank=True, db_index=True)
    qac_failure_flag = models.BooleanField(default=False)
    responsible_chemist = models.CharField(max_length=120, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["next_calibration_date", "equipment_name"]
        verbose_name = "WSP Lab Equipment Status"
        verbose_name_plural = "WSP Lab Equipment Statuses"

    def __str__(self) -> str:
        return f"{self.equipment_name} @ {self.current_lab_location} ({self.get_status_display()})"


class WSPChemicalStock(models.Model):
    """Lab reagent & chemical container/ampoule inventory with low-stock reorder alerts."""

    reagent = models.ForeignKey(
        "inventory.LaboratoryReagent", on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_stocks"
    )
    chemical_name = models.CharField(max_length=160, db_index=True)
    lab_location = models.CharField(max_length=160, default="Central Laboratory")
    unit_container = models.CharField(max_length=40, default="bottles")
    current_count = models.PositiveIntegerField(default=0)
    ideal_count = models.PositiveIntegerField(default=10)
    expiry_date = models.DateField(null=True, blank=True)
    responsible_chemist = models.CharField(max_length=120, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["chemical_name"]
        verbose_name = "WSP Lab Chemical Stock"
        verbose_name_plural = "WSP Lab Chemical Stocks"

    @property
    def is_low_stock(self) -> bool:
        return self.current_count < self.ideal_count

    def __str__(self) -> str:
        return f"{self.chemical_name} ({self.current_count}/{self.ideal_count} {self.unit_container})"


class CatchmentWQI(models.Model):
    """Monthly Weighted Arithmetic Water Quality Index across the 5 NCWSC catchments."""

    CATCHMENT_CHOICES = [
        ("Kikuyu 1", "Kikuyu 1"),
        ("Kikuyu 2", "Kikuyu 2"),
        ("Ndakaini", "Ndakaini"),
        ("Ruiru Dam", "Ruiru Dam"),
        ("Sasumua Dam", "Sasumua Dam"),
    ]

    catchment_name = models.CharField(max_length=64, choices=CATCHMENT_CHOICES, db_index=True)
    month = models.DateField(default=timezone.localdate, db_index=True)
    ph = models.FloatField(default=7.2)
    turbidity = models.FloatField(default=2.0)
    ecoli = models.FloatField(default=0.0)
    tds = models.FloatField(default=150.0)
    iron = models.FloatField(default=0.1)
    manganese = models.FloatField(default=0.03)
    nitrate = models.FloatField(default=3.0)
    dissolved_oxygen = models.FloatField(default=7.5)
    color_tcu = models.FloatField(default=5.0)
    conductivity = models.FloatField(default=220.0)

    wqi_score = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    rating_band = models.CharField(max_length=32, default="Good")
    k_constant = models.DecimalField(max_digits=8, decimal_places=5, default=Decimal("0.00000"))
    calculation_breakdown = models.JSONField(default=list, blank=True)
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_wqi_records"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-month", "catchment_name"]
        verbose_name = "Catchment WQI Record"
        verbose_name_plural = "Catchment WQI Records"

    def __str__(self) -> str:
        return f"{self.catchment_name} ({self.month:%Y-%m}): WQI={self.wqi_score} ({self.rating_band})"


class ChemicalMSDS(models.Model):
    """Material Safety Data Sheets & emergency response guide for water treatment chemicals."""

    chemical_name = models.CharField(max_length=160)
    chemical_code = models.CharField(max_length=40, unique=True)
    hazard_class = models.CharField(max_length=120)
    un_number = models.CharField(max_length=40, blank=True, default="")
    ppe_required = models.TextField()
    handling_protocol = models.TextField()
    first_aid_steps = models.TextField()
    emergency_evacuation = models.TextField()
    document_file = models.FileField(upload_to="wsp/msds/", null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["chemical_name"]
        verbose_name = "Chemical MSDS"
        verbose_name_plural = "Chemical MSDS Library"

    def __str__(self) -> str:
        return f"{self.chemical_code} — {self.chemical_name}"


class OSHIncident(models.Model):
    """Occupational Safety & Health incident register."""

    SEVERITY_CHOICES = [
        ("minor", "Minor / Near Miss"),
        ("moderate", "Moderate (First Aid)"),
        ("severe", "Severe (Medical / Evacuation)"),
    ]

    incident_date = models.DateField(default=timezone.localdate, db_index=True)
    facility_name = models.CharField(max_length=160)
    chemical_involved = models.CharField(max_length=120, blank=True, default="None")
    injury_or_hazard = models.CharField(max_length=255)
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default="minor")
    corrective_action = models.TextField(blank=True, default="")
    reported_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_osh_incidents"
    )
    alert_sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-incident_date", "-created_at"]
        verbose_name = "OSH Incident"
        verbose_name_plural = "OSH Incidents"

    def __str__(self) -> str:
        return f"{self.incident_date} — {self.facility_name}: {self.injury_or_hazard}"


class OSHBriefing(models.Model):
    """OSH Safety briefings / presentations shared with Section Heads."""

    title = models.CharField(max_length=200)
    target_section = models.CharField(max_length=120, default="All Sections")
    summary = models.TextField()
    attachment = models.FileField(upload_to="wsp/osh_briefings/", null=True, blank=True)
    shared_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_osh_briefings"
    )
    shared_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-shared_at"]
        verbose_name = "OSH Briefing"
        verbose_name_plural = "OSH Briefings"

    def __str__(self) -> str:
        return f"{self.title} ({self.target_section})"


class DisinfectionCTRecord(models.Model):
    """52-Week Disinfection Profile CT calculation & US EPA / WHO target tracking."""

    OPTION_CHOICES = [
        ("option1", "Option 1 (Plant-Wide T10)"),
        ("option2", "Option 2 (Conservative Compartment 0.85x)"),
    ]

    treatment_plant_name = models.CharField(max_length=120, default="Ngethu", db_index=True)
    year = models.PositiveIntegerField(default=2026, db_index=True)
    week_number = models.PositiveSmallIntegerField(db_index=True)
    min_cl2_mg_l = models.DecimalField(max_digits=8, decimal_places=3)
    max_ph = models.DecimalField(max_digits=6, decimal_places=2)
    min_temp_c = models.DecimalField(max_digits=6, decimal_places=2)
    reservoir_volume_m3 = models.DecimalField(max_digits=12, decimal_places=2)
    peak_flow_m3_min = models.DecimalField(max_digits=10, decimal_places=2)
    baffling_factor = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.50"))
    option_mode = models.CharField(max_length=16, choices=OPTION_CHOICES, default="option1")

    tdt_min = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    t_contact_min = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    ct_calculated = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    ct_required = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    compliant = models.BooleanField(default=True)
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_ct_records"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["year", "week_number"]
        verbose_name = "Disinfection CT Record"
        verbose_name_plural = "Disinfection CT Records"

    def __str__(self) -> str:
        return f"{self.treatment_plant_name} {self.year} W{self.week_number}: CT={self.ct_calculated} vs {self.ct_required}"


class CCPTelemetryReading(models.Model):
    """Critical Control Point (CCP) SCADA / Manual limit monitoring."""

    STATUS_CHOICES = [
        ("normal", "Within Operational Limit"),
        ("warning", "Operational Limit Breach"),
        ("critical", "Critical Limit Breach (Immediate Alert)"),
    ]

    plant_name = models.CharField(max_length=120, default="Ngethu", db_index=True)
    parameter_name = models.CharField(max_length=100, db_index=True)
    unit = models.CharField(max_length=24, default="mg/L")
    measured_value = models.DecimalField(max_digits=10, decimal_places=3)
    operational_min = models.DecimalField(max_digits=10, decimal_places=3)
    operational_max = models.DecimalField(max_digits=10, decimal_places=3)
    critical_min = models.DecimalField(max_digits=10, decimal_places=3)
    critical_max = models.DecimalField(max_digits=10, decimal_places=3)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="normal", db_index=True)
    source_tag = models.CharField(max_length=64, blank=True, default="MANUAL")
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-recorded_at", "parameter_name"]
        verbose_name = "CCP Telemetry Reading"
        verbose_name_plural = "CCP Telemetry Readings"

    def __str__(self) -> str:
        return f"{self.plant_name} — {self.parameter_name}: {self.measured_value} {self.unit} ({self.status})"


class SanitarySurveyRecord(models.Model):
    """Sanitary Survey inspection score (<10 Red, 10-15 Yellow, >15 Green) with geo coordinates."""

    BAND_CHOICES = [
        ("red", "Red (<10: Without Covers + Fence)"),
        ("yellow", "Yellow (10-15: Broken Cover / Fence)"),
        ("green", "Green (>15: Intact Covers + Fence)"),
    ]

    facility_name = models.CharField(max_length=160, db_index=True)
    facility_code = models.CharField(max_length=40, blank=True, default="")
    facility_category = models.CharField(max_length=40, default="reservoir")
    survey_year = models.PositiveIntegerField(default=2026, db_index=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, default=Decimal("-1.286389"))
    longitude = models.DecimalField(max_digits=9, decimal_places=6, default=Decimal("36.817223"))
    score = models.PositiveSmallIntegerField(default=16)
    risk_band = models.CharField(max_length=16, choices=BAND_CHOICES, default="green")
    has_intact_covers = models.BooleanField(default=True)
    has_intact_fence = models.BooleanField(default=True)
    findings = models.TextField(blank=True, default="")
    assessor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_sanitary_surveys"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-survey_year", "facility_name"]
        verbose_name = "Sanitary Survey Record"
        verbose_name_plural = "Sanitary Survey Records"

    def __str__(self) -> str:
        return f"{self.facility_name} ({self.survey_year}): {self.score} ({self.risk_band})"


class ComplianceMonitoringRecord(models.Model):
    """Quarterly Verification Compliance Monitoring (Microbial & Physico-Chemical)."""

    GROUP_CHOICES = [
        ("Catchments", "Catchments"),
        ("Treatment Plants", "Treatment Plants"),
        ("Distribution Regions", "Distribution Regions"),
        ("Boreholes", "Boreholes"),
    ]
    QUARTER_CHOICES = [
        ("Q1", "Jan - March"),
        ("Q2", "April - July"),
        ("Q3", "July - September"),
        ("Q4", "October - December"),
    ]

    location_group = models.CharField(max_length=40, choices=GROUP_CHOICES, db_index=True)
    location_name = models.CharField(max_length=120, db_index=True)
    year = models.PositiveIntegerField(default=2026, db_index=True)
    quarter = models.CharField(max_length=8, choices=QUARTER_CHOICES, default="Q1", db_index=True)

    ecoli = models.FloatField(default=0.0)
    total_coliforms = models.FloatField(default=0.0)
    ph = models.FloatField(default=7.2)
    do = models.FloatField(default=7.0)
    alkalinity = models.FloatField(default=90.0)
    total_hardness = models.FloatField(default=100.0)
    iron = models.FloatField(default=0.05)
    manganese = models.FloatField(default=0.02)
    lead = models.FloatField(default=0.0)
    mercury = models.FloatField(default=0.0)
    aluminium = models.FloatField(default=0.05)

    performance_pct = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("100.00"))
    compliance_pct = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("100.00"))
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_compliance_records"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-year", "quarter", "location_group", "location_name"]
        verbose_name = "Compliance Monitoring Record"
        verbose_name_plural = "Compliance Monitoring Records"

    def __str__(self) -> str:
        return f"{self.location_name} {self.year} {self.quarter}: {self.compliance_pct}%"


class CustomerSurveyResponse(models.Model):
    """Customer Water Quality Satisfaction Survey (shareable link + yearly analysis)."""

    region_name = models.CharField(max_length=120, db_index=True)
    survey_year = models.PositiveIntegerField(default=2026, db_index=True)
    respondent_name = models.CharField(max_length=120, blank=True, default="Anonymous Customer")
    taste_score = models.PositiveSmallIntegerField(default=4)
    clarity_score = models.PositiveSmallIntegerField(default=4)
    odor_score = models.PositiveSmallIntegerField(default=4)
    reliability_score = models.PositiveSmallIntegerField(default=4)
    overall_satisfaction = models.PositiveSmallIntegerField(default=4)
    comments = models.TextField(blank=True, default="")
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at"]
        verbose_name = "Customer Survey Response"
        verbose_name_plural = "Customer Survey Responses"

    def __str__(self) -> str:
        return f"{self.region_name} ({self.survey_year}) — {self.overall_satisfaction}/5"


class WSPComplaint(models.Model):
    """Water Quality Complaint Tracking Tool & RTC recommendations."""

    RESAMPLE_CHOICES = [
        ("Yes", "Yes"),
        ("No", "No"),
    ]
    STATUS_CHOICES = [
        ("open", "Open"),
        ("investigating", "Investigating"),
        ("resolved", "Resolved"),
    ]

    period_label = models.CharField(max_length=64, default="2026 Q4", db_index=True)
    region = models.CharField(max_length=120, db_index=True)
    nature_of_complaint = models.CharField(max_length=200)
    findings_overview = models.TextField(help_text="Concise 3-sentence investigation overview")
    resolution_status = models.CharField(max_length=24, choices=STATUS_CHOICES, default="open", db_index=True)
    water_quality_status_after = models.CharField(max_length=160, blank=True, default="Pending verification")
    resampling_needed = models.CharField(max_length=8, choices=RESAMPLE_CHOICES, default="Yes")
    recommendation_to_rtc = models.TextField(blank=True, default="")
    logged_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="wsp_complaints"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "WSP Complaint"
        verbose_name_plural = "WSP Complaints"

    def __str__(self) -> str:
        return f"{self.region} — {self.nature_of_complaint} ({self.resolution_status})"

# Shared by WSP and Celery integrations; it remains owned by the WSP app.
class CeleryTaskMetric(models.Model):
    """Canonical execution metric shared by WSP dashboards and Celery integrations."""

    STATUS_CHOICES = [
        ("SUCCESS", "SUCCESS"),
        ("FAILURE", "FAILURE"),
        ("STARTED", "STARTED"),
        ("RETRY", "RETRY"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255, db_index=True)
    status = models.CharField(max_length=50, choices=STATUS_CHOICES, default="STARTED")
    runtime = models.FloatField(default=0.0)
    timestamp = models.DateTimeField(default=timezone.now)
    worker = models.CharField(max_length=255, blank=True, null=True, default="unknown")
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [Index(fields=["name", "timestamp"])]

    def __str__(self):
        return f"{self.name} ({self.status})"

    @classmethod
    async def arecord(cls, name: str, status: str, runtime: float, result=None, worker=None):
        """Persist a task metric and broadcast it without blocking the event loop."""
        if status not in dict(cls.STATUS_CHOICES):
            raise ValidationError(f"Invalid Celery task status: {status}")

        create_metric = sync_to_async(cls.objects.create, thread_sensitive=True)
        metric = await create_metric(
            name=name,
            status=status,
            runtime=runtime,
            result={} if result is None else result,
            worker=worker or "unknown",
        )

        layer = get_channel_layer()
        if layer:
            payload = {
                "type": "metrics.update",
                "data": {
                    "task": metric.name,
                    "status": metric.status,
                    "runtime": metric.runtime,
                    "timestamp": metric.timestamp.isoformat(),
                    "worker": metric.worker,
                },
            }
            try:
                await asyncio.wait_for(layer.group_send("celery_metrics", payload), timeout=3.0)
            except asyncio.TimeoutError:
                logger.warning("Celery metric broadcast timed out for %s.", metric.name)
            except Exception:
                logger.exception("Celery metric broadcast failed for %s.", metric.name)

        return metric

    @classmethod
    async def record_async(cls, name: str, status: str, runtime: float, result=None, worker=None):
        """Compatibility name used by WSP callers."""
        return await cls.arecord(name, status, runtime, result=result, worker=worker)

    @classmethod
    def record(cls, name: str, status: str, runtime: float, result=None, worker=None):
        """Record synchronously, or schedule persistence when already in an event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(cls.arecord(name, status, runtime, result, worker))
        return loop.create_task(cls.arecord(name, status, runtime, result, worker))

__all__ = [
    "Category",
    "ThematicArea",
    "ThematicGroup",
    "OperationalUnit",
    "Survey",
    "Question",
    "Option",
    "Response",
    "ResponseHistory",
    "DashboardWidgetLayout",
    "WSPAssessment",
    "WaterSafetyIncident",
    "ChemicalDosageWorkOrder",
    "ChemicalFlowLog",
    "WSPEquipmentStatus",
    "WSPChemicalStock",
    "CatchmentWQI",
    "ChemicalMSDS",
    "OSHIncident",
    "OSHBriefing",
    "DisinfectionCTRecord",
    "CCPTelemetryReading",
    "SanitarySurveyRecord",
    "ComplianceMonitoringRecord",
    "CustomerSurveyResponse",
    "WSPComplaint",
    "CeleryTaskMetric",
]
