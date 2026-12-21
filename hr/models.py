"""HR: attendance (check-in/out sessions), holidays, leave/permission requests with a multi-stage approval chain, payroll."""
from datetime import time
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.models import private_storage
from core.utils import fmt_hm, today

USER = settings.AUTH_USER_MODEL
ZERO = Decimal("0.00")


class HRSettings(models.Model):
    """Single-row policy table (use HRSettings.load())."""

    workday_start = models.TimeField(default=time(9, 30))
    workday_end = models.TimeField(default=time(18, 30))
    grace_minutes = models.PositiveSmallIntegerField("Late grace (minutes)", default=10)
    full_day_hours = models.DecimalField("Hours for a full day", max_digits=4, decimal_places=2, default=Decimal("8.00"))
    half_day_hours = models.DecimalField("Hours for a half day", max_digits=4, decimal_places=2, default=Decimal("4.00"))
    weekly_off_days = models.CharField("Weekly off days", max_length=20, default="6", help_text="Comma separated, Monday=0 ... Sunday=6. Example: 6 for Sunday, 5,6 for Saturday+Sunday.")
    annual_paid_leave = models.DecimalField("Paid leave per financial year (days)", max_digits=5, decimal_places=1, default=Decimal("12.0"),
                                            help_text="Approved leave beyond this is treated as loss of pay in payroll. Compensatory leave never reduces it.")
    monthly_permission_hours = models.DecimalField("Permission limit per month (hours, 0 = no limit)", max_digits=4, decimal_places=1, default=Decimal("2.0"))
    office_name = models.CharField(max_length=80, default="Errors2Experts")
    office_address = models.CharField(max_length=250, default="Errors2Experts, First Floor, Aruna Clinic, City Hospital, opposite Trichy - Dindigul Road, NGO Colony, Dindigul, Tamil Nadu 624005")
    office_lat = models.DecimalField("Office latitude", max_digits=9, decimal_places=6, null=True, blank=True,
                                     help_text="Set this by pressing 'Use my current location' while you stand in the office. Until it is set, check-in is NOT restricted by location.")
    office_lng = models.DecimalField("Office longitude", max_digits=9, decimal_places=6, null=True, blank=True)
    geofence_meters = models.PositiveSmallIntegerField("Allowed distance from the office (metres)", default=100)
    enforce_geofence = models.BooleanField("Only allow check-in / check-out inside the office area", default=True,
                                           help_text="People working elsewhere use 'On duty' (a reason is mandatory and their reporting person is told).")
    max_gps_accuracy_m = models.PositiveSmallIntegerField("Reject GPS readings less accurate than (metres)", default=150)
    lunch_minutes = models.PositiveSmallIntegerField("Lunch break (minutes)", default=60)
    auto_deduct_lunch = models.BooleanField("Deduct lunch automatically when nobody presses the lunch button", default=True,
                                            help_text="If an employee works a long day without recording lunch, the lunch break is subtracted from worked hours.")
    lunch_auto_after_hours = models.DecimalField("...only when the day is at least this many hours", max_digits=3, decimal_places=1, default=Decimal("6.0"))
    lunch_warn_minutes = models.PositiveSmallIntegerField("Lunch warning at (minutes used)", default=45, help_text="A reminder is shown (and sent once) when this much of the lunch break is used.")
    require_onduty_approval = models.BooleanField("On-duty needs an approved On-duty request", default=False,
                                                   help_text="Off (default, as before): anyone may check in 'On duty' with a reason. On: the geofence is skipped only for an approved On-duty request.")
    task_escalate_after_days = models.PositiveSmallIntegerField("Escalate overdue tasks to HR/Manager/Founder after (days)", default=3)

    class Meta:
        verbose_name_plural = "HR settings"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def weekoff_set(self):
        return {int(x) for x in self.weekly_off_days.split(",") if x.strip().isdigit() and 0 <= int(x) <= 6}

    def __str__(self):
        return "HR settings"


class Holiday(models.Model):
    date = models.DateField(unique=True)
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.date} {self.name}"


# ------------------------------------------------------------------------------ attendance
class Attendance(models.Model):
    """One row per employee per day that has activity (or a manual HR entry). Days without a row are derived (absent / holiday / week-off)."""

    WORKING, PRESENT, HALF_DAY, SHORT, ABSENT = "WORKING", "PRESENT", "HALF_DAY", "SHORT", "ABSENT"
    STATUSES = [(WORKING, "Working"), (PRESENT, "Present"), (HALF_DAY, "Half day"), (SHORT, "Short hours"), (ABSENT, "Absent")]

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="attendance_days")
    date = models.DateField(db_index=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=WORKING)
    worked_seconds = models.PositiveIntegerField(default=0)  # closed sessions only; the live session is added on screen
    first_in = models.DateTimeField(null=True, blank=True)
    last_out = models.DateTimeField(null=True, blank=True)
    lunch_seconds = models.PositiveIntegerField(default=0)
    lunch_auto = models.BooleanField(default=False, help_text="Lunch was deducted automatically (no lunch break recorded).")
    on_duty = models.BooleanField(default=False, help_text="Checked in as 'On duty' (working away from the office).")
    work_mode = models.CharField(max_length=3, default="WFO", help_text="WFO or WFH on this day (decides whether GPS / geofence applied).")
    duty_note = models.CharField(max_length=200, blank=True)
    is_late = models.BooleanField(default=False)
    late_minutes = models.PositiveIntegerField(default=0)
    is_manual = models.BooleanField(default=False, help_text="Status set by HR; hours no longer change it.")
    edited_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    edit_reason = models.CharField(max_length=255, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "user"]
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="uniq_attendance_user_date")]

    def __str__(self):
        return f"{self.user} {self.date} {self.status}"


class AttendanceSession(models.Model):
    WORK, LUNCH = "WORK", "LUNCH"
    KINDS = [(WORK, "Work"), (LUNCH, "Lunch break")]

    attendance = models.ForeignKey(Attendance, on_delete=models.CASCADE, related_name="sessions")
    kind = models.CharField(max_length=5, choices=KINDS, default=WORK)
    check_in = models.DateTimeField()
    check_out = models.DateTimeField(null=True, blank=True)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    accuracy_m = models.FloatField(null=True, blank=True)
    distance_m = models.FloatField(null=True, blank=True)
    in_office = models.BooleanField(null=True, blank=True)
    out_lat = models.FloatField(null=True, blank=True)
    out_lng = models.FloatField(null=True, blank=True)
    out_distance_m = models.FloatField(null=True, blank=True)
    out_in_office = models.BooleanField(null=True, blank=True)
    auto_closed = models.BooleanField(default=False, help_text="Employee forgot to check out; closed automatically at the end of the working day.")

    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["check_in"]
        constraints = [models.UniqueConstraint(fields=["attendance"], condition=Q(check_out__isnull=True), name="one_open_session_per_day")]

    @property
    def seconds(self):
        end = self.check_out or timezone.now()
        return max(int((end - self.check_in).total_seconds()), 0)


# ------------------------------------------------------------------------------ requests
class Request(models.Model):
    LEAVE, PERMISSION, COMP_LEAVE, COMP_PERMISSION, REGULARIZE, WFH = "LEAVE", "PERMISSION", "COMP_LEAVE", "COMP_PERMISSION", "REGULARIZE", "WFH"
    KINDS = [(LEAVE, "Leave"), (PERMISSION, "Permission"), (COMP_LEAVE, "Compensatory leave"), (COMP_PERMISSION, "Compensatory permission"),
             (REGULARIZE, "Attendance correction"), (WFH, "Work from home")]
    LEAVE_KINDS = (LEAVE, COMP_LEAVE)
    PERMISSION_KINDS = (PERMISSION, COMP_PERMISSION)
    PENDING, APPROVED, REJECTED, CANCELLED = "PENDING", "APPROVED", "REJECTED", "CANCELLED"
    STATUSES = [(PENDING, "Pending"), (APPROVED, "Approved"), (REJECTED, "Rejected"), (CANCELLED, "Cancelled")]
    FULL, FIRST_HALF, SECOND_HALF = "FULL", "FIRST_HALF", "SECOND_HALF"
    PARTS = [(FULL, "Full day(s)"), (FIRST_HALF, "First half"), (SECOND_HALF, "Second half")]
    CASUAL, SICK = "CASUAL", "SICK"
    LEAVE_TYPES = [(CASUAL, "Casual leave"), (SICK, "Sick leave")]
    # Sick leave policy: at most this many sick-leave days per calendar month, and never on these weekdays (0 = Monday).
    SICK_MONTHLY_LIMIT_DAYS = Decimal("1")
    SICK_BLOCKED_WEEKDAYS = (0, 4, 5)  # Monday, Friday, Saturday

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="hr_requests")
    kind = models.CharField(max_length=16, choices=KINDS, db_index=True)
    leave_type = models.CharField(max_length=6, choices=LEAVE_TYPES, blank=True, default="", db_index=True, help_text="Sick or casual - set on ordinary leave requests only.")
    from_date = models.DateField(db_index=True)
    to_date = models.DateField(db_index=True)
    day_part = models.CharField(max_length=12, choices=PARTS, default=FULL)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal("0.0"))  # working days (leave kinds)
    hours = models.DecimalField(max_digits=6, decimal_places=4, default=ZERO)  # permission kinds (exact to the minute)
    reason = models.TextField()
    compensate_on = models.DateField(null=True, blank=True, help_text="The day the person worked / will work extra to make up for this request.")
    compensation_note = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.type_label} {self.from_date} ({self.user})"

    @property
    def type_label(self):
        """'Sick leave' / 'Casual leave' for ordinary leave, otherwise the request kind ('Permission', 'Compensatory leave', ...)."""
        if self.kind == self.LEAVE and self.leave_type:
            return self.get_leave_type_display()
        return self.get_kind_display()

    @property
    def is_leave_kind(self):
        return self.kind in self.LEAVE_KINDS

    @property
    def is_compensatory(self):
        return self.kind in (self.COMP_LEAVE, self.COMP_PERMISSION)

    def summary(self):
        if self.kind == self.WFH:
            return f"{self.from_date:%d %b}" if self.from_date == self.to_date else f"{self.from_date:%d %b} - {self.to_date:%d %b %Y}"
        if self.is_leave_kind:
            span = f"{self.from_date:%d %b}" if self.from_date == self.to_date else f"{self.from_date:%d %b} - {self.to_date:%d %b %Y}"
            part = "" if self.day_part == self.FULL else f" ({self.get_day_part_display().lower()})"
            return f"{span}{part} · {self.days:g} day(s)"
        # Times / hours can be empty on older or differently-filed requests: never let a missing value crash a page.
        t = lambda v: f"{v:%I:%M %p}" if v else "-"  # noqa: E731
        day = f"{self.from_date:%d %b %Y}" if self.from_date else "-"
        if self.kind == self.REGULARIZE:
            return f"{day} · in {t(self.start_time)} / out {t(self.end_time)}"
        if not (self.start_time or self.end_time):
            return day if not self.hours else f"{day} · {fmt_hm(self.hours)}"
        hrs = f" · {fmt_hm(self.hours)}" if self.hours else ""
        return f"{day} · {t(self.start_time)}-{t(self.end_time)}{hrs}"


class RequestStep(models.Model):
    REPORTING, HR, MANAGER, FOUNDER = "REPORTING", "HR", "MANAGER", "FOUNDER"
    STAGES = [(REPORTING, "Reporting person"), (HR, "HR"), (MANAGER, "Manager"), (FOUNDER, "Founder")]
    WAITING, APPROVED, REJECTED, SKIPPED = "PENDING", "APPROVED", "REJECTED", "SKIPPED"
    STATUSES = [(WAITING, "Pending"), (APPROVED, "Approved"), (REJECTED, "Rejected"), (SKIPPED, "Skipped")]

    request = models.ForeignKey(Request, on_delete=models.CASCADE, related_name="steps")
    order = models.PositiveSmallIntegerField()  # steps with the same order run in parallel (HR + Manager)
    stage = models.CharField(max_length=10, choices=STAGES)
    approver = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # set only for the reporting person
    status = models.CharField(max_length=10, choices=STATUSES, default=WAITING, db_index=True)
    acted_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    acted_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.request_id}:{self.stage}:{self.status}"


# ------------------------------------------------------------------------------ payroll
class SalaryStructure(models.Model):
    user = models.OneToOneField(USER, on_delete=models.CASCADE, related_name="salary")
    basic = models.DecimalField("Basic (monthly)", max_digits=10, decimal_places=2, default=ZERO)
    hra = models.DecimalField("HRA (monthly)", max_digits=10, decimal_places=2, default=ZERO)
    allowances = models.DecimalField("Other allowances (monthly)", max_digits=10, decimal_places=2, default=ZERO)
    pf_deduction = models.DecimalField("PF deduction (monthly)", max_digits=10, decimal_places=2, default=ZERO)
    tax_deduction = models.DecimalField("Tax / TDS (monthly)", max_digits=10, decimal_places=2, default=ZERO)
    other_deduction = models.DecimalField("Other deductions (monthly)", max_digits=10, decimal_places=2, default=ZERO)
    effective_from = models.DateField(default=today)
    updated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def gross(self):
        return self.basic + self.hra + self.allowances

    @property
    def fixed_deductions(self):
        return self.pf_deduction + self.tax_deduction + self.other_deduction

    def __str__(self):
        return f"Salary of {self.user}"


class Payslip(models.Model):
    DRAFT, FINAL = "DRAFT", "FINAL"
    STATUSES = [(DRAFT, "Draft"), (FINAL, "Finalised")]

    user = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="payslips")
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    days_in_month = models.PositiveSmallIntegerField()
    present_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal("0.0"))
    paid_leave_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal("0.0"))
    lop_days = models.DecimalField("Loss-of-pay days", max_digits=5, decimal_places=1, default=Decimal("0.0"))
    paid_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal("0.0"))
    basic = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    hra = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    allowances = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    gross = models.DecimalField("Earned gross", max_digits=10, decimal_places=2, default=ZERO)
    incentive = models.DecimalField("Sales incentive", max_digits=10, decimal_places=2, default=ZERO)
    incentive_note = models.CharField(max_length=255, blank=True)
    pf_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    tax_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    other_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    net = models.DecimalField("Net pay", max_digits=10, decimal_places=2, default=ZERO)
    status = models.CharField(max_length=6, choices=STATUSES, default=DRAFT, db_index=True)
    generated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    generated_at = models.DateTimeField(default=timezone.now)
    finalized_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    finalized_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-year", "-month", "user"]
        constraints = [models.UniqueConstraint(fields=["user", "year", "month"], name="uniq_payslip_user_month")]

    @property
    def total_deductions(self):
        return self.pf_deduction + self.tax_deduction + self.other_deduction

    def __str__(self):
        return f"Payslip {self.user} {self.year}-{self.month:02d}"


def onduty_upload_to(instance, filename):
    return f"onduty/{timezone.now():%Y/%m}/{filename}"


class OnDutyRequest(models.Model):
    """An employee who normally works from the office asks to work outside it (client visit, field work). Approved by the reporting person,
    a Manager or the Founder (any one of them). HR is told for monitoring only."""

    PENDING, APPROVED, REJECTED, CANCELLED = "PENDING", "APPROVED", "REJECTED", "CANCELLED"
    STATUSES = [(PENDING, "Pending"), (APPROVED, "Approved"), (REJECTED, "Rejected"), (CANCELLED, "Cancelled")]
    FULL, FIRST_HALF, SECOND_HALF, HOURS = "FULL", "FIRST_HALF", "SECOND_HALF", "HOURS"
    DURATIONS = [(FULL, "Full day(s)"), (FIRST_HALF, "First half"), (SECOND_HALF, "Second half"), (HOURS, "Specific hours")]

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="onduty_requests")
    from_date = models.DateField(db_index=True)
    to_date = models.DateField(db_index=True)
    duration = models.CharField(max_length=12, choices=DURATIONS, default=FULL)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    reason = models.TextField()
    location = models.CharField("Work location / visit details", max_length=250)
    document = models.FileField(storage=private_storage, upload_to=onduty_upload_to, max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING, db_index=True)
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "status", "from_date"])]

    def __str__(self):
        return f"On duty {self.from_date} ({self.user})"

    def summary(self):
        span = f"{self.from_date:%d %b}" if self.from_date == self.to_date else f"{self.from_date:%d %b} - {self.to_date:%d %b %Y}"
        if self.duration == self.HOURS and self.start_time and self.end_time:
            return f"{span} · {self.start_time:%I:%M %p}-{self.end_time:%I:%M %p}"
        return f"{span} · {self.get_duration_display()}"


class LunchAlert(models.Model):
    """History of lunch alerts; the unique key stops the same alert being sent twice for the same day."""

    WARN, EXCEEDED = "WARN", "EXCEEDED"
    KINDS = [(WARN, "Warning (nearly used up)"), (EXCEEDED, "Allowance exceeded")]
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="lunch_alerts")
    date = models.DateField(db_index=True)
    kind = models.CharField(max_length=8, choices=KINDS)
    used_seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["user", "date", "kind"], name="uniq_lunch_alert_user_day_kind")]


class Presence(models.Model):
    """What a person tells the team: Active / Away / Busy / Do not disturb (plus whether they are checked in, from attendance)."""

    ACTIVE, AWAY, BUSY, DND, IN_MEETING = "ACTIVE", "AWAY", "BUSY", "DND", "IN_MEETING"
    STATUSES = [(ACTIVE, "Available"), (BUSY, "Busy"), (IN_MEETING, "In meeting"), (AWAY, "Away"), (DND, "Do not disturb")]

    user = models.OneToOneField(USER, on_delete=models.CASCADE, related_name="presence")
    status = models.CharField(max_length=10, choices=STATUSES, default=ACTIVE)
    note = models.CharField(max_length=100, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(null=True, blank=True)


class ProductivityReport(models.Model):
    """The end-of-day "Daily productivity sheet" every non-sales, non-marketing staff member e-mails to their reporting person."""

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="productivity_reports")
    date = models.DateField(default=today, db_index=True)
    tasks_planned = models.TextField("Tasks planned", help_text="One task per line.")
    tasks_completed = models.TextField("Tasks completed", help_text="One task per line.")
    blockers = models.TextField("Blockers", blank=True, default="None", help_text="One per line. Leave 'None' if there are no blockers.")
    hours_worked = models.DecimalField("Hours worked", max_digits=4, decimal_places=1, default=Decimal("8.0"))
    tomorrow_plan = models.TextField("Tomorrow's plan", help_text="One task per line.")
    created_at = models.DateTimeField(default=timezone.now)
    to_ids = models.JSONField(default=list, blank=True)  # who the sheet was e-mailed To (must reply) ...
    cc_ids = models.JSONField(default=list, blank=True)  # ... and who was copied (may reply)
    message_id = models.CharField(max_length=200, blank=True)  # Message-ID of the e-mail, so replies thread under it in a mail client

    class Meta:
        ordering = ["-date", "user"]
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="uniq_productivity_report")]

    def __str__(self):
        return f"{self.user} {self.date}"

    def ensure_recipients(self):
        """Sheets filed before the To / CC lists were stored get them worked out now (same rule as when mailing) and saved."""
        if not self.to_ids and not self.cc_ids:
            from .productivity import recipients

            to, cc = recipients(self.user)
            if to or cc:
                self.to_ids, self.cc_ids = [u.pk for u in to], [u.pk for u in cc]
                self.save(update_fields=["to_ids", "cc_ids"])
        return self

    def awaiting_reply(self):
        """True while none of the To people has replied yet (their reply is compulsory)."""
        return bool(self.to_ids) and not self.replies.filter(user_id__in=self.to_ids).exists()


class ProductivityReply(models.Model):
    """A reply to a daily sheet. It is also e-mailed (threaded under the original sheet)."""

    report = models.ForeignKey(ProductivityReport, on_delete=models.CASCADE, related_name="replies")
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="productivity_replies")
    message = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]


class InterviewCandidate(models.Model):
    """HR's interview coordination: a candidate, when/who interviews them and where they stand."""
    SCHEDULED, PENDING, SELECTED, REJECTED, ON_HOLD = "SCHEDULED", "PENDING", "SELECTED", "REJECTED", "ON_HOLD"
    STATUSES = [(SCHEDULED, "Scheduled"), (PENDING, "Pending"), (SELECTED, "Selected"), (REJECTED, "Rejected"), (ON_HOLD, "On hold")]
    ONLINE, IN_PERSON = "ONLINE", "IN_PERSON"
    MODES = [(IN_PERSON, "In person"), (ONLINE, "Online")]

    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    position = models.CharField("Position applied for", max_length=120)
    interview_at = models.DateTimeField("Interview date & time", null=True, blank=True)
    mode = models.CharField(max_length=10, choices=MODES, default=IN_PERSON)
    meeting_link = models.URLField(blank=True)
    interviewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="interviews_taken")
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING, db_index=True)
    feedback = models.TextField("Feedback / notes", blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    status_changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status_changed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} - {self.position}"

    @property
    def is_today(self):
        return bool(self.interview_at and timezone.localtime(self.interview_at).date() == today())