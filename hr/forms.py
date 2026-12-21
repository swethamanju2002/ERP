from datetime import datetime, timedelta
from decimal import Decimal

from django import forms
from django.db.models import Sum

from accounts.models import User
from core import roles as R
from core.forms import BootstrapFormMixin
from core.utils import fmt_hm, month_bounds, span_hours, today
from . import services
from .models import Attendance, HRSettings, Holiday, InterviewCandidate, OnDutyRequest, Request, SalaryStructure

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731
TIME = lambda: forms.TimeInput(attrs={"type": "time"}, format="%H:%M")  # noqa: E731
MAX_PERMISSION_HOURS = Decimal("4")


class RequestForm(BootstrapFormMixin, forms.ModelForm):
    """One form for all four request kinds; the kind decides which fields are used."""

    class Meta:
        model = Request
        fields = ["leave_type", "from_date", "to_date", "day_part", "start_time", "end_time", "reason", "compensate_on", "compensation_note"]
        widgets = {"from_date": DATE(), "to_date": DATE(), "start_time": TIME(), "end_time": TIME(), "compensate_on": DATE(), "reason": forms.Textarea(attrs={"rows": 3})}
        labels = {"from_date": "From date", "to_date": "To date", "compensate_on": "Compensation day", "compensation_note": "How will you compensate?"}

    def __init__(self, *args, user, kind, **kwargs):
        super().__init__(*args, **kwargs)
        self.user, self.kind = user, kind
        leave = kind in Request.LEAVE_KINDS or kind == Request.WFH
        comp = kind in (Request.COMP_LEAVE, Request.COMP_PERMISSION)
        self.regularize = kind == Request.REGULARIZE
        if leave:
            for f in ("start_time", "end_time"):
                del self.fields[f]
            self.fields["day_part"].help_text = "Half-day applies only when From date and To date are the same."
        else:
            for f in ("to_date", "day_part"):
                del self.fields[f]
            self.fields["from_date"].label = "Date"
        if kind == Request.WFH:
            del self.fields["day_part"]
            self.fields["reason"].label = "Why do you need to work from home?"
        if self.regularize:
            self.fields["from_date"].label = "Date to correct"
            self.fields["from_date"].widget.attrs["max"] = (today() - timedelta(days=1)).isoformat()  # today / future dates cannot be picked
            self.fields["from_date"].widget.attrs["min"] = (today() - timedelta(days=30)).isoformat()
            self.fields["start_time"].required = self.fields["end_time"].required = True
            self.fields["start_time"].label, self.fields["end_time"].label = "Your actual check-in time", "Your actual check-out time"
            self.fields["end_time"].help_text = "Forgot only one? Enter the real time you came / left for both fields - HR will verify."
        if comp:
            self.fields["compensate_on"].required = True
            self.fields["compensation_note"].required = True
            self.fields["compensate_on"].help_text = "The day you worked (or will work) extra, e.g. a Sunday or holiday."
        else:
            del self.fields["compensate_on"], self.fields["compensation_note"]
        if leave and "day_part" in self.fields:
            self.fields["day_part"].initial = Request.FULL
        if kind == Request.LEAVE:  # Sick / Casual must be chosen (no default) on every ordinary leave request
            self.fields["leave_type"] = forms.ChoiceField(label="Leave type", choices=Request.LEAVE_TYPES, required=True,
                                                          widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
                                                          error_messages={"required": "Choose Sick leave or Casual leave."})
        else:
            del self.fields["leave_type"]

    def clean(self):
        d = super().clean()
        cfg = HRSettings.load()
        start = d.get("from_date")
        if not start:
            return d
        t = today()
        if start < t - timedelta(days=30):
            self.add_error("from_date", "Requests older than 30 days cannot be raised; ask HR to record it.")
        if start > t + timedelta(days=365):
            self.add_error("from_date", "Too far in the future.")
        if self.kind == Request.WFH and getattr(self.user, "work_mode", "WFO") == "WFH":
            self.add_error("from_date", "Your account is already a Work-From-Home account - no request is needed.")
            return d
        if self.kind in Request.LEAVE_KINDS or self.kind == Request.WFH:
            end = d.get("to_date") or start
            if end < start:
                self.add_error("to_date", "To date cannot be before From date.")
                return d
            part = d.get("day_part") or Request.FULL
            if part != Request.FULL and end != start:
                self.add_error("day_part", "A half-day request must be for a single date.")
                return d
            days = Decimal(services.working_days_between(start, end, cfg))
            if days == 0:
                self.add_error("from_date", "These dates are all holidays or week-offs - nothing to apply for.")
                return d
            if part != Request.FULL:
                days = Decimal("0.5")
            if self.kind == Request.LEAVE and d.get("leave_type") == Request.SICK and not self._sick_leave_ok(start, end, days):
                return d
            clash = Request.objects.filter(user=self.user, kind__in=((Request.WFH,) if self.kind == Request.WFH else Request.LEAVE_KINDS),
                                           status__in=(Request.PENDING, Request.APPROVED), from_date__lte=end, to_date__gte=start)
            if any(self._overlaps(r, part) for r in clash):
                self.add_error("from_date", "You already have a pending/approved request of this kind on some of these dates.")
            if self.kind == Request.WFH and Request.objects.filter(user=self.user, kind__in=Request.LEAVE_KINDS, status=Request.APPROVED, from_date__lte=end, to_date__gte=start).exists():
                self.add_error("from_date", "You have approved leave on some of these dates.")
            self.days, self.hours = days, Decimal("0")
        elif self.regularize:
            s, e = d.get("start_time"), d.get("end_time")
            if start >= t:
                self.add_error("from_date", "A correction can only be raised for a past day (before today).")
                return d
            if s and e:
                if e <= s:
                    self.add_error("end_time", "Check-out must be after check-in.")
                    return d
                self.hours = span_hours(s, e)
            if Request.objects.filter(user=self.user, kind=Request.REGULARIZE, from_date=start, status=Request.PENDING).exists():
                self.add_error("from_date", "A correction for this day is already waiting for HR.")
            self.days = Decimal("0")
        else:
            s, e = d.get("start_time"), d.get("end_time")
            if not s or not e:
                return d
            if e <= s:
                self.add_error("end_time", "End time must be after start time.")
                return d
            hours = span_hours(s, e)
            if hours > MAX_PERMISSION_HOURS:
                self.add_error("end_time", f"A permission can be at most {fmt_hm(MAX_PERMISSION_HOURS)}. Apply for leave instead.")
            self.over_limit_note = ""
            limit = cfg.monthly_permission_hours
            if limit and self.kind == Request.PERMISSION:  # over the monthly limit: warn, still allow - the extra hours are loss of pay
                used = self.permission_used(start)
                if used + hours > limit:
                    extra = used + hours - limit
                    self.over_limit_note = (f"Company rule: {fmt_hm(limit)} of permission per month. You have used/requested {fmt_hm(used)} this month, so {fmt_hm(extra)} of this request "
                                            f"is above the limit and will be treated as loss of pay.")
            self.hours, self.days = hours, Decimal("0")
        if self.kind in (Request.COMP_LEAVE, Request.COMP_PERMISSION) and d.get("compensate_on") and d["compensate_on"] == start:
            self.add_error("compensate_on", "The compensation day must be a different day from the request day.")
        return d

    def permission_used(self, day):
        ms, me = month_bounds(day)
        return Request.objects.filter(user=self.user, kind=Request.PERMISSION, status__in=(Request.PENDING, Request.APPROVED),
                                      from_date__gte=ms, from_date__lte=me).aggregate(t=Sum("hours"))["t"] or Decimal("0")

    def permission_note(self):
        """Shown on the form: the monthly rule and how much of it is already used."""
        limit = HRSettings.load().monthly_permission_hours
        if self.kind != Request.PERMISSION or not limit:
            return ""
        used = self.permission_used(today())
        return (f"Company rule: {fmt_hm(limit)} of permission per month. You have used/requested {fmt_hm(used)} this month. "
                f"You can apply for more, but time above {fmt_hm(limit)} is loss of pay.")

    def lop_warning(self):
        """Box shown inside the permission form once the month's free permission hours are used up (or the date picked falls in such a month)."""
        limit = HRSettings.load().monthly_permission_hours
        if self.kind != Request.PERMISSION or not limit:
            return ""
        used = self.permission_used(today())
        if used >= limit:
            return (f"This will be considered as Loss of Pay (LOP). You have already used {fmt_hm(used)} of the {fmt_hm(limit)} monthly permission, "
                    f"so the hours you apply for now will be deducted from your salary.")
        return ""

    def _sick_leave_ok(self, start, end, days):
        """Sick leave: not on Monday / Friday / Saturday, and at most one day in a calendar month (pending + approved requests count)."""
        names = dict(enumerate(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]))
        blocked, day = [], start
        while day <= end:
            if day.weekday() in Request.SICK_BLOCKED_WEEKDAYS:
                blocked.append(day)
            day += timedelta(days=1)
        if blocked:
            blocked_names = ", ".join(names[w] for w in Request.SICK_BLOCKED_WEEKDAYS)
            self.add_error("from_date", f"Sick leave cannot be taken on {blocked_names} ({blocked[0]:%d %b} is a {names[blocked[0].weekday()]}). Choose another date or apply for casual leave.")
            return False
        ms, me = month_bounds(start)
        used = Request.objects.filter(user=self.user, kind=Request.LEAVE, leave_type=Request.SICK, status__in=(Request.PENDING, Request.APPROVED),
                                      from_date__gte=ms, from_date__lte=me).aggregate(t=Sum("days"))["t"] or Decimal("0")
        limit = Request.SICK_MONTHLY_LIMIT_DAYS
        if used + days > limit:
            if used:
                self.add_error("from_date", f"You have already applied for sick leave in {start:%B %Y}. Only {limit:g} sick leave per month is allowed.")
            else:
                self.add_error("from_date", f"Sick leave is limited to {limit:g} day per month. Apply for casual leave for longer absences.")
            return False
        return True

    @staticmethod
    def _overlaps(existing, part):
        """Two half-days on the same date (one first-half, one second-half) do not clash."""
        if existing.from_date == existing.to_date and existing.day_part != Request.FULL and part != Request.FULL:
            return existing.day_part == part
        return True

    def save(self, commit=True):
        r = super().save(commit=False)
        r.user, r.kind = self.user, self.kind
        if self.kind in Request.PERMISSION_KINDS or self.regularize:
            r.to_date = r.from_date
        r.days, r.hours = getattr(self, "days", Decimal("0")), getattr(self, "hours", Decimal("0"))
        if self.kind != Request.LEAVE:
            r.leave_type = ""
        if commit:
            r.save()
        return r


class DecisionForm(BootstrapFormMixin, forms.Form):
    comment = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Comment (required when rejecting)"}))


class AttendanceEditForm(BootstrapFormMixin, forms.Form):
    ACTIONS = [("PRESENT", "Present (full day)"), ("HALF_DAY", "Half day"), ("ABSENT", "Absent"), ("AUTO", "Remove override (use check-in hours)")]
    date = forms.DateField(widget=DATE())
    status = forms.ChoiceField(choices=ACTIONS)
    check_in = forms.TimeField(required=False, widget=TIME())
    check_out = forms.TimeField(required=False, widget=TIME())
    reason = forms.CharField(max_length=255, label="Reason (audited)")

    def clean(self):
        d = super().clean()
        if d.get("date") and d["date"] > today():
            self.add_error("date", "You cannot edit a future date.")
        if d.get("check_in") and d.get("check_out") and d["check_out"] <= d["check_in"]:
            self.add_error("check_out", "Check-out must be after check-in.")
        return d


class EmployeeProfileForm(BootstrapFormMixin, forms.ModelForm):
    """What HR may change on an employee: HR profile only (roles/passwords stay with the Founder)."""

    class Meta:
        model = User
        fields = ["employee_code", "designation", "joining_date", "date_of_birth", "employment_status", "work_mode", "reports_to", "shift_start", "shift_end", "track_attendance", "phone"]
        widgets = {"joining_date": DATE(), "date_of_birth": DATE(), "shift_start": TIME(), "shift_end": TIME()}

    def clean(self):
        d = super().clean()
        from accounts.forms import clean_shift

        clean_shift(self, d)
        return d

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reports_to"].queryset = User.objects.filter(is_active=True, role__in=R.STAFF).exclude(pk=self.instance.pk)

    def clean_reports_to(self):
        boss, seen = self.cleaned_data.get("reports_to"), set()
        while boss is not None and boss.pk not in seen:
            if boss.pk == self.instance.pk:
                raise forms.ValidationError("This would create a reporting loop.")
            seen.add(boss.pk)
            boss = boss.reports_to
        return self.cleaned_data.get("reports_to")


class SalaryForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = SalaryStructure
        fields = ["basic", "hra", "allowances", "pf_deduction", "tax_deduction", "other_deduction", "effective_from"]
        widgets = {"effective_from": DATE()}

    def clean(self):
        d = super().clean()
        gross = sum((d.get(f) or Decimal("0")) for f in ("basic", "hra", "allowances"))
        ded = sum((d.get(f) or Decimal("0")) for f in ("pf_deduction", "tax_deduction", "other_deduction"))
        if ded > gross:
            raise forms.ValidationError("Deductions cannot exceed the monthly gross.")
        return d


class HolidayForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Holiday
        fields = ["date", "name"]
        widgets = {"date": DATE()}


class HRSettingsForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = HRSettings
        fields = ["workday_start", "workday_end", "grace_minutes", "full_day_hours", "half_day_hours", "weekly_off_days", "annual_paid_leave", "monthly_permission_hours",
                  "lunch_minutes", "auto_deduct_lunch", "lunch_auto_after_hours", "task_escalate_after_days",
                  "office_name", "office_address", "office_lat", "office_lng", "geofence_meters", "enforce_geofence", "max_gps_accuracy_m"]
        widgets = {"workday_start": TIME(), "workday_end": TIME()}

    def clean(self):
        d = super().clean()
        if d.get("geofence_meters") is not None and not 20 <= d["geofence_meters"] <= 1000:
            self.add_error("geofence_meters", "Use between 20 and 1000 metres.")
        lat, lng = d.get("office_lat"), d.get("office_lng")
        if lat is not None and not -90 <= lat <= 90:
            self.add_error("office_lat", "Latitude must be between -90 and 90.")
        if lng is not None and not -180 <= lng <= 180:
            self.add_error("office_lng", "Longitude must be between -180 and 180.")
        return d

    def clean_geofence_meters(self):
        v = self.cleaned_data["geofence_meters"]
        if not 20 <= v <= 1000:
            raise forms.ValidationError("Use a radius between 20 and 1000 metres.")
        return v

    def clean_weekly_off_days(self):
        v = self.cleaned_data["weekly_off_days"]
        parts = [p.strip() for p in v.split(",") if p.strip()]
        if not all(p.isdigit() and 0 <= int(p) <= 6 for p in parts):
            raise forms.ValidationError("Use numbers 0-6 separated by commas (Monday=0, Sunday=6).")
        return ",".join(sorted(set(parts)))

    def clean(self):
        d = super().clean()
        lat, lng = d.get("office_lat"), d.get("office_lng")
        if (lat is None) != (lng is None):
            self.add_error("office_lng", "Set both latitude and longitude, or leave both empty.")
        elif lat is not None and not (-90 <= lat <= 90 and -180 <= lng <= 180):
            self.add_error("office_lat", "That is not a valid coordinate.")
        if d.get("geofence_meters") is not None and not 20 <= d["geofence_meters"] <= 2000:
            self.add_error("geofence_meters", "Choose between 20 and 2000 metres (GPS is rarely accurate below 20 m).")
        if d.get("half_day_hours") and d.get("full_day_hours") and d["half_day_hours"] >= d["full_day_hours"]:
            self.add_error("half_day_hours", "Half-day hours must be less than full-day hours.")
        return d


class OnDutyForm(BootstrapFormMixin, forms.ModelForm):
    document = forms.FileField(required=False, label="Supporting document (optional)", help_text="PNG, JPEG or PDF.")

    class Meta:
        model = OnDutyRequest
        fields = ["from_date", "to_date", "duration", "start_time", "end_time", "location", "reason", "document"]
        widgets = {"from_date": DATE(), "to_date": DATE(), "start_time": TIME(), "end_time": TIME(), "reason": forms.Textarea(attrs={"rows": 3})}
        labels = {"location": "Work location / visit details", "duration": "Duration"}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_document(self):
        from core.documents import validate_upload

        f = self.cleaned_data.get("document")
        if f and hasattr(f, "content_type"):
            validate_upload(f)
        return f

    def clean(self):
        d = super().clean()
        a, b = d.get("from_date"), d.get("to_date")
        if not a or not b:
            return d
        t = today()
        if b < a:
            self.add_error("to_date", "To date cannot be before From date.")
        if a < t - timedelta(days=7):
            self.add_error("from_date", "On-duty requests can be raised at most 7 days after the day; ask HR to record older ones.")
        if d.get("duration") == OnDutyRequest.HOURS:
            s, e = d.get("start_time"), d.get("end_time")
            if not s or not e:
                self.add_error("start_time", "Enter the start and end time for an hours-based request.")
            elif e <= s:
                self.add_error("end_time", "End time must be after start time.")
            if a != b:
                self.add_error("to_date", "An hours-based request is for a single date.")
        if OnDutyRequest.objects.filter(user=self.user, status__in=(OnDutyRequest.PENDING, OnDutyRequest.APPROVED), from_date__lte=b, to_date__gte=a).exists():
            self.add_error("from_date", "You already have a pending/approved on-duty request on some of these dates.")
        return d

    def save(self, commit=True):
        import uuid

        from core.documents import validate_upload

        r = super().save(commit=False)
        r.user = self.user
        f = self.cleaned_data.get("document")
        if f and hasattr(f, "content_type"):
            _, ext = validate_upload(f)
            f.name = f"{uuid.uuid4().hex}{ext}"  # server-generated, unguessable file name
            r.document = f
        if commit:
            r.save()
        return r


class ProductivityReportForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        from .models import ProductivityReport as _M

        model = _M
        fields = ["date", "tasks_planned", "tasks_completed", "blockers", "hours_worked", "tomorrow_plan"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "tasks_planned": forms.Textarea(attrs={"rows": 3}),
                   "tasks_completed": forms.Textarea(attrs={"rows": 4}), "blockers": forms.Textarea(attrs={"rows": 2}), "tomorrow_plan": forms.Textarea(attrs={"rows": 3}),
                   "hours_worked": forms.NumberInput(attrs={"step": "0.5", "min": "0", "max": "24"})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_date(self):
        from core.utils import today
        from .models import ProductivityReport

        d = self.cleaned_data["date"]
        if d > today():
            raise forms.ValidationError("You cannot report for a future date.")
        if ProductivityReport.objects.filter(user=self.user, date=d).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("You already submitted a report for this date.")
        return d

    def clean_hours_worked(self):
        h = self.cleaned_data["hours_worked"]
        if h < 0 or h > 24:
            raise forms.ValidationError("Enter hours between 0 and 24.")
        return h


class ProductivityReplyForm(BootstrapFormMixin, forms.Form):
    message = forms.CharField(label="Your reply", widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Write your reply..."}), max_length=4000)

    def clean_message(self):
        m = self.cleaned_data["message"].strip()
        if not m:
            raise forms.ValidationError("Write a reply first.")
        return m


class InterviewCandidateForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = InterviewCandidate
        fields = ["name", "phone", "email", "position", "status", "interview_at", "mode", "meeting_link", "interviewer", "feedback"]
        widgets = {"interview_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"), "feedback": forms.Textarea(attrs={"rows": 3})}
        help_texts = {"status": "Scheduled needs an interview date and time."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["interview_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"]
        self.fields["interviewer"].queryset = User.objects.filter(is_active=True, role__in=R.STAFF).order_by("first_name", "username")
        self.fields["interviewer"].empty_label = "- not assigned -"

    def clean_phone(self):
        phone = "".join(ch for ch in self.cleaned_data["phone"] if ch.isdigit() or ch == "+")
        if len("".join(c for c in phone if c.isdigit())) < 10:
            raise forms.ValidationError("Enter a valid mobile number (at least 10 digits).")
        return phone

    def clean(self):
        d = super().clean()
        if d.get("status") == InterviewCandidate.SCHEDULED and not d.get("interview_at"):
            self.add_error("interview_at", "Choose the interview date and time for a scheduled interview.")
        if d.get("mode") == InterviewCandidate.ONLINE and not d.get("meeting_link") and d.get("status") == InterviewCandidate.SCHEDULED:
            self.add_error("meeting_link", "Add the meeting link for an online interview.")
        return d