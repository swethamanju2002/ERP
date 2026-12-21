"""Student side: batches, syllabus tracking and student attendance (the student portal reads these, scoped to the logged-in student)."""
from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import private_storage
from core.utils import today

USER = settings.AUTH_USER_MODEL


class SyllabusTopic(models.Model):
    course = models.ForeignKey("admissions.Course", on_delete=models.CASCADE, related_name="syllabus")
    order = models.PositiveSmallIntegerField(default=1)
    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    planned_hours = models.DecimalField(max_digits=4, decimal_places=1, default=2)

    class Meta:
        ordering = ["course", "order", "id"]

    def __str__(self):
        return f"{self.course.name}: {self.title}"


class Batch(models.Model):
    name = models.CharField(max_length=100)
    course = models.ForeignKey("admissions.Course", on_delete=models.PROTECT, related_name="batches")
    trainer = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="batches")
    start_date = models.DateField(default=today)
    end_date = models.DateField(null=True, blank=True)
    timing = models.CharField(max_length=80, blank=True, help_text="e.g. Mon-Fri 6:00-8:00 PM")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_active", "-start_date"]
        verbose_name_plural = "batches"

    def __str__(self):
        return f"{self.name} ({self.course.name})"


class BatchStudent(models.Model):
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="members")
    student = models.ForeignKey("admissions.Student", on_delete=models.CASCADE, related_name="batch_memberships")
    joined_on = models.DateField(default=today)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "student"], name="uniq_student_per_batch")]
        ordering = ["student__full_name"]


class TopicProgress(models.Model):
    NOT_STARTED, IN_PROGRESS, COMPLETED = "NOT_STARTED", "IN_PROGRESS", "COMPLETED"
    STATUSES = [(NOT_STARTED, "Not started"), (IN_PROGRESS, "In progress"), (COMPLETED, "Completed")]

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="progress")
    topic = models.ForeignKey(SyllabusTopic, on_delete=models.CASCADE, related_name="progress")
    status = models.CharField(max_length=12, choices=STATUSES, default=NOT_STARTED)
    covered_on = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    updated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "topic"], name="uniq_progress_batch_topic")]


class StudentAttendance(models.Model):
    PRESENT, ABSENT, LATE, EXCUSED = "PRESENT", "ABSENT", "LATE", "EXCUSED"
    STATUSES = [(PRESENT, "Present"), (ABSENT, "Absent"), (LATE, "Late"), (EXCUSED, "Excused")]

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="attendance")
    student = models.ForeignKey("admissions.Student", on_delete=models.CASCADE, related_name="attendance")
    date = models.DateField(db_index=True)
    status = models.CharField(max_length=8, choices=STATUSES, default=PRESENT)
    marked_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "student", "date"], name="uniq_student_attendance_day")]
        ordering = ["-date"]


class ClassLog(models.Model):
    """What was taught in a class and the homework given. Students see it in their portal."""

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="class_logs")
    date = models.DateField(default=today, db_index=True)
    title = models.CharField(max_length=160)
    summary = models.TextField(blank=True)
    homework = models.TextField(blank=True)
    created_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]



# =====================================================================================================  Round 5: validation tests
class ValidationTest(models.Model):
    """A weekly validation test a trainer conducts. Assigned to a whole batch (one score row per active member) and/or chosen individual students."""

    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    instructions = models.TextField(blank=True)
    test_date = models.DateField(default=today, db_index=True)
    total_marks = models.DecimalField(max_digits=6, decimal_places=2)
    trainer = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="validation_tests")
    batch = models.ForeignKey(Batch, null=True, blank=True, on_delete=models.SET_NULL, related_name="validation_tests")
    results_published = models.BooleanField(default=False, db_index=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-test_date", "-id"]
        indexes = [models.Index(fields=["trainer", "test_date"])]

    def __str__(self):
        return f"{self.title} ({self.test_date})"


class ValidationScore(models.Model):
    ASSIGNED, GRADED, ABSENT = "ASSIGNED", "GRADED", "ABSENT"
    STATUSES = [(ASSIGNED, "Awaiting marks"), (GRADED, "Marked"), (ABSENT, "Absent")]

    test = models.ForeignKey(ValidationTest, on_delete=models.CASCADE, related_name="scores")
    student = models.ForeignKey("admissions.Student", on_delete=models.CASCADE, related_name="validation_scores")
    status = models.CharField(max_length=10, choices=STATUSES, default=ASSIGNED)
    marks = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    feedback = models.TextField(blank=True)
    updated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["test", "student"], name="uniq_validation_score_student")]
        indexes = [models.Index(fields=["student", "test"])]
        ordering = ["student__full_name"]

    @property
    def percent(self):
        if self.marks is None or not self.test.total_marks:
            return None
        return round(float(self.marks) * 100 / float(self.test.total_marks), 1)


class ScoreRevision(models.Model):
    """Append-only trail of every mark / feedback change (complete validation history)."""

    score = models.ForeignKey(ValidationScore, on_delete=models.CASCADE, related_name="revisions")
    old_marks = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    new_marks = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    old_status = models.CharField(max_length=10, blank=True)
    new_status = models.CharField(max_length=10, blank=True)
    feedback = models.TextField(blank=True)
    changed_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    changed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["changed_at", "id"]


# =====================================================================================================  Round 5: student projects
def project_upload_to(instance, filename):
    return f"student_projects/{timezone.now():%Y/%m}/{filename}"


class StudentProject(models.Model):
    """One project per row; every (re)submission is a ProjectSubmission, every trainer decision a ProjectReview. ONLY a trainer can move it to COMPLETED."""

    SUBMITTED, CHANGES, REJECTED, APPROVED, COMPLETED = "SUBMITTED", "CHANGES_REQUESTED", "REJECTED", "APPROVED", "COMPLETED"
    STATUSES = [(SUBMITTED, "Awaiting review"), (CHANGES, "Changes requested"), (REJECTED, "Rejected"), (APPROVED, "Approved"), (COMPLETED, "Completed")]

    student = models.ForeignKey("admissions.Student", on_delete=models.CASCADE, related_name="projects")
    batch = models.ForeignKey(Batch, null=True, blank=True, on_delete=models.SET_NULL, related_name="projects")
    trainer = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="projects_to_review")
    title = models.CharField(max_length=160)
    status = models.CharField(max_length=20, choices=STATUSES, default=SUBMITTED, db_index=True)
    version = models.PositiveSmallIntegerField(default=1)
    submitted_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        indexes = [models.Index(fields=["student", "status"]), models.Index(fields=["trainer", "status"])]

    def __str__(self):
        return f"{self.title} ({self.student.full_name})"

    @property
    def latest(self):
        return self.submissions.order_by("-version").first()


class ProjectSubmission(models.Model):
    project = models.ForeignKey(StudentProject, on_delete=models.CASCADE, related_name="submissions")
    version = models.PositiveSmallIntegerField(default=1)
    description = models.TextField()
    notes = models.TextField(blank=True)
    file = models.FileField(storage=private_storage, upload_to=project_upload_to, max_length=255, blank=True)
    original_name = models.CharField(max_length=200, blank=True)
    content_type = models.CharField(max_length=80, blank=True)
    size = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["version"]
        constraints = [models.UniqueConstraint(fields=["project", "version"], name="uniq_project_version")]


class ProjectReview(models.Model):
    COMMENT, CHANGES, REJECT, APPROVE, COMPLETE = "COMMENT", "CHANGES", "REJECT", "APPROVE", "COMPLETE"
    ACTIONS = [(COMMENT, "Comment"), (CHANGES, "Changes requested"), (REJECT, "Rejected"), (APPROVE, "Approved"), (COMPLETE, "Marked completed")]
    project = models.ForeignKey(StudentProject, on_delete=models.CASCADE, related_name="reviews")
    submission_version = models.PositiveSmallIntegerField(default=1)
    reviewer = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=10, choices=ACTIONS)
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]


# =====================================================================================================  Round 5: student leave / permission
def leave_upload_to(instance, filename):
    return f"student_leave/{timezone.now():%Y/%m}/{filename}"


class StudentLeave(models.Model):
    """Student -> assigned trainer -> approve / reject. HR is notified and can monitor; HR approval is never required."""

    LEAVE, PERMISSION = "LEAVE", "PERMISSION"
    KINDS = [(LEAVE, "Leave"), (PERMISSION, "Permission")]
    PENDING, APPROVED, REJECTED, CANCELLED = "PENDING", "APPROVED", "REJECTED", "CANCELLED"
    STATUSES = [(PENDING, "Pending"), (APPROVED, "Approved"), (REJECTED, "Rejected"), (CANCELLED, "Cancelled")]

    student = models.ForeignKey("admissions.Student", on_delete=models.CASCADE, related_name="leave_requests")
    batch = models.ForeignKey(Batch, null=True, blank=True, on_delete=models.SET_NULL, related_name="leave_requests")
    trainer = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="student_leave_to_decide")
    kind = models.CharField(max_length=10, choices=KINDS, default=LEAVE)
    from_date = models.DateField(db_index=True)
    to_date = models.DateField(db_index=True)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    reason = models.TextField()
    proof = models.FileField(storage=private_storage, upload_to=leave_upload_to, max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING, db_index=True)
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["student", "status", "from_date"]), models.Index(fields=["trainer", "status"])]

    def __str__(self):
        return f"{self.get_kind_display()} {self.from_date} ({self.student.full_name})"

    def summary(self):
        span = f"{self.from_date:%d %b}" if self.from_date == self.to_date else f"{self.from_date:%d %b} - {self.to_date:%d %b %Y}"
        if self.kind == self.PERMISSION and self.start_time and self.end_time:
            return f"{span} · {self.start_time:%I:%M %p}-{self.end_time:%I:%M %p}"
        return span


class AbsenceAlert(models.Model):
    """3 consecutive working days absent. One row per absence run (unique by start date) so nobody is told twice; doubles as the notification history."""

    student = models.ForeignKey("admissions.Student", on_delete=models.CASCADE, related_name="absence_alerts")
    batch = models.ForeignKey(Batch, null=True, on_delete=models.SET_NULL, related_name="absence_alerts")
    trainer = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    start_date = models.DateField()
    end_date = models.DateField()
    working_days = models.PositiveSmallIntegerField(default=3)
    trainer_notified = models.BooleanField(default=False)
    student_notified = models.BooleanField(default=False)
    emails_queued = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["student", "batch", "start_date"], name="uniq_absence_alert_run")]