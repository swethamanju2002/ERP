from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm
from django.urls import reverse
from django.utils import timezone

from core import roles as R
from core.emailing import queue_email
from core.forms import BootstrapFormMixin
from django.conf import settings

from .models import Team, User


def clean_shift(form, d):
    a, b = d.get("shift_start"), d.get("shift_end")
    if bool(a) != bool(b):
        form.add_error("shift_end" if a else "shift_start", "Set both the login time and the logout time, or leave both empty.")
    elif a and b and b <= a:
        form.add_error("shift_end", "Logout time must be after login time.")


def also_roles_field():
    return forms.MultipleChoiceField(required=False, label="Additional roles (dual role)", choices=[c for c in R.CHOICES if c[0] != R.STUDENT],
                                     widget=forms.SelectMultiple(attrs={"size": 8}),
                                     help_text="Optional. One person can hold several roles, e.g. BDE + HR or Marketing Lead + Manager. They switch between them in the top bar.")


def clean_also_roles(form, d, creator=None):
    primary, extra = d.get("role"), set(d.get("also_roles") or [])
    extra.discard(primary)
    if primary == R.STUDENT and extra:
        form.add_error("also_roles", "A student account cannot have staff roles.")
    if creator is not None and creator.role in R.USER_CREATORS_LIMITED and extra - set(R.MANAGER_CAN_CREATE):
        form.add_error("also_roles", "Only the Founder can give the Founder or Manager role.")
    d["also_roles"] = sorted(extra)


def require_employee_profile(form, d):
    """Staff accounts must carry the HR basics (name, ID, email, phone, DOB, designation, joining date, reporting manager). Students are exempt."""
    role = d.get("role")
    if not role or role == R.STUDENT:
        return
    for name, label in (("phone", "phone number"), ("date_of_birth", "date of birth"), ("designation", "designation"), ("joining_date", "joining date")):
        if not d.get(name):
            form.add_error(name, f"Enter the employee's {label}.")
    if role != R.FOUNDER and not d.get("reports_to"):
        form.add_error("reports_to", "Choose the reporting manager (first approver of leave / WFH requests).")
    if d.get("date_of_birth") and d["date_of_birth"] >= timezone.localdate():
        form.add_error("date_of_birth", "Date of birth must be in the past.")
    code = (d.get("employee_code") or "").strip()
    if code:
        clash = User.objects.filter(employee_code__iexact=code).exclude(pk=getattr(form.instance, "pk", None))
        if clash.exists():
            form.add_error("employee_code", "This employee ID is already used.")


def clean_internship(form, d, required=False):
    start, end = d.get("internship_start"), d.get("internship_end")
    if required:
        for name, val in (("internship_start", start), ("internship_end", end)):
            if not val:
                form.add_error(name, "Required for an intern.")
    if start and end and end < start:
        form.add_error("internship_end", "The end date must be on or after the start date.")


def reports_to_queryset():
    return User.objects.filter(is_active=True, role__in=R.STAFF).order_by("first_name", "username")


class LoginForm(BootstrapFormMixin, AuthenticationForm):
    error_messages = {**AuthenticationForm.error_messages, "invalid_login": "Invalid username or password."}


class UserCreateForm(BootstrapFormMixin, forms.ModelForm):
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput, help_text="Minimum 10 characters; avoid common passwords. The user must change it at first login.")
    password2 = forms.CharField(label="Confirm password", widget=forms.PasswordInput)
    also_roles = also_roles_field()
    staff_type = forms.ChoiceField(label="Employee / Intern", choices=[("EMPLOYEE", "Employee"), ("INTERN", "Intern")], initial="EMPLOYEE", required=False,
                                   help_text="Decides the Employee ID (Employee: E2E-01, Intern: E2E-I01). The role does not change it.")
    student = forms.ModelChoiceField(queryset=None, required=False, label="Student record",
                                     help_text="Only for the Student role: the admitted student this login belongs to.")

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "employee_code", "email", "phone", "date_of_birth", "role", "designation", "joining_date", "reports_to", "team",
                  "employment_status", "work_mode", "shift_start", "shift_end", "track_attendance", "internship_start", "internship_end"]
        labels = {"employee_code": "Employee ID", "date_of_birth": "Date of birth"}
        help_texts = {"employee_code": "Generated automatically from Employee / Intern."}
        widgets = {"internship_start": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "internship_end": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "joining_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "date_of_birth": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "shift_start": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"), "shift_end": forms.TimeInput(attrs={"type": "time"}, format="%H:%M")}

    def __init__(self, *args, creator=None, **kwargs):
        super().__init__(*args, **kwargs)
        from admissions.models import Student

        self.creator = creator
        from accounts.models import peek_employee_code

        ids = self.fields["employee_code"]
        ids.disabled, ids.required = True, False  # never typed: it is generated from the Employee / Intern choice
        stype = (self.data.get("staff_type") if self.is_bound else None) or "EMPLOYEE"
        self.order_fields([f for f in self.fields if f not in ("staff_type", "employee_code")][:3] + ["staff_type", "employee_code"])  # Employee/Intern right before the ID
        ids.initial = peek_employee_code(intern=stype == "INTERN")
        self.fields["staff_type"].widget.attrs["data-code-url"] = reverse("accounts:next_code")
        for n in ("internship_start", "internship_end"):  # only used for interns: the form shows them when "Intern" is chosen
            self.fields[n].required = False
            self.fields[n].widget.attrs["data-intern-only"] = "1"
        for n in ("employment_status", "work_mode"):  # have model defaults (Active / WFO); old clients that do not send them still work
            self.fields[n].required = False
        self.fields["email"].required = True
        self.fields["team"].queryset = Team.objects.filter(is_active=True)
        self.fields["team"].required = False
        self.fields["reports_to"].queryset = reports_to_queryset()
        self.fields["student"].queryset = Student.objects.filter(user__isnull=True)
        if creator is not None and creator.role in R.USER_CREATORS_LIMITED:
            self.fields["role"].choices = [c for c in R.CHOICES if c[0] in R.MANAGER_CAN_CREATE]

    def clean_role(self):
        role = self.cleaned_data["role"]
        if self.creator is not None and self.creator.role in R.USER_CREATORS_LIMITED and role not in R.MANAGER_CAN_CREATE:
            raise forms.ValidationError("Only the Founder can create Founder or Manager accounts.")
        return role

    def clean(self):
        d = super().clean()
        p1, p2 = d.get("password1"), d.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Passwords do not match.")
        elif p1:
            try:
                password_validation.validate_password(p1, User(username=d.get("username", ""), email=d.get("email", "")))
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        clean_shift(self, d)
        clean_also_roles(self, d, self.creator)
        require_employee_profile(self, d)
        if d.get("staff_type") == "INTERN" and d.get("role") != R.STUDENT:
            clean_internship(self, d, required=True)
        else:
            d["internship_start"] = d["internship_end"] = None
        role = d.get("role")
        if role == R.STUDENT:
            if not d.get("student"):
                self.add_error("student", "Choose the student this login belongs to.")
            d["reports_to"] = None
        elif d.get("student"):
            self.add_error("student", "Only the Student role is linked to a student record.")
        return d

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        user.set_extra_roles(self.cleaned_data.get("also_roles") or [])
        user.must_change_password = True
        if not user.employee_code and user.role in R.STAFF:
            from accounts.models import next_employee_code

            user.employee_code = next_employee_code(intern=self.cleaned_data.get("staff_type") == "INTERN")
        if user.role == R.STUDENT:
            user.track_attendance = False
        if self.creator is not None:
            user.created_by = self.creator
            if self.creator.role not in R.USER_CREATORS_NEEDING_APPROVAL:
                user.approval_status, user.is_active = User.APPROVED, True
                user.approved_by, user.approved_at = self.creator, timezone.now()
            else:  # Manager: the account exists but cannot log in until the Founder approves it.
                user.approval_status, user.is_active = User.PENDING, False
        if commit:
            user.save()
            student = self.cleaned_data.get("student")
            if student is not None:
                student.user = user
                student.save(update_fields=["user"])
        return user


class UserEditForm(BootstrapFormMixin, forms.ModelForm):
    also_roles = also_roles_field()

    class Meta:
        model = User
        fields = ["first_name", "last_name", "employee_code", "email", "phone", "date_of_birth", "role", "designation", "joining_date", "reports_to", "team", "employment_status", "work_mode",
                  "shift_start", "shift_end", "track_attendance", "is_active", "internship_start", "internship_end"]
        labels = {"employee_code": "Employee ID", "date_of_birth": "Date of birth"}
        widgets = {"internship_start": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "internship_end": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "joining_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "date_of_birth": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "shift_start": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"), "shift_end": forms.TimeInput(attrs={"type": "time"}, format="%H:%M")}

    def __init__(self, *args, editor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.editor = editor
        for n in ("employment_status", "work_mode"):
            self.fields[n].required = False
        self.fields["email"].required = True
        self.fields["team"].required = False
        if self.instance.pk and self.instance.is_intern:
            for n in ("internship_start", "internship_end"):
                self.fields[n].required = False  # old interns have no dates yet - HR can fill them in when convenient
        else:
            self.fields.pop("internship_start"), self.fields.pop("internship_end")
        if editor is not None and editor.role == R.HR:  # HR can never hand out the Founder / Manager role
            self.fields["role"].choices = [c for c in R.CHOICES if c[0] in R.MANAGER_CAN_CREATE]
        qs = reports_to_queryset()
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
            self.fields["also_roles"].initial = self.instance.extra_role_list
        self.fields["reports_to"].queryset = qs

    def clean(self):
        d = super().clean()
        clean_shift(self, d)
        if "internship_end" in self.fields:
            clean_internship(self, d)
        clean_also_roles(self, d, creator=self.editor)
        if self.editor is not None and self.editor.role == R.HR and d.get("role") not in R.MANAGER_CAN_CREATE:
            self.add_error("role", "Only the Founder can give the Founder or Manager role.")
        if self.instance.pk and self.instance.role != R.STUDENT:  # editing an old account must not be blocked by missing new fields, so only validate what is filled
            if d.get("date_of_birth") and d["date_of_birth"] >= timezone.localdate():
                self.add_error("date_of_birth", "Date of birth must be in the past.")
            code = (d.get("employee_code") or "").strip()
            if code and User.objects.filter(employee_code__iexact=code).exclude(pk=self.instance.pk).exists():
                self.add_error("employee_code", "This employee ID is already used.")
        return d

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_extra_roles(self.cleaned_data.get("also_roles") or [])
        if commit:
            user.save()
        return user

    def clean_reports_to(self):
        boss = self.cleaned_data.get("reports_to")
        seen = set()
        while boss is not None and boss.pk not in seen:  # refuse reporting loops (A -> B -> A)
            if self.instance.pk and boss.pk == self.instance.pk:
                raise forms.ValidationError("This would create a reporting loop.")
            seen.add(boss.pk)
            boss = boss.reports_to
        return self.cleaned_data.get("reports_to")


class TeamForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Team
        fields = ["name", "head", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["head"].queryset = reports_to_queryset()  # exactly the people offered in "Reports to"
        self.fields["head"].required = False


class ProfileForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "phone"]


class LoggedPasswordResetForm(PasswordResetForm):
    """Sends the reset link through the ERP email pipeline (logged, branded). Link host comes from SITE_URL,
    never from the request, to prevent Host-header poisoning."""

    email = forms.EmailField(max_length=254, widget=forms.EmailInput(attrs={"class": "form-control", "autocomplete": "email"}))

    def send_mail(self, subject_template_name, email_template_name, context, from_email, to_email, html_email_template_name=None):
        path = reverse("accounts:password_reset_confirm", kwargs={"uidb64": context["uid"], "token": context["token"]})
        queue_email(to=to_email, subject="Reset your ERP password", heading="Password reset requested",
                    lines=[f"A password reset was requested for the account '{context['user'].get_username()}'.",
                           "The link expires in 1 hour. If you did not request it, ignore this email - your password is unchanged."],
                    action_url=settings.SITE_URL + path, action_label="Choose a new password", email_type="PASSWORD_RESET")