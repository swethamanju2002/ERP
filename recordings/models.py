"""BDE call recordings: secure private storage, consent, role-based access, verified monthly archives and a deletion log."""
from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import private_storage

USER = settings.AUTH_USER_MODEL


class RecordingSettings(models.Model):
    """Single row. Deleting originals is OFF until the Founder / Manager switches it on."""

    retention_days = models.PositiveSmallIntegerField("Keep originals for (days)", default=90, help_text="Originals older than this - and already in a VERIFIED archive - may be deleted.")
    auto_delete_enabled = models.BooleanField("Delete originals automatically after verified archive", default=False,
                                              help_text="Off by default. Originals are never deleted unless their monthly archive was created and verified (size + checksum).")
    max_upload_mb = models.PositiveSmallIntegerField("Max upload size (MB)", default=50)
    consent_notice = models.CharField(max_length=300, default="I confirm the customer was told that this call is recorded for quality and training and agreed to it.")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Recording settings"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


def recording_upload_to(instance, filename):
    return f"call_recordings/{timezone.now():%Y/%m}/{filename}"


def archive_upload_to(instance, filename):
    return f"recording_archives/{filename}"


class RecordingArchive(models.Model):
    BUILDING, VERIFIED, FAILED = "BUILDING", "VERIFIED", "FAILED"
    STATUSES = [(BUILDING, "Building"), (VERIFIED, "Verified"), (FAILED, "Failed")]

    month = models.DateField(db_index=True, help_text="First day of the month the recordings were uploaded in.")
    part = models.PositiveSmallIntegerField(default=1, help_text="2, 3... when late uploads of an already archived month are archived separately.")
    file = models.FileField(storage=private_storage, upload_to=archive_upload_to, max_length=255, blank=True)
    size = models.BigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    file_count = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUSES, default=BUILDING, db_index=True)
    error = models.TextField(blank=True)
    verification_note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-month", "-part"]
        constraints = [models.UniqueConstraint(fields=["month", "part"], name="uniq_recording_archive_month_part")]

    def __str__(self):
        return f"{self.month:%Y-%m} part {self.part}"


class CallRecording(models.Model):
    ACTIVE, ARCHIVED, DELETED = "ACTIVE", "ARCHIVED", "DELETED"
    STATUSES = [(ACTIVE, "Stored"), (ARCHIVED, "Archived"), (DELETED, "Original deleted (archived)")]

    lead = models.ForeignKey("leads.Lead", on_delete=models.PROTECT, related_name="recordings")
    uploaded_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="call_recordings")
    call_date = models.DateField(db_index=True)
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    notes = models.CharField(max_length=300, blank=True)
    file = models.FileField(storage=private_storage, upload_to=recording_upload_to, max_length=255, blank=True)
    original_name = models.CharField(max_length=200, blank=True)
    content_type = models.CharField(max_length=60, blank=True)
    size = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    consent_confirmed = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=STATUSES, default=ACTIVE, db_index=True)
    archive = models.ForeignKey(RecordingArchive, null=True, blank=True, on_delete=models.SET_NULL, related_name="recordings")
    uploaded_at = models.DateTimeField(default=timezone.now, db_index=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-uploaded_at", "-id"]
        indexes = [models.Index(fields=["uploaded_by", "uploaded_at"]), models.Index(fields=["lead", "uploaded_at"]), models.Index(fields=["status", "uploaded_at"])]

    def __str__(self):
        return f"Recording #{self.pk} ({self.lead})"


class RecordingDeletionLog(models.Model):
    """Written for every original that is removed after its archive was verified. Never edited."""

    recording_id = models.PositiveIntegerField(db_index=True)
    original_name = models.CharField(max_length=200)
    lead_label = models.CharField(max_length=200, blank=True)
    uploaded_by_label = models.CharField(max_length=150, blank=True)
    uploaded_at = models.DateTimeField(null=True)
    size = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    archive = models.ForeignKey(RecordingArchive, null=True, on_delete=models.SET_NULL, related_name="deletions")
    reason = models.CharField(max_length=200, default="Retention policy")
    deleted_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    deleted_at = models.DateTimeField(default=timezone.now, db_index=True)
    file_removed = models.BooleanField(default=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-deleted_at", "-id"]
