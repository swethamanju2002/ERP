from django import forms

from accounts.models import Team, User
from admissions.models import Course
from core import roles as R
from core.forms import BootstrapFormMixin
from core.utils import today

from .models import Target
from .services import period_bounds


class TargetForm(BootstrapFormMixin, forms.ModelForm):
    period_date = forms.DateField(label="Any date inside the week / month / financial year", initial=today,
                                  widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

    class Meta:
        model = Target
        fields = ["scope", "team", "bde", "course", "metric", "period_type", "period_date", "target_value", "incentive_percent", "incentive_min_achievement"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["team"].queryset = Team.objects.filter(is_active=True)
        self.fields["bde"].queryset = User.objects.filter(is_active=True, role__in=[R.BDE, R.BDE_HEAD])
        self.fields["bde"].label = "BDE"
        self.fields["course"].queryset = Course.objects.filter(is_active=True)
        self.fields["course"].help_text = "Optional - makes this a course-wise target."
        self.fields["target_value"].help_text = "Rupees for revenue/EMI/budget targets; a count for admissions targets."
        if self.instance.pk:
            self.fields["period_date"].initial = self.instance.period_start

    def clean(self):
        d = super().clean()
        scope = d.get("scope")
        if scope == Target.TEAM and not d.get("team"):
            self.add_error("team", "Choose the team for a team target.")
        if scope == Target.BDE and not d.get("bde"):
            self.add_error("bde", "Choose the BDE for an individual target.")
        if scope != Target.TEAM:
            d["team"] = None
        if scope != Target.BDE:
            d["bde"] = None
        if d.get("metric") == Target.EXPENSE_BUDGET and scope != Target.ORG:
            self.add_error("scope", "An expense budget applies to the whole organisation.")
        if d.get("metric") == Target.CLIENT_REVENUE and d.get("course"):
            self.add_error("course", "A course does not apply to client revenue.")
        pct_ = d.get("incentive_percent") or 0
        if pct_ < 0 or pct_ > 50:
            self.add_error("incentive_percent", "Enter a percentage between 0 and 50.")
        if pct_ > 0:
            if d.get("metric") != Target.REVENUE:
                self.add_error("incentive_percent", "Incentives apply to revenue targets only.")
            if scope == Target.ORG:
                self.add_error("incentive_percent", "An incentive needs an individual BDE target or a team target (paid to the team's BDE Lead).")
            if scope == Target.TEAM and d.get("team") and not d["team"].head:
                self.add_error("team", "This team has no BDE Lead set, so there is nobody to pay the incentive to.")
        if d.get("target_value") is not None and d["target_value"] <= 0:
            self.add_error("target_value", "Target must be greater than zero.")
        return d

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.period_start, obj.period_end = period_bounds(obj.period_type, self.cleaned_data["period_date"])
        if commit:
            obj.save()
        return obj