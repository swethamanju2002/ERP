"""One shared meeting calendar for the whole organisation (every team uses it; visibility is role based)."""
from datetime import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

USER = settings.AUTH_USER_MODEL


class Meeting(models.Model):
    MANAGEMENT, TRAINER, MARKETING, TECHNICAL, HR, STANDUP, WEEKLY, GENERAL = "MANAGEMENT", "TRAINER", "MARKETING", "TECHNICAL", "HR", "STANDUP", "WEEKLY", "GENERAL"
    TYPES = [(MANAGEMENT, "Management meeting"), (TRAINER, "Trainer meeting"), (MARKETING, "Marketing meeting"), (TECHNICAL, "Technical team meeting"), (HR, "HR meeting"),
             (STANDUP, "Daily stand-up"), (WEEKLY, "Weekly performance meeting"), (GENERAL, "General company meeting")]
    SCHEDULED, COMPLETED, CANCELLED = "SCHEDULED", "COMPLETED", "CANCELLED"
    STATUSES = [(SCHEDULED, "Scheduled"), (COMPLETED, "Completed"), (CANCELLED, "Cancelled")]

    title = models.CharField(max_length=160)
    description = models.TextField("Description / agenda", blank=True)
    meeting_type = models.CharField(max_length=12, choices=TYPES, default=GENERAL, db_index=True)
    team = models.ForeignKey("accounts.Team", null=True, blank=True, on_delete=models.SET_NULL, related_name="meetings", verbose_name="Team / department",
                             help_text="Leave empty for a cross-team meeting.")
    date = models.DateField(db_index=True)
    start_time = models.TimeField()
    end_time = models.TimeField()
    organizer = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="organized_meetings")
    participants = models.ManyToManyField(USER, through="MeetingParticipant", through_fields=("meeting", "user"), related_name="meetings")
    company_wide = models.BooleanField(default=False, help_text="Invite every employee (all staff see it on the calendar).")
    link = models.URLField("Meeting link (Google Meet / Zoom / other)", blank=True, max_length=300)
    status = models.CharField(max_length=10, choices=STATUSES, default=SCHEDULED, db_index=True)
    cancel_reason = models.CharField(max_length=250, blank=True)
    reminder_minutes = models.PositiveSmallIntegerField(default=15, help_text="Participants get a reminder this many minutes before the start.")
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    series = models.CharField(max_length=36, blank=True, db_index=True, help_text="Shared id of a repeating series (e.g. daily stand-up).")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date", "start_time", "id"]
        indexes = [models.Index(fields=["date", "status"]), models.Index(fields=["organizer", "date"])]

    def __str__(self):
        return f"{self.title} ({self.date})"

    def clean(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError({"end_time": "End time must be after the start time."})
        if self.link and not self.link.lower().startswith(("https://", "http://")):
            raise ValidationError({"link": "Enter a full http(s) link."})

    @property
    def starts_at(self):
        return timezone.make_aware(datetime.combine(self.date, self.start_time))

    @property
    def ends_at(self):
        return timezone.make_aware(datetime.combine(self.date, self.end_time))

    @property
    def display_status(self):
        """SCHEDULED meetings read as ONGOING / COMPLETED from the clock, so nothing needs a job to flip them."""
        if self.status != self.SCHEDULED:
            return self.status
        now = timezone.now()
        return "ONGOING" if self.starts_at <= now <= self.ends_at else "COMPLETED" if now > self.ends_at else self.SCHEDULED


class MeetingParticipant(models.Model):
    INVITED, ACCEPTED, DECLINED = "INVITED", "ACCEPTED", "DECLINED"
    RESPONSES = [(INVITED, "Invited"), (ACCEPTED, "Accepted"), (DECLINED, "Declined")]
    PRESENT, ABSENT, UNMARKED = "PRESENT", "ABSENT", ""
    ATTENDANCE = [(UNMARKED, "Not marked"), (PRESENT, "Present"), (ABSENT, "Absent")]

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="invites")
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="meeting_invites")
    response = models.CharField(max_length=10, choices=RESPONSES, default=INVITED)
    attendance = models.CharField(max_length=8, choices=ATTENDANCE, default=UNMARKED, blank=True)
    marked_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    marked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["meeting", "user"], name="uniq_meeting_participant")]
        indexes = [models.Index(fields=["user", "meeting"])]
