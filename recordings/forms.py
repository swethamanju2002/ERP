from django import forms

from core.forms import BootstrapFormMixin
from core.utils import today
from leads.services import visible_leads
from . import services
from .models import RecordingSettings


class RecordingUploadForm(BootstrapFormMixin, forms.Form):
    lead = forms.ModelChoiceField(queryset=None, label="Lead")
    call_date = forms.DateField(label="Call date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    duration_minutes = forms.IntegerField(required=False, min_value=0, max_value=600, label="Duration (minutes, optional)")
    notes = forms.CharField(required=False, max_length=300, label="Notes (optional)")
    recording = forms.FileField(label="Call recording (mp3, m4a, wav, ogg, webm)")
    consent = forms.BooleanField(required=True, label="")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["lead"].queryset = visible_leads(user).order_by("-updated_at")[:300] if False else visible_leads(user)
        self.fields["consent"].label = RecordingSettings.load().consent_notice
        self.fields["consent"].error_messages["required"] = "Consent must be confirmed before a recording is stored."
        self.fields["call_date"].initial = today()
        self.fields["recording"].help_text = f"Max {RecordingSettings.load().max_upload_mb} MB. Stored privately; only you, your BDE Lead and management can play it."

    def clean_call_date(self):
        d = self.cleaned_data["call_date"]
        if d > today():
            raise forms.ValidationError("The call date cannot be in the future.")
        return d

    def clean_recording(self):
        f = self.cleaned_data["recording"]
        services.validate_audio(f, RecordingSettings.load().max_upload_mb)
        return f


class RecordingSettingsForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = RecordingSettings
        fields = ["retention_days", "auto_delete_enabled", "max_upload_mb", "consent_notice"]

    def clean_retention_days(self):
        v = self.cleaned_data["retention_days"]
        if v < 7:
            raise forms.ValidationError("Keep originals at least 7 days.")
        return v
