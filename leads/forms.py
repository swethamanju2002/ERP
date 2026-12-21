from django import forms

from accounts.models import User
from core import roles as R
from core.forms import BootstrapFormMixin
from core.utils import today
from . import services
from .models import Lead, LeadActivity, SalesDailyReport

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731
COMMON = ["name", "phone", "email", "city", "source", "campaign", "priority", "next_follow_up", "notes"]
TRAINING = ["course", "qualification", "college", "year_of_study", "preferred_mode", "preferred_batch"]
SERVICES = ["company", "designation", "service_type", "budget", "expected_timeline", "requirement"]


class LeadForm(BootstrapFormMixin, forms.ModelForm):
    assign_to = forms.ModelChoiceField(queryset=User.objects.none(), required=False, label="Assign to", help_text="Leave empty to keep it yourself (or in the unassigned pool).")

    class Meta:
        model = Lead
        fields = COMMON + TRAINING + SERVICES
        widgets = {"next_follow_up": DATE(), "notes": forms.Textarea(attrs={"rows": 2}), "requirement": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, line, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.line, self.actor = line, actor
        drop = SERVICES if line == Lead.TRAINING else TRAINING
        for f in drop:
            del self.fields[f]
        if line == Lead.TRAINING:
            from admissions.models import Course

            self.fields["course"].queryset = Course.objects.filter(is_active=True)
            self.fields["course"].label = "Course interested in"
        self.fields["source"].choices = [c for c in Lead.SOURCES if c[0] != "EXCEL"] + [("EXCEL", "Uploaded sheet")]
        from marketing.models import Campaign

        self.fields["campaign"].queryset = Campaign.objects.exclude(status=Campaign.CANCELLED).order_by("-start_date")
        self.fields["campaign"].required = False
        self.fields["email"].required = False
        targets = services.assignable_targets(actor)
        if targets.exists() and not self.instance.pk:
            self.fields["assign_to"].queryset = targets
        else:
            del self.fields["assign_to"]

    def clean_phone(self):
        phone = self.cleaned_data["phone"]
        key = services.phone_key(phone)
        if len(key) < 10:
            raise forms.ValidationError("Enter a 10-digit mobile number.")
        clash = Lead.objects.filter(line=self.line, phone_key=key).exclude(pk=self.instance.pk).select_related("owner").first()
        if clash:
            raise forms.ValidationError(f"This number is already a lead ({clash.name}, owned by {clash.owner or 'the unassigned pool'}). Open that lead instead.")
        return phone

    def save(self, commit=True):
        lead = super().save(commit=False)
        lead.line = self.line
        if not lead.pk:
            lead.created_by = self.actor
            target = self.cleaned_data.get("assign_to")
            if target is None and self.actor.role in (R.BDE_HEAD, R.BDE, R.INTERN, R.EMPLOYEE):
                target = self.actor
            if target is not None:
                if target.role == R.BDE_HEAD:
                    lead.team_lead = target
                else:
                    lead.owner = target
                    boss = target.reports_to
                    lead.team_lead = target if target.role == R.BDE_HEAD else (boss if boss and boss.role == R.BDE_HEAD else None)
                lead.assigned_by = self.actor
        if commit:
            lead.save()
        return lead


class ConversationForm(BootstrapFormMixin, forms.Form):
    kind = forms.ChoiceField(label="Type", choices=[(k, l) for k, l in LeadActivity.KINDS if k in LeadActivity.CONVERSATIONS] + [(LeadActivity.NOTE, "Internal note")])
    direction = forms.ChoiceField(choices=[("OUT", "We contacted them"), ("IN", "They contacted us")], required=False)
    outcome = forms.ChoiceField(choices=LeadActivity.OUTCOMES, required=False)
    duration_min = forms.IntegerField(required=False, min_value=0, max_value=600, label="Duration (min)")
    summary = forms.CharField(label="What was discussed", widget=forms.Textarea(attrs={"rows": 3}))
    next_follow_up = forms.DateField(required=False, widget=DATE(), label="Next follow-up on")
    new_status = forms.ChoiceField(required=False, label="Move to stage")

    def __init__(self, *args, lead, **kwargs):
        super().__init__(*args, **kwargs)
        self.lead = lead
        self.fields["new_status"].choices = [("", "Keep current stage")] + [c for c in Lead.stage_choices(lead.line) if c[0] not in (Lead.WON, Lead.LOST)]
        self.fields["next_follow_up"].initial = lead.next_follow_up

    def clean(self):
        d = super().clean()
        nf = d.get("next_follow_up")
        if nf and nf < today():
            self.add_error("next_follow_up", "The follow-up date cannot be in the past.")
        if d.get("kind") in LeadActivity.CONVERSATIONS and self.lead.is_open and not nf and not (self.lead.next_follow_up and self.lead.next_follow_up >= today()):
            self.add_error("next_follow_up", "Every open lead needs its next follow-up date - when will you contact them again?")
        return d


class StatusForm(BootstrapFormMixin, forms.Form):
    status = forms.ChoiceField(label="Stage")
    deal_value = forms.DecimalField(required=False, min_value=0, max_digits=12, decimal_places=2, label="Fee / project value (Rs.)")
    lost_reason = forms.CharField(required=False, max_length=160, label="Reason lost")

    def __init__(self, *args, lead, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = Lead.stage_choices(lead.line)
        self.fields["status"].initial = lead.status
        self.fields["deal_value"].initial = lead.deal_value


class ImportForm(BootstrapFormMixin, forms.Form):
    line = forms.ChoiceField(choices=Lead.LINES, label="Which business is this sheet for?")
    file = forms.FileField(label="Excel (.xlsx) or CSV file")
    batch_name = forms.CharField(max_length=120, label="Batch name", help_text="e.g. 'Nov 2026 college drive' - helps you track where leads came from.")
    assign_to = forms.ModelChoiceField(queryset=User.objects.none(), required=False, label="Assign the leads to",
                                       help_text="Choose a BDE Lead (they distribute to their team), the Founder / Manager, or a person directly. Empty = unassigned pool.")

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.marketing = actor.role in R.MARKETING_ROLES
        self.fields["assign_to"].queryset = services.assignable_targets(actor)
        if self.marketing:  # marketing hands the sheet over to the sales pool; the Founder / Manager distribute it
            del self.fields["assign_to"]
            from marketing.models import Campaign
            self.fields["source"] = forms.ChoiceField(label="Where did these leads come from?", choices=[(k, v) for k, v in Lead.SOURCES if k in Lead.MARKETING_SOURCES])
            self.fields["campaign"] = forms.ModelChoiceField(queryset=Campaign.objects.all(), required=False, label="Campaign (optional)", empty_label="No campaign")
            order = ["line", "source", "campaign", "batch_name", "file"]
            self.order_fields(order)
            for f in self.fields.values():
                if not f.widget.attrs.get("class"):
                    f.widget.attrs["class"] = "form-select" if isinstance(f, forms.ChoiceField) else "form-control"


class BulkAssignForm(forms.Form):
    target = forms.ModelChoiceField(queryset=User.objects.none(), required=False)

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target"].queryset = services.assignable_targets(actor)


class SalesDailyReportForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = SalesDailyReport
        fields = ["date", "summary", "calls_made", "conversations", "meetings_demos", "leads_won", "admissions_submitted", "blockers"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "summary": forms.Textarea(attrs={"rows": 4}), "blockers": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > today():
            raise forms.ValidationError("You cannot report for a future date.")
        if SalesDailyReport.objects.filter(user=self.user, date=d).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("You already submitted a report for this date.")
        return d