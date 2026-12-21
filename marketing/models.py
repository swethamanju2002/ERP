"""Marketing Management: social content, campaigns, the mandatory multi-level approval chain, publishing records, analytics.

SECURITY MODEL (enforced here, in the model layer, not only in views):
  * ContentItem / Campaign cannot be saved in a "go-live" status (SCHEDULED/PUBLISHED, ACTIVE/COMPLETED) unless is_fully_approved() is true.
  * A PublishingRecord cannot be SCHEDULED or PUBLISHED unless its content is fully approved; a PUBLISHED record needs a URL or proof (DB check constraint too).
  * Editing frozen content (in review / approved / scheduled) invalidates every earlier approval and sends it back to DRAFT.
  * Approved content and approval steps cannot be deleted through the model API.
Bulk queryset.update()/raw SQL bypass model code, so no view uses them for status changes of approved items.
"""
import hashlib
import json
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.models import private_storage
from core.utils import today

USER = settings.AUTH_USER_MODEL
ZERO = Decimal("0.00")


class ApprovalRequired(PermissionDenied):
    """Raised when something tries to go live without every required approval."""


class MarketingSettings(models.Model):
    """Single-row configuration. Manager and Founder approvals are ALWAYS required; the intermediate stages can be switched."""

    require_team_lead = models.BooleanField("Team Lead review stage", default=True)
    require_marketing_lead = models.BooleanField("Marketing Team Lead review stage", default=True)
    approval_reminder_hours = models.PositiveSmallIntegerField("Flag an approval as delayed after (hours)", default=48)

    class Meta:
        verbose_name_plural = "marketing settings"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


PLATFORMS = [("INSTAGRAM", "Instagram"), ("FACEBOOK", "Facebook"), ("LINKEDIN", "LinkedIn"), ("YOUTUBE", "YouTube")]
CONTENT_TYPES = [("IMAGE", "Image Post"), ("CAROUSEL", "Carousel Post"), ("REEL", "Reel"), ("SHORT_VIDEO", "Short Video"), ("STORY", "Story"), ("PROMOTIONAL", "Promotional Post"),
                 ("EDUCATIONAL", "Educational Content"), ("FESTIVAL", "Festival Post"), ("WORKSHOP", "Workshop Promotion"), ("ANNOUNCEMENT", "Company Announcement")]
VIDEO_TYPES = ("REEL", "SHORT_VIDEO")
STAGES = [("TEAM_LEAD", "Team Lead"), ("MARKETING_LEAD", "Marketing Team Lead"), ("MANAGER", "Manager"), ("FOUNDER", "Founder")]
STAGE_ORDER = {code: i for i, (code, _) in enumerate(STAGES)}
REQUIRED_STAGES = ("MANAGER", "FOUNDER")  # can never be skipped or switched off


class Approvable(models.Model):
    """Shared approval state for content and campaigns."""

    DRAFT, IN_REVIEW, REVISION, REJECTED, APPROVED = "DRAFT", "IN_REVIEW", "REVISION", "REJECTED", "APPROVED"
    GUARDED = ()  # statuses that require full approval
    FROZEN = ()  # statuses in which any edit invalidates the approvals

    created_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    approval_round = models.PositiveSmallIntegerField(default=0)
    current_stage = models.CharField(max_length=14, blank=True)
    submitted_hash = models.CharField(max_length=64, blank=True)
    approved_hash = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    revision_comments = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True

    # -- to be provided by subclasses
    def fingerprint_data(self):  # pragma: no cover
        raise NotImplementedError

    def fingerprint(self):
        raw = json.dumps(self.fingerprint_data(), sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def is_fully_approved(self):
        from . import workflow

        return workflow.is_fully_approved(self)

    @property
    def awaiting_label(self):
        return dict(STAGES).get(self.current_stage, "")

    def save(self, *args, **kwargs):
        if self.pk and self.status in self.FROZEN and self.submitted_hash and self.fingerprint() != self.submitted_hash:
            from . import workflow

            workflow.invalidate(self, "The content was edited after submission, so every earlier approval was cancelled. Submit it again for approval.")
        if self.status in self.GUARDED and not self.is_fully_approved():
            raise ApprovalRequired(f"{self.__class__.__name__} '{self}' cannot be {self.status} without every required approval (including Manager and Founder).")
        super().save(*args, **kwargs)


class Campaign(Approvable):
    DRAFT, IN_REVIEW, REVISION, REJECTED, APPROVED = Approvable.DRAFT, Approvable.IN_REVIEW, Approvable.REVISION, Approvable.REJECTED, Approvable.APPROVED
    ACTIVE, PAUSED, COMPLETED, CANCELLED = "ACTIVE", "PAUSED", "COMPLETED", "CANCELLED"
    STATUSES = [(DRAFT, "Draft"), (IN_REVIEW, "In approval"), (REVISION, "Revision required"), (REJECTED, "Rejected"), (APPROVED, "Approved - ready to start"), (ACTIVE, "Active"),
                (PAUSED, "Paused"), (COMPLETED, "Completed"), (CANCELLED, "Cancelled")]
    GUARDED = (ACTIVE, PAUSED, COMPLETED)
    FROZEN = (IN_REVIEW, APPROVED, ACTIVE, PAUSED)
    CATEGORIES = [("ADMISSION", "Course Admission Campaign"), ("WORKSHOP", "Workshop Promotion Campaign"), ("BRAND", "Brand Awareness"), ("LEADGEN", "Lead Generation"),
                  ("RECRUITMENT", "Recruitment Campaign"), ("WEBSITE", "Website Promotion"), ("FESTIVAL", "Festival Campaign")]
    TYPES = [("ORGANIC", "Organic social"), ("PAID", "Paid ads"), ("EMAIL", "Email / WhatsApp"), ("EVENT", "Event / workshop"), ("INFLUENCER", "Influencer / collaboration"), ("SEO", "SEO / content")]

    name = models.CharField("Campaign name", max_length=140)
    category = models.CharField(max_length=12, choices=CATEGORIES)
    campaign_type = models.CharField(max_length=12, choices=TYPES, default="ORGANIC")
    platform = models.CharField(max_length=10, choices=PLATFORMS + [("ALL", "Multiple platforms")], default="ALL")
    objective = models.TextField("Campaign objective")
    target_audience = models.CharField(max_length=200, blank=True)
    start_date = models.DateField(default=today)
    end_date = models.DateField()
    budget = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    spent = models.DecimalField("Amount spent so far", max_digits=12, decimal_places=2, default=ZERO)
    team = models.ManyToManyField(USER, blank=True, related_name="marketing_campaigns", verbose_name="Assigned team")
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT, db_index=True)
    expected_results = models.TextField(blank=True)
    actual_results = models.TextField(blank=True)
    deadline_notified_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-start_date", "name"]
        constraints = [models.CheckConstraint(condition=Q(end_date__gte=models.F("start_date")), name="campaign_dates_valid")]

    def __str__(self):
        return self.name

    def fingerprint_data(self):
        return [self.name, self.category, self.campaign_type, self.platform, self.objective, self.target_audience, self.start_date, self.end_date, str(self.budget)]


class ContentItem(Approvable):
    DRAFT, IN_REVIEW, REVISION, REJECTED, APPROVED = Approvable.DRAFT, Approvable.IN_REVIEW, Approvable.REVISION, Approvable.REJECTED, Approvable.APPROVED
    SCHEDULED, PUBLISHED, FAILED = "SCHEDULED", "PUBLISHED", "FAILED"
    STATUSES = [(DRAFT, "Draft"), (IN_REVIEW, "In approval"), (REVISION, "Revision required"), (REJECTED, "Rejected"), (APPROVED, "Approved"), (SCHEDULED, "Scheduled"),
                (PUBLISHED, "Published"), (FAILED, "Publishing failed")]
    GUARDED = (SCHEDULED, PUBLISHED, FAILED)
    FROZEN = (IN_REVIEW, APPROVED, SCHEDULED)

    title = models.CharField("Content title", max_length=160)
    platform = models.CharField(max_length=10, choices=PLATFORMS)
    content_type = models.CharField(max_length=14, choices=CONTENT_TYPES)
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.SET_NULL, related_name="content")
    caption = models.TextField(blank=True)
    hashtags = models.CharField(max_length=400, blank=True, help_text="e.g. #python #fullstack #errors2experts")
    description = models.TextField("Content description", blank=True)
    target_audience = models.CharField(max_length=200, blank=True)
    planned_date = models.DateField("Planned publishing date", null=True, blank=True, db_index=True)
    assigned_to = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="marketing_content")
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT, db_index=True)
    published_url = models.URLField(blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def fingerprint_data(self):
        files = []
        if self.pk:
            files = sorted(MarketingFile.objects.filter(content=self, is_creative=True).values_list("id", "size"))
        return [self.title, self.platform, self.content_type, self.campaign_id, self.caption, self.hashtags, self.description, self.target_audience, self.planned_date, files]

    @property
    def is_video(self):
        return self.content_type in VIDEO_TYPES

    def delete(self, *args, **kwargs):
        if self.status not in (self.DRAFT, self.REVISION, self.REJECTED) or self.approval_steps.filter(status="APPROVED").exists():
            raise PermissionDenied("Content that is in approval, approved, scheduled or published cannot be deleted.")
        return super().delete(*args, **kwargs)


class MarketingFile(models.Model):
    """Creative files, supporting documents and library assets. Private storage; served only through permission-checked views."""

    IMAGE, VIDEO, DOCUMENT = "IMAGE", "VIDEO", "DOCUMENT"
    KINDS = [(IMAGE, "Image"), (VIDEO, "Video"), (DOCUMENT, "Document")]
    LIBRARY = [("LOGO", "Company Logo"), ("BRAND", "Brand Guidelines"), ("POST", "Post Designs"), ("REEL", "Reel Videos"), ("PROMO", "Promotional Videos"),
               ("FESTIVAL", "Festival Creatives"), ("COURSE", "Course Banners"), ("WORKSHOP", "Workshop Creatives"), ("CLIENT", "Client Assets")]

    file = models.FileField(storage=private_storage, upload_to="marketing/%Y/%m", max_length=255)
    original_name = models.CharField(max_length=200)
    kind = models.CharField(max_length=8, choices=KINDS)
    content_type = models.CharField(max_length=80)
    size = models.PositiveBigIntegerField()
    title = models.CharField(max_length=160, blank=True)
    content = models.ForeignKey(ContentItem, null=True, blank=True, on_delete=models.CASCADE, related_name="files")
    is_creative = models.BooleanField(default=True, help_text="Creative (design / video) rather than a supporting document.")
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.SET_NULL, related_name="assets")
    library_category = models.CharField(max_length=10, choices=LIBRARY, blank=True, db_index=True)
    uploaded_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class ApprovalStep(models.Model):
    """One decision slot per stage per round. Every decision is stored separately (who, what, when, why)."""

    PENDING, APPROVED, REVISION, REJECTED, VOID, INVALIDATED = "PENDING", "APPROVED", "REVISION", "REJECTED", "VOID", "INVALIDATED"
    STATUSES = [(PENDING, "Pending"), (APPROVED, "Approved"), (REVISION, "Revision requested"), (REJECTED, "Rejected"), (VOID, "Not reached"), (INVALIDATED, "Invalidated by edit")]

    content = models.ForeignKey(ContentItem, null=True, blank=True, on_delete=models.CASCADE, related_name="approval_steps")
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.CASCADE, related_name="approval_steps")
    round = models.PositiveSmallIntegerField()
    order = models.PositiveSmallIntegerField()
    stage = models.CharField(max_length=14, choices=STAGES)
    designated = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # a specific reviewer (e.g. the creator's own Team Lead)
    status = models.CharField(max_length=12, choices=STATUSES, default=PENDING, db_index=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    acted_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    acted_role = models.CharField(max_length=20, blank=True)
    acted_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["round", "order", "id"]
        constraints = [models.CheckConstraint(condition=(Q(content__isnull=False, campaign__isnull=True) | Q(content__isnull=True, campaign__isnull=False)), name="approval_one_subject")]

    @property
    def subject(self):
        return self.content or self.campaign

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Approval records are permanent.")


class PublishingRecord(models.Model):
    SCHEDULED, PUBLISHED, FAILED, CANCELLED = "SCHEDULED", "PUBLISHED", "FAILED", "CANCELLED"
    STATUSES = [(SCHEDULED, "Scheduled"), (PUBLISHED, "Published"), (FAILED, "Failed"), (CANCELLED, "Cancelled")]
    MANUAL, API = "MANUAL", "API"

    content = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="publishing")
    platform = models.CharField(max_length=10, choices=PLATFORMS)
    scheduled_for = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=SCHEDULED, db_index=True)
    method = models.CharField(max_length=6, default=MANUAL)  # API only when a platform integration actually did it
    published_url = models.URLField(blank=True)
    proof = models.ForeignKey(MarketingFile, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    failure_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-scheduled_for"]
        constraints = [models.CheckConstraint(condition=~Q(status="PUBLISHED") | ~Q(published_url="") | Q(proof__isnull=False), name="published_needs_url_or_proof")]

    def save(self, *args, **kwargs):
        if self.status in (self.SCHEDULED, self.PUBLISHED) and not self.content.is_fully_approved():
            raise ApprovalRequired("Only fully approved content can be scheduled or published.")
        if self.status == self.PUBLISHED and not (self.published_url or self.proof_id):
            raise PermissionDenied("Published content needs a published URL or a proof upload.")
        super().save(*args, **kwargs)


class MarketingMetric(models.Model):
    """Monthly performance numbers. `source` keeps manual entries distinguishable from API-sourced numbers."""

    MANUAL, API = "MANUAL", "API"
    month = models.DateField(help_text="Any date in the month")
    platform = models.CharField(max_length=10, choices=PLATFORMS + [("WEBSITE", "Website"), ("ALL", "All platforms")], default="ALL")
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.SET_NULL, related_name="metrics")
    reach = models.PositiveBigIntegerField(default=0)
    impressions = models.PositiveBigIntegerField(default=0)
    engagement = models.PositiveBigIntegerField(default=0)
    followers_gained = models.IntegerField(default=0)
    website_traffic = models.PositiveBigIntegerField(default=0)
    spend = models.DecimalField("Spend (Rs.)", max_digits=12, decimal_places=2, default=ZERO)
    source = models.CharField(max_length=6, default=MANUAL)
    note = models.CharField(max_length=200, blank=True)
    entered_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-month", "platform"]

    def save(self, *args, **kwargs):
        self.month = self.month.replace(day=1)
        super().save(*args, **kwargs)


class DailyReport(models.Model):
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="marketing_reports")
    date = models.DateField(default=today, db_index=True)
    summary = models.TextField("What did you do today?")
    posts_created = models.PositiveSmallIntegerField(default=0)
    reels_created = models.PositiveSmallIntegerField(default=0)
    tasks_completed = models.PositiveSmallIntegerField(default=0)
    leads_generated = models.PositiveSmallIntegerField(default=0)
    blockers = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "user"]
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="uniq_marketing_daily_report")]


class InternEvaluation(models.Model):
    intern = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="marketing_evaluations")
    month = models.DateField()
    evaluator = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    quality_rating = models.PositiveSmallIntegerField(help_text="1 (poor) to 5 (excellent)")
    feedback = models.TextField(blank=True)
    metrics = models.JSONField(default=dict, blank=True)  # snapshot of the automatic numbers at evaluation time
    score = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal("0.0"))
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-month", "intern"]
        constraints = [models.UniqueConstraint(fields=["intern", "month"], name="uniq_intern_eval_month")]


class MarketingActivity(models.Model):
    """The 'recent activities' feed. (The immutable audit trail lives in core.AuditLog and core.ApprovalRecord.)"""

    actor = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    verb = models.CharField(max_length=40, db_index=True)  # SUBMITTED, APPROVED, REJECTED, REVISION, SCHEDULED, PUBLISHED, CREATED, ...
    text = models.CharField(max_length=250)
    url = models.CharField(max_length=200, blank=True)
    content = models.ForeignKey(ContentItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
