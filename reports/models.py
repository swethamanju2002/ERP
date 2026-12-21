from django.conf import settings
from django.db import models

from core.models import private_storage


def archive_upload_to(instance, filename):
    return f"archives/{instance.year}/{instance.month:02d}/{filename}"


class MonthlyArchive(models.Model):
    """Every month's books are generated, stored here and emailed to the organisation admin email."""

    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    version = models.PositiveSmallIntegerField(default=1)
    xlsx_file = models.FileField(storage=private_storage, upload_to=archive_upload_to, max_length=255)
    pdf_file = models.FileField(storage=private_storage, upload_to=archive_upload_to, max_length=255)
    summary = models.JSONField(default=dict, blank=True)
    generated_at = models.DateTimeField(auto_now_add=True)
    generated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    emailed_to = models.CharField(max_length=254, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-year", "-month", "-version"]
        constraints = [models.UniqueConstraint(fields=["year", "month", "version"], name="uniq_archive_month_version")]

    def __str__(self):
        return f"{self.year}-{self.month:02d} v{self.version}"
