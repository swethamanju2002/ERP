"""Daily work reports (reporting person approves), weekly/monthly team reports for review meetings, and internal messaging."""
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.utils import today

USER = settings.AUTH_USER_MODEL


class DailyWorkReport(models.Model):
    SUBMITTED, APPROVED, RETURNED = "SUBMITTED", "APPROVED", "RETURNED"
    STATUSES = [(SUBMITTED, "Waiting for approval"), (APPROVED, "Approved"), (RETURNED, "Returned for changes")]

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="work_reports")
    date = models.DateField(default=today, db_index=True)
    summary = models.TextField("What did you work on today?")
    issues = models.TextField("Issues / blockers", blank=True)
    tomorrow_plan = models.TextField("Plan for tomorrow", blank=True)
    tasks_completed = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUSES, default=SUBMITTED, db_index=True)
    reviewer = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # the reporting person at submission time (null = management reviews)
    reviewed_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)
    submitted_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "user"]
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="uniq_work_report_user_date")]

    def __str__(self):
        return f"{self.user} {self.date}"


class TeamReport(models.Model):
    """What a team lead takes into the review meeting: the team's daily records for the period + issues + the next plan."""

    WEEK, MONTH = "WEEK", "MONTH"
    PERIODS = [(WEEK, "Weekly"), (MONTH, "Monthly")]
    DRAFT, SUBMITTED = "DRAFT", "SUBMITTED"
    STATUSES = [(DRAFT, "Draft"), (SUBMITTED, "Submitted")]

    lead = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="team_reports")
    period = models.CharField(max_length=5, choices=PERIODS)
    start = models.DateField(db_index=True)
    end = models.DateField()
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT, db_index=True)
    issues = models.TextField("Issues for the review meeting", blank=True)
    next_plan = models.TextField("Plan for next week / month", blank=True)
    notes = models.TextField("Other notes", blank=True)
    snapshot = models.JSONField(default=dict, blank=True)  # frozen copy of the team's records at submission
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-start", "lead"]
        constraints = [models.UniqueConstraint(fields=["lead", "period", "start"], name="uniq_team_report_period")]

    def __str__(self):
        return f"{self.get_period_display()} report {self.start} - {self.lead}"


class Message(models.Model):
    """Direct message between two staff members. Messages are never deleted and the Manager and Founder can read all of them (security / professionalism)."""

    sender = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="messages_sent")
    recipient = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="messages_received")
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["recipient", "read_at"])]
        constraints = [models.CheckConstraint(condition=~Q(sender=models.F("recipient")), name="message_not_to_self")]
