from django import forms
from django.core.exceptions import ValidationError

from accounts.models import Team, User
from core import roles as R
from core.forms import BootstrapFormMixin
from core.utils import today
from .models import Meeting

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731
TIME = lambda: forms.TimeInput(attrs={"type": "time"}, format="%H:%M")  # noqa: E731


class MeetingForm(BootstrapFormMixin, forms.ModelForm):
    participants_pick = forms.ModelMultipleChoiceField(queryset=User.objects.none(), required=False, label="Participants", widget=forms.SelectMultiple(attrs={"size": 8}),
                                                       help_text="Hold Ctrl / Cmd to select several. Choosing a team or 'everyone' adds those people too.")
    repeat = forms.ChoiceField(required=False, label="Repeat", choices=[("NONE", "Does not repeat"), ("DAILY", "Every working day"), ("WEEKLY", "Every week")], initial="NONE")
    repeat_until = forms.DateField(required=False, label="Repeat until", widget=DATE())

    class Meta:
        model = Meeting
        fields = ["title", "meeting_type", "description", "date", "start_time", "end_time", "team", "company_wide", "participants_pick", "link", "reminder_minutes", "repeat", "repeat_until"]
        widgets = {"date": DATE(), "start_time": TIME(), "end_time": TIME(), "description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["participants_pick"].queryset = User.objects.filter(is_active=True, role__in=R.STAFF).order_by("first_name", "username")
        self.fields["team"].queryset = Team.objects.all()
        if editing:
            for n in ("repeat", "repeat_until"):
                del self.fields[n]
            self.fields["participants_pick"].initial = list(self.instance.invites.values_list("user_id", flat=True))

    def clean_date(self):
        d = self.cleaned_data["date"]
        if not self.instance.pk and d < today():
            raise ValidationError("A new meeting cannot be in the past.")
        return d

    def clean(self):
        d = super().clean()
        if d.get("repeat") and d["repeat"] != "NONE":
            u = d.get("repeat_until")
            if not u or (d.get("date") and u < d["date"]):
                self.add_error("repeat_until", "Choose a 'repeat until' date on or after the first meeting.")
        if d.get("end_time") and d.get("start_time") and d["end_time"] <= d["start_time"]:
            self.add_error("end_time", "End time must be after the start time.")
        link = d.get("link") or ""
        if link and not link.lower().startswith(("https://", "http://")):
            self.add_error("link", "Enter a full http(s) link.")
        return d
