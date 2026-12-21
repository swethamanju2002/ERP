import re
from decimal import Decimal

from django import forms

from accounts.models import User
from core import roles as R
from core.forms import BootstrapFormMixin
from core.utils import today
from taskboard.forms import TaskForm
from taskboard.models import Task
from . import access
from .models import PLATFORMS, Campaign, ContentItem, DailyReport, InternEvaluation, MarketingFile, MarketingMetric, MarketingSettings
from .uploads import MarketingFilesField

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731
CAPTION_LIMITS = {"INSTAGRAM": 2200, "LINKEDIN": 3000, "FACEBOOK": 20000, "YOUTUBE": 5000}


def team_queryset():
    return User.objects.filter(is_active=True, role__in=R.MARKETING_ROLES + (R.TEAM_LEAD,)).order_by("first_name", "username")


class ContentForm(BootstrapFormMixin, forms.ModelForm):
    creatives = MarketingFilesField(required=False, label="Creative - image(s) / video")
    documents = MarketingFilesField(required=False, label="Supporting documents")

    class Meta:
        model = ContentItem
        fields = ["title", "platform", "content_type", "campaign", "caption", "hashtags", "description", "target_audience", "planned_date", "assigned_to"]
        widgets = {"planned_date": DATE(), "caption": forms.Textarea(attrs={"rows": 4}), "description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["campaign"].queryset = access.visible_campaigns(user).exclude(status__in=(Campaign.CANCELLED, Campaign.COMPLETED))
        self.fields["campaign"].required = False
        self.fields["assigned_to"].queryset = team_queryset()
        self.fields["assigned_to"].required = False
        self.fields["assigned_to"].label = "Assigned employee"
        if not self.instance.pk:
            # New content can go to several platforms at once: one tick per platform (a separate draft is created for each, so each is approved and published on its own).
            del self.fields["platform"]
            plats = forms.MultipleChoiceField(choices=PLATFORMS, label="Platforms", widget=forms.CheckboxSelectMultiple, help_text="Tick every platform this content is for. A separate draft is created for each platform.",
                                              error_messages={"required": "Choose at least one platform."})
            self.fields = {k: v for k, v in [("title", self.fields["title"]), ("platforms", plats), *[(k, v) for k, v in self.fields.items() if k != "title"]]}

    def clean_hashtags(self):
        tags = self.cleaned_data["hashtags"].replace(",", " ").split()
        bad = [t for t in tags if not re.fullmatch(r"#[\w]{1,60}", t, re.UNICODE)]
        if bad:
            raise forms.ValidationError("Hashtags must start with # and contain letters/numbers only: " + ", ".join(bad[:3]))
        if len(tags) > 30:
            raise forms.ValidationError("Use at most 30 hashtags.")
        return " ".join(tags)

    def clean(self):
        d = super().clean()
        labels = dict(PLATFORMS)
        plats = d.get("platforms") if "platforms" in self.fields else ([d["platform"]] if d.get("platform") else [])
        for plat in plats or []:
            if d.get("caption") and len(d["caption"]) > CAPTION_LIMITS[plat]:
                self.add_error("caption", f"{labels[plat]} captions can have at most {CAPTION_LIMITS[plat]} characters.")
            if plat == "YOUTUBE" and d.get("title") and len(d["title"]) > 100:
                self.add_error("title", "YouTube titles can have at most 100 characters.")
            if plat == "LINKEDIN" and d.get("content_type") == "REEL":
                self.add_error("content_type", "LinkedIn does not support Reels - choose Short Video (or untick LinkedIn).")
        files = d.get("creatives") or []
        from .uploads import classify

        for f in files:
            kind = classify(f)[0]
            if kind == "DOCUMENT":
                self.add_error("creatives", f"'{f.name}' is a document - add it under 'Supporting documents'.")
            if d.get("content_type") in ("REEL", "SHORT_VIDEO") and kind != "VIDEO":
                self.add_error("creatives", "A Reel / Short Video needs a video file.")
        return d


class CampaignForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Campaign
        fields = ["name", "category", "campaign_type", "platform", "objective", "target_audience", "start_date", "end_date", "budget", "team", "expected_results"]
        widgets = {"start_date": DATE(), "end_date": DATE(), "objective": forms.Textarea(attrs={"rows": 3}), "expected_results": forms.Textarea(attrs={"rows": 2}),
                   "team": forms.SelectMultiple(attrs={"size": 6})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["team"].queryset = team_queryset()
        self.fields["team"].required = False

    def clean(self):
        d = super().clean()
        if d.get("start_date") and d.get("end_date") and d["end_date"] < d["start_date"]:
            self.add_error("end_date", "End date cannot be before the start date.")
        if d.get("budget") is not None and d["budget"] < 0:
            self.add_error("budget", "Budget cannot be negative.")
        return d


class CampaignResultsForm(BootstrapFormMixin, forms.ModelForm):
    """Running numbers - editable while the campaign runs without cancelling its approval."""

    class Meta:
        model = Campaign
        fields = ["spent", "actual_results"]
        widgets = {"actual_results": forms.Textarea(attrs={"rows": 3})}


class MarketingTaskForm(TaskForm):
    class Meta(TaskForm.Meta):
        fields = TaskForm.Meta.fields + ["start_date", "reference_links", "campaign"]
        widgets = {**TaskForm.Meta.widgets, "start_date": DATE(), "reference_links": forms.Textarea(attrs={"rows": 2, "placeholder": "One link per line"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["due_date"].required = True
        self.fields["due_date"].label = "Deadline"
        self.fields["campaign"].queryset = Campaign.objects.exclude(status=Campaign.CANCELLED)
        self.fields["campaign"].required = False

    def clean(self):
        d = super().clean()
        if d.get("start_date") and d.get("due_date") and d["due_date"] < d["start_date"]:
            self.add_error("due_date", "The deadline cannot be before the start date.")
        return d

    def save(self, commit=True):
        task = super().save(commit=False)
        task.is_marketing = True
        if commit:
            task.save()
        return task


class DecisionForm(BootstrapFormMixin, forms.Form):
    comment = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Feedback for the creator (required for revision / reject)"}))


class ScheduleForm(BootstrapFormMixin, forms.Form):
    when = forms.DateTimeField(label="Publish on", widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"), input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"])


class PublishedForm(BootstrapFormMixin, forms.Form):
    published_url = forms.URLField(required=False, label="Published URL")
    proof = MarketingFilesField(required=False, label="OR upload proof (screenshot)")

    def clean(self):
        d = super().clean()
        if not d.get("published_url") and not d.get("proof"):
            raise forms.ValidationError("Enter the published URL or upload proof - publication cannot be recorded without one of them.")
        return d


class FailedForm(BootstrapFormMixin, forms.Form):
    reason = forms.CharField(max_length=300)


class AttachForm(BootstrapFormMixin, forms.Form):
    creatives = MarketingFilesField(required=False, label="Creative - image(s) / video")
    documents = MarketingFilesField(required=False, label="Supporting documents")


class LibraryUploadForm(BootstrapFormMixin, forms.Form):
    files = MarketingFilesField(label="Files")
    category = forms.ChoiceField(choices=MarketingFile.LIBRARY)
    title = forms.CharField(max_length=160, required=False)
    campaign = forms.ModelChoiceField(queryset=Campaign.objects.none(), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["campaign"].queryset = Campaign.objects.exclude(status=Campaign.CANCELLED)

    def clean_files(self):
        files = self.cleaned_data["files"]
        if not files:
            raise forms.ValidationError("Choose at least one file.")
        return files


class MetricForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = MarketingMetric
        fields = ["month", "platform", "campaign", "reach", "impressions", "engagement", "followers_gained", "website_traffic", "spend", "note"]
        widgets = {"month": DATE()}
        help_texts = {"note": "Where the numbers came from (e.g. Instagram Insights export)."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["campaign"].required = False


class DailyReportForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = DailyReport
        fields = ["date", "summary", "posts_created", "reels_created", "tasks_completed", "leads_generated", "blockers"]
        widgets = {"date": DATE(), "summary": forms.Textarea(attrs={"rows": 4}), "blockers": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > today():
            raise forms.ValidationError("You cannot report for a future date.")
        if DailyReport.objects.filter(user=self.user, date=d).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("You already submitted a report for this date.")
        return d


class EvaluationForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = InternEvaluation
        fields = ["quality_rating", "feedback"]
        widgets = {"quality_rating": forms.NumberInput(attrs={"min": 1, "max": 5}), "feedback": forms.Textarea(attrs={"rows": 4})}

    def clean_quality_rating(self):
        v = self.cleaned_data["quality_rating"]
        if not 1 <= v <= 5:
            raise forms.ValidationError("Rate from 1 to 5.")
        return v


class SettingsForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = MarketingSettings
        fields = ["require_team_lead", "require_marketing_lead", "approval_reminder_hours"]