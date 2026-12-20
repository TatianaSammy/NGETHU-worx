#CompanyInfo/models.py
from django.db import models, transaction
from django.core.cache import cache
from django.utils.text import slugify
from django.core.validators import EmailValidator
class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class CompanyInfo(TimestampedModel):
    singleton_key = models.PositiveSmallIntegerField(default=1, unique=True, editable=False)
    name = models.CharField(max_length=255, default="Nairobi City Water & Sewerage Company")
    slug = models.SlugField(unique=True, blank=True)
    address = models.CharField(max_length=255)
    location = models.CharField(max_length=255)
    phone_number = models.CharField(max_length=50)
    email = models.EmailField(unique=True,db_index=True,validators=[EmailValidator()],)
    telephone = models.CharField(max_length=50, blank=True)
    motto = models.CharField(max_length=255, blank=True)
    logo = models.ImageField(upload_to='company/logo/', null=True, blank=True)
    favicon = models.ImageField(upload_to='favicons/', blank=True)
    coordinates = models.JSONField(null=True, blank=True)

    def save(self, *args, **kwargs):
        # The project has one owning company. A constant unique key enforces
        # that rule in the database as well as through the application UI.
        self.singleton_key = 1
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)
        transaction.on_commit(lambda: cache.delete("global_company_info_context"))

    @classmethod
    def get_solo(cls):
        """Return this project's company profile, if one has been configured."""
        return cls.objects.order_by("pk").first()

    def to_geojson(self):
        return self.coordinates if self.coordinates else None

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['name']
        verbose_name = "Company information"
        verbose_name_plural = "Company information"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(singleton_key=1),
                name="companyinfo_singleton_key_one",
            ),
        ]


class RegionalInfo(TimestampedModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True, blank=True)
    address = models.CharField(max_length=255)
    office_location = models.CharField(max_length=255)
    telephone_number = models.CharField(max_length=50)
    company = models.ForeignKey(CompanyInfo, on_delete=models.CASCADE, related_name="regions")
    coordinates = models.JSONField(null=True, blank=True)
    boundary = models.JSONField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(f"{self.company.name}-{self.name}")
        super().save(*args, **kwargs)

    def to_geojson(self):
        return self.boundary if self.boundary else None

    def __str__(self):
        return f"{self.company.name} > {self.name}" if self.company else self.name

    class Meta:
        ordering = ['name']
        verbose_name = "Region"
        verbose_name_plural = "Regions"


class ZonalInfo(TimestampedModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True, blank=True)
    address = models.CharField(max_length=255)
    region = models.ForeignKey(RegionalInfo, on_delete=models.CASCADE, related_name="zones")
    coordinates = models.JSONField(null=True, blank=True)
    boundary = models.JSONField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(f"{self.region.name}-{self.name}")
        super().save(*args, **kwargs)

    def to_geojson(self):
        return self.boundary if self.boundary else None

    def __str__(self):
        return f"{self.region.name} > {self.name}" if self.region else self.name

    class Meta:
        ordering = ['name']
        verbose_name = "Zone"
        verbose_name_plural = "Zones"


class SubZonalInfo(TimestampedModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True, blank=True)
    address = models.CharField(max_length=255)
    zone = models.ForeignKey(ZonalInfo, on_delete=models.CASCADE, related_name="sub_zones")
    coordinates = models.JSONField(null=True, blank=True)
    boundary = models.JSONField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(f"{self.zone.name}-{self.name}")
        super().save(*args, **kwargs)

    def to_geojson(self):
        return self.boundary if self.boundary else None

    def __str__(self):
        try:
            return f"{self.zone.region.name} > {self.zone.name} > {self.name}"
        except AttributeError:
            return self.name

    class Meta:
        ordering = ['name']
        verbose_name = "Sub-Zone"
        verbose_name_plural = "Sub-Zones"
