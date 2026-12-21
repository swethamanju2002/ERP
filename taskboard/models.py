from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import private_storage
from core.utils import today

USER = settings.AUTH_USER_MODEL


class Task(models.Model):
    TODO, IN_PROGRESS, BLOCKED, SUBMITTED, DONE, CANCELLED, REVISION = "TODO", "IN_PROGRESS", "BLOCKED", "SUBMITTED", "DONE", "CANCELLED", "REVISION"
    STATUSES = [(TODO, "To do"), (IN_PROGRESS, "In progress"), (BLOCKED, "Blocked"), (SUBMITTED, "Completed - awaiting review"), (REVISION, "Revision required"), (DONE, "Done"), (CANCELLED, "Cancelled")]
    OPEN = (TODO, IN_PROGRESS, BLOCKED, SUBMITTED, REVISION)
    WORKING = (TODO, IN_PROGRESS, BLOCKED, REVISION)  # states in which the assignee can update progress
    LOW, MEDIUM, HIGH, URGENT = "LOW", "MEDIUM", "HIGH", "URGENT"
    PRIORITIES = [(LOW, "Low"), (MEDIUM, "Medium"), (HIGH, "High"), (URGENT, "Urgent")]

    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    assigned_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="tasks_given")
    assigned_to = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="tasks_received")
    priority = models.CharField(max_length=8, choices=PRIORITIES, default=MEDIUM)
    due_date = models.DateField(null=True, blank=True, db_index=True)
    due_time = models.TimeField(null=True, blank=True, help_text="Optional - the time of day the task is due")
    status = models.CharField(max_length=12, choices=STATUSES, default=TODO, db_index=True)
    progress = models.PositiveSmallIntegerField(default=0)  # 0..100, updated by the assignee
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    # Marketing module: the same task engine, with a few extra fields
    is_marketing = models.BooleanField(default=False, db_index=True)
    start_date = models.DateField(null=True, blank=True)
    reference_links = models.TextField(blank=True, help_text="One link per line")
    campaign = models.ForeignKey("marketing.Campaign", null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks")
    overdue_level = models.PositiveSmallIntegerField(default=0)  # 0 none, 1 employee + reporting person told, 2 escalated to HR/Manager/Founder
    last_overdue_notice = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def is_open(self):
        return self.status in self.OPEN

    @property
    def is_overdue(self):
        if not (self.due_date and self.is_open):
            return False
        if self.due_date != today():
            return self.due_date < today()
        return bool(self.due_time and self.due_time < timezone.localtime().time())  # due today: late only once the due time has passed

    @classmethod
    def overdue_q(cls):
        """Open tasks past their deadline: an earlier date, or today with a due time that has already passed."""
        from django.db.models import Q

        return Q(status__in=cls.OPEN) & (Q(due_date__lt=today()) | Q(due_date=today(), due_time__lt=timezone.localtime().time()))


class TaskUpdate(models.Model):
    """Timeline entry: progress updates by the assignee, decisions by the assigner, and system events."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="updates")
    user = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=12, default="UPDATE")  # CREATED | UPDATE | ACCEPTED | REOPENED | CANCELLED | EDITED
    status = models.CharField(max_length=12, blank=True)
    progress = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]


def attachment_upload_to(instance, filename):
    return f"task_files/{timezone.now():%Y/%m}/{filename}"


class TaskAttachment(models.Model):
    """Voice notes, images and documents on a task. Stored privately; served only through a permission-checked view."""

    VOICE, IMAGE, DOCUMENT = "VOICE", "IMAGE", "DOCUMENT"
    KINDS = [(VOICE, "Voice note"), (IMAGE, "Image"), (DOCUMENT, "Document")]

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments")
    update = models.ForeignKey(TaskUpdate, null=True, blank=True, on_delete=models.SET_NULL, related_name="attachments")
    kind = models.CharField(max_length=8, choices=KINDS)
    file = models.FileField(storage=private_storage, upload_to=attachment_upload_to, max_length=255)
    original_name = models.CharField(max_length=200)
    content_type = models.CharField(max_length=80)
    size = models.PositiveIntegerField()
    uploaded_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]