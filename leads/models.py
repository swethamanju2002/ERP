"""Lead management for the two business lines: IT Training (students) and IT Services (companies).

Pipeline (same stages, line-specific wording):  New -> Contacted -> Qualified -> Demo/Meeting -> Proposal/Fee -> Negotiation -> Won / Lost.
Every conversation, status change and assignment is written to LeadActivity, which renders as the lead's timeline.
"""
import re

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.utils import today

USER = settings.AUTH_USER_MODEL


def phone_key(value):
    """Last 10 digits - used to detect duplicates ('+91 98765-43210' == '9876543210')."""
    digits = re.sub(r"\D", "", value or "")
    return digits[-10:] if len(digits) >= 10 else digits


class LeadBatch(models.Model):
    """One uploaded sheet."""

    name = models.CharField(max_length=120)
    line = models.CharField(max_length=8)
    source = models.CharField(max_length=60, blank=True)
    file_name = models.CharField(max_length=200, blank=True)
    uploaded_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    uploaded_at = models.DateTimeField(default=timezone.now)
    total_rows = models.PositiveIntegerField(default=0)
    imported = models.PositiveIntegerField(default=0)
    duplicates = models.PositiveIntegerField(default=0)
    invalid = models.PositiveIntegerField(default=0)
    team_lead = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return self.name


class Lead(models.Model):
    TRAINING, SERVICES = "TRAINING", "SERVICES"
    LINES = [(TRAINING, "IT Training"), (SERVICES, "IT Services")]

    NEW, CONTACTED, QUALIFIED, DEMO, PROPOSAL, NEGOTIATION, WON, LOST = "NEW", "CONTACTED", "QUALIFIED", "DEMO", "PROPOSAL", "NEGOTIATION", "WON", "LOST"
    STATUSES = [(NEW, "New"), (CONTACTED, "Contacted"), (QUALIFIED, "Qualified"), (DEMO, "Demo / Meeting"), (PROPOSAL, "Proposal / Fee quoted"),
                (NEGOTIATION, "Negotiation"), (WON, "Won"), (LOST, "Lost")]
    OPEN = (NEW, CONTACTED, QUALIFIED, DEMO, PROPOSAL, NEGOTIATION)
    # Wording differs per business line, the pipeline logic does not.
    STAGE_LABELS = {
        TRAINING: {NEW: "New enquiry", CONTACTED: "Contacted", QUALIFIED: "Interested", DEMO: "Demo class", PROPOSAL: "Fee discussed", NEGOTIATION: "Ready to join", WON: "Admitted", LOST: "Lost"},
        SERVICES: {NEW: "New enquiry", CONTACTED: "Contacted", QUALIFIED: "Requirement understood", DEMO: "Meeting / demo", PROPOSAL: "Quotation sent", NEGOTIATION: "Negotiation", WON: "Project won", LOST: "Lost"},
    }
    HOT, WARM, COLD = "HOT", "WARM", "COLD"
    PRIORITIES = [(HOT, "Hot"), (WARM, "Warm"), (COLD, "Cold")]
    SOURCES = [("EXCEL", "Uploaded sheet"), ("WEBSITE", "Website"), ("WALKIN", "Walk-in"), ("REFERRAL", "Referral"), ("SOCIAL", "Social media"), ("CAMPAIGN", "Campaign / ad"), ("COLD_CALL", "Cold call"),
               ("INSTAGRAM", "Instagram"), ("FACEBOOK_ADS", "Facebook Ads"), ("GOOGLE_ADS", "Google Ads"), ("WHATSAPP", "WhatsApp"), ("ORGANIC", "Organic search"), ("OTHER", "Other")]
    MARKETING_SOURCES = ("WEBSITE", "REFERRAL", "SOCIAL", "CAMPAIGN", "INSTAGRAM", "FACEBOOK_ADS", "GOOGLE_ADS", "WHATSAPP", "ORGANIC")
    MODES = [("", "-"), ("ONLINE", "Online"), ("OFFLINE", "Classroom"), ("HYBRID", "Hybrid")]
    SERVICE_TYPES = [("WEB", "Website / web app"), ("MOBILE", "Mobile app"), ("SOFTWARE", "Custom software / ERP"), ("TESTING", "Software testing / QA"), ("CLOUD", "Cloud / DevOps"),
                     ("DIGITAL", "Digital marketing"), ("SUPPORT", "IT support / AMC"), ("CORPORATE_TRAINING", "Corporate training"), ("OTHER", "Other")]

    line = models.CharField(max_length=8, choices=LINES, db_index=True)
    # -- common
    name = models.CharField("Contact name", max_length=120)
    phone = models.CharField(max_length=20)
    phone_key = models.CharField(max_length=12, db_index=True, editable=False)
    email = models.EmailField(blank=True)
    city = models.CharField(max_length=80, blank=True)
    source = models.CharField(max_length=12, choices=SOURCES, default="EXCEL")
    campaign = models.ForeignKey("marketing.Campaign", null=True, blank=True, on_delete=models.SET_NULL, related_name="leads", help_text="Marketing campaign that generated this lead.")
    batch = models.ForeignKey(LeadBatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    status = models.CharField(max_length=12, choices=STATUSES, default=NEW, db_index=True)
    priority = models.CharField(max_length=5, choices=PRIORITIES, default=WARM)
    notes = models.TextField(blank=True)
    # -- ownership chain: Founder/Manager -> BDE Lead (team_lead) -> executive/intern (owner)
    team_lead = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="pool_leads")
    owner = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="owned_leads")
    assigned_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    assigned_at = models.DateTimeField(null=True, blank=True)
    # -- follow-up discipline
    next_follow_up = models.DateField(null=True, blank=True, db_index=True)
    last_contacted_at = models.DateTimeField(null=True, blank=True)
    # -- IT Training fields
    course = models.ForeignKey("admissions.Course", null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    qualification = models.CharField(max_length=80, blank=True)
    college = models.CharField("College / company", max_length=120, blank=True)
    year_of_study = models.CharField("Year / experience", max_length=40, blank=True)
    preferred_mode = models.CharField(max_length=8, choices=MODES, blank=True)
    preferred_batch = models.CharField("Preferred timing", max_length=60, blank=True)
    # -- IT Services fields
    company = models.CharField(max_length=140, blank=True)
    designation = models.CharField(max_length=80, blank=True)
    service_type = models.CharField(max_length=20, choices=SERVICE_TYPES, blank=True)
    budget = models.DecimalField("Budget (Rs.)", max_digits=12, decimal_places=2, null=True, blank=True)
    expected_timeline = models.CharField(max_length=60, blank=True)
    requirement = models.TextField(blank=True)
    # -- outcome
    deal_value = models.DecimalField("Fee / project value (Rs.)", max_digits=12, decimal_places=2, null=True, blank=True)
    lost_reason = models.CharField(max_length=160, blank=True)
    won_at = models.DateTimeField(null=True, blank=True)
    admission = models.ForeignKey("admissions.Admission", null=True, blank=True, on_delete=models.SET_NULL, related_name="source_leads")
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["line", "phone_key"], condition=~Q(phone_key=""), name="uniq_lead_line_phone")]

    def __str__(self):
        return f"{self.name} ({self.get_line_display()})"

    def save(self, *args, **kwargs):
        self.phone_key = phone_key(self.phone)
        super().save(*args, **kwargs)

    @property
    def status_label(self):
        return self.STAGE_LABELS[self.line].get(self.status, self.status)

    @property
    def is_open(self):
        return self.status in self.OPEN

    @property
    def follow_up_overdue(self):
        return bool(self.is_open and self.next_follow_up and self.next_follow_up < today())

    @property
    def title_line(self):
        if self.line == self.SERVICES:
            return " · ".join(x for x in (self.company, self.get_service_type_display() if self.service_type else "") if x)
        return " · ".join(x for x in (self.course.name if self.course else "", self.college) if x)

    @classmethod
    def stage_choices(cls, line):
        return [(code, cls.STAGE_LABELS[line][code]) for code, _ in cls.STATUSES]


class LeadActivity(models.Model):
    """The timeline: every conversation, status change, follow-up and assignment."""

    CALL, WHATSAPP, EMAIL, MEETING, DEMO, VISIT, NOTE, STATUS, ASSIGN, SYSTEM = "CALL", "WHATSAPP", "EMAIL", "MEETING", "DEMO", "VISIT", "NOTE", "STATUS", "ASSIGN", "SYSTEM"
    KINDS = [(CALL, "Phone call"), (WHATSAPP, "WhatsApp"), (EMAIL, "Email"), (MEETING, "Meeting"), (DEMO, "Demo / class visit"), (VISIT, "Walk-in visit"), (NOTE, "Note"),
             (STATUS, "Status change"), (ASSIGN, "Assignment"), (SYSTEM, "System")]
    CONVERSATIONS = (CALL, WHATSAPP, EMAIL, MEETING, DEMO, VISIT)
    OUTCOMES = [("", "-"), ("CONNECTED", "Spoke to them"), ("NO_ANSWER", "No answer"), ("BUSY", "Busy / call later"), ("WRONG", "Wrong number"), ("INTERESTED", "Interested"),
                ("NOT_INTERESTED", "Not interested"), ("INFO_SENT", "Details sent"), ("DECISION_PENDING", "Decision pending")]

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="activities")
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=10, choices=KINDS)
    direction = models.CharField(max_length=3, blank=True)  # OUT (we contacted) / IN (they contacted us)
    outcome = models.CharField(max_length=20, choices=OUTCOMES, blank=True)
    summary = models.TextField(blank=True)
    duration_min = models.PositiveSmallIntegerField(null=True, blank=True)
    status_after = models.CharField(max_length=12, blank=True)
    next_follow_up = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @property
    def is_conversation(self):
        return self.kind in self.CONVERSATIONS


class SalesDailyReport(models.Model):
    """The BDE team's end-of-day report (the marketing team has its own in the marketing app)."""

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="sales_reports")
    date = models.DateField(default=today, db_index=True)
    summary = models.TextField("What did you do today?")
    calls_made = models.PositiveSmallIntegerField("Calls made", default=0)
    conversations = models.PositiveSmallIntegerField("Conversations (call / WhatsApp / email / meeting)", default=0)
    meetings_demos = models.PositiveSmallIntegerField("Meetings / demos / visits", default=0)
    leads_won = models.PositiveSmallIntegerField("Leads won", default=0)
    admissions_submitted = models.PositiveSmallIntegerField("Admissions submitted", default=0)
    blockers = models.TextField("Issues / blockers", blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "user"]
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="uniq_sales_daily_report")]

    def __str__(self):
        return f"{self.user} {self.date}"