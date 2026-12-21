from django import forms

from accounts.models import User
from admissions.models import Admission, Course, Student
from core import roles as R
from core.forms import BootstrapFormMixin
from .models import Batch, BatchStudent, ClassLog, SyllabusTopic


class BatchForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Batch
        fields = ["name", "course", "trainer", "start_date", "end_date", "timing", "is_active"]
        widgets = {"start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["trainer"].queryset = User.objects.filter(role__in=R.TRAINER_ROLES, is_active=True)
        self.fields["course"].queryset = Course.objects.filter(is_active=True)


class TopicForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = SyllabusTopic
        fields = ["order", "title", "description", "planned_hours"]
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}


class AddStudentForm(BootstrapFormMixin, forms.Form):
    student = forms.ModelChoiceField(queryset=Student.objects.none(), label="Add student")

    def __init__(self, *args, batch, **kwargs):
        super().__init__(*args, **kwargs)
        ids = Admission.objects.filter(course=batch.course, status=Admission.APPROVED).values_list("student_id", flat=True)
        self.fields["student"].queryset = Student.objects.filter(pk__in=ids).exclude(batch_memberships__batch=batch).order_by("full_name")


class ClassLogForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = ClassLog
        fields = ["date", "title", "summary", "homework"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "summary": forms.Textarea(attrs={"rows": 2}), "homework": forms.Textarea(attrs={"rows": 2})}


# =====================================================================================  Round 5
from datetime import timedelta  # noqa: E402
from decimal import Decimal  # noqa: E402

from django.core.exceptions import ValidationError  # noqa: E402

from core.documents import validate_upload  # noqa: E402
from core.utils import today  # noqa: E402
from . import r5_services  # noqa: E402
from .models import StudentLeave, ValidationTest  # noqa: E402

DATE_W = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731
TIME_W = lambda: forms.TimeInput(attrs={"type": "time"}, format="%H:%M")  # noqa: E731


class ValidationTestForm(BootstrapFormMixin, forms.ModelForm):
    students = forms.ModelMultipleChoiceField(queryset=Student.objects.none(), required=False, label="Individual students (optional)", widget=forms.SelectMultiple(attrs={"size": 6}),
                                              help_text="Pick a batch, individual students, or both. Hold Ctrl / Cmd to select several.")

    class Meta:
        model = ValidationTest
        fields = ["title", "test_date", "total_marks", "batch", "students", "description", "instructions"]
        widgets = {"test_date": DATE_W(), "description": forms.Textarea(attrs={"rows": 2}), "instructions": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        batches = Batch.objects.filter(is_active=True)
        if user.role == R.TRAINER:
            batches = batches.filter(trainer=user)
        self.fields["batch"].queryset = batches
        self.fields["batch"].required = False
        self.fields["batch"].label = "Assign to whole batch"
        ids = BatchStudent.objects.filter(batch__in=batches, is_active=True).values_list("student_id", flat=True)
        self.fields["students"].queryset = Student.objects.filter(pk__in=ids).order_by("full_name")

    def clean_total_marks(self):
        v = self.cleaned_data["total_marks"]
        if v <= 0:
            raise ValidationError("Total marks must be greater than zero.")
        return v

    def clean(self):
        d = super().clean()
        if not d.get("batch") and not d.get("students"):
            self.add_error("batch", "Choose a batch or at least one student.")
        return d


class ProjectForm(BootstrapFormMixin, forms.Form):
    title = forms.CharField(max_length=160)
    description = forms.CharField(widget=forms.Textarea(attrs={"rows": 4}))
    notes = forms.CharField(required=False, label="Additional notes", widget=forms.Textarea(attrs={"rows": 2}))
    attachment = forms.FileField(required=False, label="Project file (ZIP, PDF, document or source file)", help_text="Max 15 MB. Submission date is recorded automatically.")

    def __init__(self, *args, with_title=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not with_title:
            del self.fields["title"]

    def clean_attachment(self):
        f = self.cleaned_data.get("attachment")
        if f:
            r5_services.validate_project_file(f)
        return f


class ReviewForm(BootstrapFormMixin, forms.Form):
    comment = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Review comment / feedback for the student"}))


class StudentLeaveForm(BootstrapFormMixin, forms.ModelForm):
    proof = forms.FileField(required=False, label="Supporting proof (optional)", help_text="PNG, JPEG or PDF, max 5 MB.")

    class Meta:
        model = StudentLeave
        fields = ["kind", "from_date", "to_date", "start_time", "end_time", "reason", "proof"]
        widgets = {"from_date": DATE_W(), "to_date": DATE_W(), "start_time": TIME_W(), "end_time": TIME_W(), "reason": forms.Textarea(attrs={"rows": 3})}
        labels = {"kind": "Request type"}
        help_texts = {"start_time": "Permission only (late arrival / early leave).", "end_time": "Permission only."}

    def __init__(self, *args, student, **kwargs):
        super().__init__(*args, **kwargs)
        self.student = student

    def clean_proof(self):
        f = self.cleaned_data.get("proof")
        if f:
            validate_upload(f)
        return f

    def clean(self):
        d = super().clean()
        a, b = d.get("from_date"), d.get("to_date")
        if not a or not b:
            return d
        if b < a:
            self.add_error("to_date", "To date cannot be before From date.")
        if a < today() - timedelta(days=7):
            self.add_error("from_date", "You can apply at most 7 days after the day. Please talk to your trainer.")
        if d.get("kind") == StudentLeave.PERMISSION:
            s, e = d.get("start_time"), d.get("end_time")
            if a != b:
                self.add_error("to_date", "A permission is for a single day.")
            if not s or not e or e <= s:
                self.add_error("end_time", "Enter a start time and a later end time for a permission.")
        if StudentLeave.objects.filter(student=self.student, status__in=(StudentLeave.PENDING, StudentLeave.APPROVED), from_date__lte=b, to_date__gte=a).exists():
            self.add_error("from_date", "You already have a pending/approved request on some of these dates.")
        return d
