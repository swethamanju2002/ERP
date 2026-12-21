import re
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q, Sum

from core.models import Sequence, UploadedDocument, private_storage
from core.utils import D, today


class Course(models.Model):
    code = models.CharField("Course ID", max_length=20, unique=True, blank=True)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=80, blank=True)
    standard_fee = models.DecimalField(max_digits=10, decimal_places=2)
    duration_days = models.PositiveIntegerField("Default duration (days)", default=90)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.CheckConstraint(condition=Q(standard_fee__gte=0), name="course_fee_non_negative")]

    def __str__(self):
        return f"{self.name}"

    def save(self, *args, **kwargs):
        if not self.code:
            self.code = f"CRS-{Sequence.next('course'):04d}"
        super().save(*args, **kwargs)


MOBILE_RE = re.compile(r"^[6-9]\d{9}$")


def normalize_mobile(value):
    digits = re.sub(r"[\s\-()]", "", value or "")
    if digits.startswith("+91"):
        digits = digits[3:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    return digits


def validate_mobile(value):
    if not MOBILE_RE.match(value or ""):
        raise ValidationError("Enter a valid 10-digit Indian mobile number.")


class Student(models.Model):
    student_id = models.CharField(max_length=20, unique=True, blank=True)
    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    mobile = models.CharField(max_length=15, validators=[validate_mobile])
    alt_mobile = models.CharField("Alternate mobile", max_length=15, blank=True)
    # Portal login (role STUDENT). Created by the Founder, or by a Manager with Founder approval.
    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="student_profile")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.student_id} - {self.full_name}"

    def save(self, *args, **kwargs):
        if not self.student_id:
            year = today().year
            self.student_id = f"E2E-{year}-{Sequence.next('student', str(year)):04d}"
        super().save(*args, **kwargs)


class Admission(models.Model):
    # Admission approval status (kept separate from payment status)
    DRAFT, SUBMITTED, MANAGER_REVIEW, FOUNDER_PENDING = "DRAFT", "SUBMITTED", "MANAGER_REVIEW", "FOUNDER_PENDING"
    APPROVED, REJECTED, CORRECTION, CANCELLED = "APPROVED", "REJECTED", "CORRECTION", "CANCELLED"
    STATUSES = [
        (DRAFT, "Draft"), (SUBMITTED, "Submitted"), (MANAGER_REVIEW, "Manager Review"),
        (FOUNDER_PENDING, "Founder Approval Pending"), (APPROVED, "Approved"), (REJECTED, "Rejected"),
        (CORRECTION, "Correction Required"), (CANCELLED, "Cancelled"),
    ]
    EDITABLE = (DRAFT, CORRECTION)
    OPEN_STATUSES = (DRAFT, SUBMITTED, MANAGER_REVIEW, FOUNDER_PENDING, APPROVED, CORRECTION)

    # Payment status
    UNPAID, PARTIAL, PAID, VERIFICATION_PENDING, REFUNDED = "UNPAID", "PARTIAL", "PAID", "VERIFICATION_PENDING", "REFUNDED"
    PAYMENT_STATUSES = [
        (UNPAID, "Unpaid"), (PARTIAL, "Partially Paid"), (PAID, "Paid"),
        (VERIFICATION_PENDING, "Verification Pending"), (REFUNDED, "Refunded"),
    ]

    CASH, BANK, UPI, CARD, CHEQUE, ONLINE = "CASH", "BANK_TRANSFER", "UPI", "CARD", "CHEQUE", "ONLINE"
    METHODS = [(CASH, "Cash"), (BANK, "Bank transfer"), (UPI, "UPI"), (CARD, "Card"), (CHEQUE, "Cheque"), (ONLINE, "Online gateway")]

    MONTHLY, WEEKLY = "MONTHLY", "WEEKLY"
    FREQUENCIES = [(MONTHLY, "Monthly"), (WEEKLY, "Weekly")]

    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="admissions")
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name="admissions")
    course_name = models.CharField(max_length=150, blank=True)  # snapshot: later course edits never change history
    course_category = models.CharField(max_length=80, blank=True)
    batch_name = models.CharField(max_length=80, blank=True)
    admission_date = models.DateField(default=today)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    original_fee = models.DecimalField(max_digits=10, decimal_places=2)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    final_fee = models.DecimalField(max_digits=10, decimal_places=2)
    initial_amount = models.DecimalField("Initial amount claimed as received", max_digits=10, decimal_places=2, default=Decimal("0.00"))
    payment_method = models.CharField(max_length=15, choices=METHODS, blank=True)
    payment_reference = models.CharField(max_length=80, blank=True)
    payment_date = models.DateField(null=True, blank=True)
    payment_proof = models.ForeignKey(UploadedDocument, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    bde = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="admissions")
    manager_reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    founder_approver = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    discount_authorized_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    status = models.CharField(max_length=20, choices=STATUSES, default=DRAFT, db_index=True)
    payment_status = models.CharField(max_length=22, choices=PAYMENT_STATUSES, default=UNPAID, db_index=True)

    emi_applicable = models.BooleanField(default=False)
    emi_installments = models.PositiveSmallIntegerField(default=3)
    emi_frequency = models.CharField(max_length=10, choices=FREQUENCIES, default=MONTHLY)
    emi_first_due = models.DateField(null=True, blank=True)

    notes = models.TextField("Internal notes", blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(discount_amount__gte=0), name="adm_discount_non_negative"),
            models.CheckConstraint(condition=Q(final_fee__gte=0), name="adm_final_fee_non_negative"),
            models.CheckConstraint(condition=Q(initial_amount__gte=0), name="adm_initial_non_negative"),
            models.CheckConstraint(condition=Q(initial_amount__lte=models.F("final_fee")), name="adm_initial_le_final"),
        ]
        indexes = [models.Index(fields=["status", "payment_status"]), models.Index(fields=["admission_date"])]

    def __str__(self):
        return f"{self.student.student_id} / {self.course_name or self.course.name}"

    def save(self, *args, **kwargs):
        self.final_fee = D(self.original_fee) - D(self.discount_amount)
        if self.course_id:
            self.course_name = self.course_name or self.course.name
            self.course_category = self.course_category or self.course.category
        super().save(*args, **kwargs)

    # ----- money helpers (only VERIFIED payments count as received) -----
    def verified_received(self):
        return self.payments.filter(status="VERIFIED").aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

    def refunded_total(self):
        return self.refunds.filter(status="APPROVED").aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

    def balance(self):
        return max(D(self.final_fee) - self.verified_received(), Decimal("0.00"))

    def discount_percent(self):
        if not D(self.original_fee):
            return Decimal("0")
        return (D(self.discount_amount) / D(self.original_fee) * 100).quantize(Decimal("0.01"))

    def discount_exceeds_limit(self, org=None):
        from core.models import OrganizationSettings

        org = org or OrganizationSettings.load()
        return self.discount_percent() > D(org.max_discount_percent)

    def recompute_payment_status(self, save=True):
        received = self.verified_received()
        refunded = self.refunded_total()
        pending = self.payments.filter(status="REPORTED").exists()
        if refunded > 0 and received > 0 and refunded >= received:
            status = self.REFUNDED
        elif received >= D(self.final_fee) and D(self.final_fee) > 0:
            status = self.PAID
        elif received > 0:
            status = self.PARTIAL
        elif pending:
            status = self.VERIFICATION_PENDING
        else:
            status = self.UNPAID
        if status != self.payment_status:
            self.payment_status = status
            if save:
                self.save(update_fields=["payment_status", "updated_at"])
        return status

    @property
    def is_editable(self):
        return self.status in self.EDITABLE


# ------------------------------------------------------------------------------------------------ Clients (IT Services customers)
class Client(models.Model):
    """A paying IT-services client. Approval: created by a sales person -> Manager approves; created by a Manager -> Founder approves; a Founder's own client is approved at once."""

    DRAFT, PENDING, APPROVED, REJECTED, CORRECTION, CANCELLED = "DRAFT", "PENDING", "APPROVED", "REJECTED", "CORRECTION", "CANCELLED"
    STATUSES = [(DRAFT, "Draft"), (PENDING, "Waiting for approval"), (APPROVED, "Approved"), (REJECTED, "Rejected"), (CORRECTION, "Correction required"), (CANCELLED, "Cancelled")]
    EDITABLE = (DRAFT, CORRECTION)

    COMPANY, INDIVIDUAL = "COMPANY", "INDIVIDUAL"
    KINDS = [(COMPANY, "Company / organisation"), (INDIVIDUAL, "Individual")]
    SERVICES = [("WEBSITE", "Website development"), ("WEBAPP", "Web application / software"), ("MOBILE", "Mobile app"), ("ERP", "ERP / CRM"), ("MARKETING", "Digital marketing"),
                ("HOSTING", "Cloud / hosting"), ("MAINTENANCE", "Maintenance / support"), ("CORPORATE_TRAINING", "Corporate training"), ("OTHER", "Other")]
    METHODS = [("CASH", "Cash"), ("BANK", "Bank transfer"), ("UPI", "UPI"), ("CARD", "Card"), ("CHEQUE", "Cheque"), ("ONLINE", "Online gateway")]

    client_code = models.CharField(max_length=20, unique=True, blank=True)
    kind = models.CharField(max_length=12, choices=KINDS, default=COMPANY)
    name = models.CharField("Company / client name", max_length=150)
    contact_person = models.CharField(max_length=120)
    email = models.EmailField()
    mobile = models.CharField(max_length=15, validators=[validate_mobile])
    alt_mobile = models.CharField("Alternate mobile", max_length=15, blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=80, blank=True)
    gst_number = models.CharField("GST number", max_length=15, blank=True)

    service_type = models.CharField(max_length=20, choices=SERVICES, default="WEBSITE")
    project_title = models.CharField(max_length=150)
    project_description = models.TextField(blank=True)
    project_value = models.DecimalField("Project value", max_digits=12, decimal_places=2)
    advance_amount = models.DecimalField("Advance claimed as received", max_digits=12, decimal_places=2, default=Decimal("0.00"))
    payment_method = models.CharField(max_length=10, choices=METHODS, blank=True)
    payment_reference = models.CharField(max_length=80, blank=True)
    payment_date = models.DateField(null=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    expected_end_date = models.DateField(null=True, blank=True)
    notes = models.TextField("Internal notes", blank=True)
    emi_applicable = models.BooleanField("Balance will be paid in instalments", default=False)
    emi_installments = models.PositiveSmallIntegerField("Number of instalments", default=3)
    emi_frequency = models.CharField("Frequency", max_length=10, choices=[("MONTHLY", "Monthly"), ("WEEKLY", "Weekly")], default="MONTHLY")
    emi_first_due = models.DateField("First instalment due date", null=True, blank=True)
    advance_verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    advance_verified_at = models.DateTimeField(null=True, blank=True)

    lead = models.OneToOneField("leads.Lead", null=True, blank=True, on_delete=models.SET_NULL, related_name="client")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="clients_created")
    status = models.CharField(max_length=12, choices=STATUSES, default=DRAFT, db_index=True)
    approver_role = models.CharField(max_length=10, blank=True)  # MANAGER or FOUNDER: who has to approve this submission
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(project_value__gt=0), name="client_value_positive"),
            models.CheckConstraint(condition=Q(advance_amount__gte=0) & Q(advance_amount__lte=models.F("project_value")), name="client_advance_valid"),
        ]

    def __str__(self):
        return f"{self.client_code} - {self.name}"

    def save(self, *args, **kwargs):
        if not self.client_code:
            year = today().year
            self.client_code = f"CL-{year}-{Sequence.next('client', str(year)):04d}"
        super().save(*args, **kwargs)

    @property
    def balance_after_advance(self):
        return D(self.project_value) - D(self.advance_amount)

    def verified_received(self):
        """Money actually confirmed: only VERIFIED payments count (the advance on the form is just a claim until verified)."""
        return sum((D(p.amount) for p in self.payments.all() if p.status == "VERIFIED"), D(0))

    def reported_pending(self):
        return sum((D(p.amount) for p in self.payments.all() if p.status == "REPORTED"), D(0))

    def outstanding(self):
        return max(D(self.project_value) - self.verified_received(), D(0))

    @staticmethod
    def approver_role_for(creator):
        from core import roles as R

        return R.FOUNDER if creator.role == R.MANAGER else R.MANAGER  # (a Founder's own client never waits: see client_services.submit_client)


class ClientDocument(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="documents")
    document = models.ForeignKey(UploadedDocument, on_delete=models.PROTECT, related_name="+")
    label = models.CharField(max_length=80, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class ClientInstallment(models.Model):
    """One instalment of a client's balance (created when the client is approved). Money is applied only when a payment is VERIFIED."""

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="installments")
    number = models.PositiveSmallIntegerField()
    due_date = models.DateField()
    amount_due = models.DecimalField(max_digits=12, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    paid_on = models.DateField(null=True, blank=True)  # set only when the instalment is fully paid
    paid_method = models.CharField(max_length=10, choices=Client.METHODS, blank=True)
    paid_reference = models.CharField(max_length=80, blank=True)
    marked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["client", "number"]
        constraints = [models.UniqueConstraint(fields=["client", "number"], name="client_installment_unique")]

    @property
    def outstanding(self):
        return max(D(self.amount_due) - D(self.amount_paid), D(0))

    @property
    def pending_reported(self):
        return sum((D(p.amount) for p in self.payments.all() if p.status == "REPORTED"), D(0))

    @property
    def status(self):
        if self.outstanding <= 0:
            return "PAID"
        if self.due_date < today():
            return "OVERDUE"
        return "PARTIAL" if D(self.amount_paid) > 0 else "PENDING"

    def get_status_display(self):
        return {"PAID": "Paid", "OVERDUE": "Overdue", "PARTIAL": "Partly paid", "PENDING": "Pending"}[self.status]


class ClientPayment(models.Model):
    """A reported / verified payment from a client. Only VERIFIED payments count as money received (same rule as student fees)."""

    REPORTED, VERIFIED, REJECTED, REVERSED = "REPORTED", "VERIFIED", "REJECTED", "REVERSED"
    STATUSES = [(REPORTED, "Reported - awaiting verification"), (VERIFIED, "Verified"), (REJECTED, "Rejected"), (REVERSED, "Reversed")]

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="payments")
    installment = models.ForeignKey(ClientInstallment, null=True, blank=True, on_delete=models.PROTECT, related_name="payments")
    is_advance = models.BooleanField(default=False)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField(max_length=10, choices=Client.METHODS)
    reference = models.CharField(max_length=80, blank=True)
    paid_on = models.DateField(default=today)
    proof = models.ForeignKey(UploadedDocument, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=STATUSES, default=REPORTED, db_index=True)
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reported_at = models.DateTimeField(auto_now_add=True)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    verified_at = models.DateTimeField(null=True, blank=True)
    verification_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-reported_at", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="client_payment_amount_positive"),
            models.UniqueConstraint(fields=["method", "reference"], condition=~Q(reference="") & Q(status__in=["REPORTED", "VERIFIED"]), name="uniq_live_client_payment_reference"),
        ]

    def __str__(self):
        return f"Client payment {self.pk} {self.amount} [{self.status}]"


class ClientReminderLog(models.Model):
    """One row per reminder sent, so the daily job never sends the same reminder twice."""

    installment = models.ForeignKey(ClientInstallment, on_delete=models.CASCADE, related_name="reminders")
    reminder_key = models.CharField(max_length=8)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["installment", "reminder_key"], name="client_reminder_once")]


def client_bill_upload_to(instance, filename):
    from django.utils import timezone

    return f"client_bills/{timezone.now():%Y/%m}/{filename}"


class ClientBill(models.Model):
    """Issued invoice / payment receipt for a client. Never edited after issue; the PDF is stored once."""

    INVOICE, RECEIPT = "INVOICE", "RECEIPT"
    DOC_TYPES = [(INVOICE, "Project Invoice"), (RECEIPT, "Payment Receipt")]

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="bills")
    installment = models.ForeignKey(ClientInstallment, null=True, blank=True, on_delete=models.PROTECT, related_name="receipts")
    payment = models.OneToOneField(ClientPayment, null=True, blank=True, on_delete=models.PROTECT, related_name="receipt")
    cancelled = models.BooleanField(default=False)
    cancel_reason = models.CharField(max_length=250, blank=True)
    doc_type = models.CharField(max_length=10, choices=DOC_TYPES)
    is_advance = models.BooleanField(default=False)
    number = models.CharField(max_length=40, unique=True)
    issue_date = models.DateField()
    description = models.CharField(max_length=250)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    amount_received = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    payment_method = models.CharField(max_length=30, blank=True)
    payment_reference = models.CharField(max_length=80, blank=True)
    payment_date = models.DateField(null=True, blank=True)
    pdf = models.FileField(storage=private_storage, upload_to=client_bill_upload_to, max_length=255)
    pdf_sha256 = models.CharField(max_length=64, blank=True)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.number