from django import forms

from core.forms import BootstrapFormMixin
from core.richtext import clean_rich_text
from .models import Task
from .services import assignable_users
from .uploads import MultipleFileField, VoiceNoteField


class TaskForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Task
        fields = ["title", "description", "assigned_to", "priority", "due_date", "due_time"]
        widgets = {"description": forms.Textarea(attrs={"rows": 4, "class": "js-ckeditor"}), "due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "due_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M")}

    voice_note = VoiceNoteField(required=False, label="Voice note", widget=forms.ClearableFileInput(attrs={"accept": "audio/*"}))
    attachments = MultipleFileField(required=False, label="Images & documents")

    def __init__(self, *args, assigner, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_to"].queryset = assignable_users(assigner)
        self.fields["assigned_to"].label = "Allocate to"
        self.fields["due_time"].label = "Due time"

    def clean(self):
        d = super().clean()
        if d.get("due_time") and not d.get("due_date"):
            self.add_error("due_date", "Choose the due date as well as the due time.")
        return d

    def clean_description(self):
        return clean_rich_text(self.cleaned_data.get("description", ""))


class ProgressForm(BootstrapFormMixin, forms.Form):
    STATUS = [(Task.TODO, "To do"), (Task.IN_PROGRESS, "In progress"), (Task.BLOCKED, "Blocked (explain below)"), (Task.SUBMITTED, "Completed - send for review (100%)")]
    status = forms.ChoiceField(choices=STATUS)
    progress = forms.IntegerField(min_value=0, max_value=100, label="Progress %", widget=forms.NumberInput(attrs={"type": "range", "min": 0, "max": 100, "step": 5, "class": "form-range"}))
    note = forms.CharField(required=False, label="What did you do / what is blocking you?", widget=forms.Textarea(attrs={"rows": 3}))
    voice_note = VoiceNoteField(required=False, label="Voice note", widget=forms.ClearableFileInput(attrs={"accept": "audio/*"}))
    attachments = MultipleFileField(required=False, label="Proof - images & documents")


class AttachForm(BootstrapFormMixin, forms.Form):
    note = forms.CharField(required=False, label="Message (optional)", widget=forms.Textarea(attrs={"rows": 2}))
    voice_note = VoiceNoteField(required=False, label="Voice note", widget=forms.ClearableFileInput(attrs={"accept": "audio/*"}))
    attachments = MultipleFileField(required=False, label="Images & documents")

    def clean(self):
        d = super().clean()
        if not d.get("attachments") and not d.get("voice_note") and not (d.get("note") or "").strip():
            raise forms.ValidationError("Add a voice note, a file or a message.")
        return d


class ReviewForm(BootstrapFormMixin, forms.Form):
    note = forms.CharField(required=False, label="Comment", widget=forms.Textarea(attrs={"rows": 2}))


class ExtendDueForm(BootstrapFormMixin, forms.Form):
    due_date = forms.DateField(label="New due date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    due_time = forms.TimeField(required=False, label="Due time", widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    note = forms.CharField(required=False, label="Reason", widget=forms.Textarea(attrs={"rows": 2}))