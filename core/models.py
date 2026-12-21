import uuid
from decimal import Decimal

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from .utils import parse_int_list

# Private storage: NOT served by the web server; downloads go through permission-checked views.
private_storage = FileSystemStorage(location=str(settings.PRIVATE_MEDIA_ROOT), base_url=None)


class ImmutableRecordError(Exception):
    """Raised when code tries to edit or delete an append-only record."""


class ImmutableQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ImmutableRecordError("This record type is immutable.")

    def delete(self):
        raise ImmutableRecordError("This record type is immutable.")


class ImmutableModel(models.Model):
    """Append-only base: rows can be inserted but never edited or deleted."""

    objects = ImmutableQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableRecordError(f"{self.__class__.__name__} records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError(f"{self.__class__.__name__} records cannot be deleted.")


class Sequence(models.Model):
    """Concurrency-safe counters (student ids, invoice numbers, ledger ids...)."""

    name = models.CharField(max_length=40)
    scope = models.CharField(max_length=20, blank=True)
    last_value = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["name", "scope"], name="uniq_sequence_name_scope")]

    @classmethod
    def next(cls, name, scope=""):
        for attempt in range(5):
            try:
                with transaction.atomic():
                    obj = cls.objects.select_for_update().filter(name=name, scope=scope).first()
                    if obj is None:
                        obj = cls.objects.create(name=name, scope=scope, last_value=0)
                    obj.last_value += 1
                    obj.save(update_fields=["last_value"])
                    return obj.last_value
            except IntegrityError:
                if attempt == 4:
                    raise
        raise RuntimeError("unreachable")


class OrganizationSettings(models.Model):
    """Singleton holding every configurable business rule."""

    # Organisation
    org_name = models.CharField(max_length=150, default="Errors2Experts IT Training & IT Services")
    address = models.TextField(blank=True, default="Dindigul, Tamil Nadu, India")
    phone = models.CharField(max_length=30, blank=True, default="9363342646")
    official_email = models.EmailField(default="errors2experts.official@gmail.com")
    admin_email = models.EmailField(
        default="errors2experts.official@gmail.com",
        help_text="Receives organisation copies of invoices/receipts, EMI reminders and the monthly data archive.",
    )
    tech_admin_email = models.EmailField(blank=True, help_text="Receives system error notifications.")
    website = models.CharField(max_length=150, blank=True, default="errors2experts.pythonanywhere.com")
    registration_note = models.CharField(
        max_length=200, blank=True, help_text="Optional registration line printed on documents (e.g. MSME/Udyam number)."
    )
    signatory_name = models.CharField(max_length=100, blank=True, default="Authorized Signatory")
    signatory_title = models.CharField(max_length=100, blank=True, default="Errors2Experts")

    # Payment & tax (nothing is assumed: tax is OFF until the Founder configures it)
    tax_enabled = models.BooleanField(default=False, help_text="Turn on only if tax legally applies to your invoices.")
    tax_label = models.CharField(max_length=20, default="GST")
    tax_registration_number = models.CharField(max_length=40, blank=True, help_text="Printed only when tax is enabled.")
    default_tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    invoice_prefix = models.CharField(max_length=10, default="E2E")
    invoice_terms = models.TextField(
        default="1. Fees are payable as per the agreed schedule.\n"
        "2. Refunds, if any, are subject to management approval.\n"
        "3. This is a computer-generated document.",
    )
    max_discount_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("10.00"),
        help_text="Discounts above this % of the course fee need explicit Founder authorization.",
    )
    require_receipt_confirmation = models.BooleanField(
        default=False,
        help_text="If on, the Founder cannot approve an admission with an initial payment unless actual receipt is confirmed.",
    )

    # EMI reminders (comma separated day offsets)
    reminder_days_before = models.CharField(max_length=60, default="3,1,0", help_text="Days before due date, e.g. 3,1,0 (0 = on due date).")
    overdue_reminder_days_after = models.CharField(max_length=60, default="1,3,7", help_text="Days after due date, e.g. 1,3,7.")
    remind_during_verification = models.BooleanField(default=False, help_text="Send reminders while a reported payment awaits verification.")

    # Targets / archive / expense policy
    target_warning_days = models.PositiveSmallIntegerField(default=5, help_text="Send a warning email this many days before a target period ends if it is not yet achieved.")
    monthly_archive_enabled = models.BooleanField(default=True)
    expense_manager_required = models.BooleanField(default=True)
    expense_founder_required = models.BooleanField(default=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Organization settings"
        verbose_name_plural = "Organization settings"

    def __str__(self):
        return self.org_name

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def reminder_before_list(self):
        return sorted(set(parse_int_list(self.reminder_days_before, [3, 1, 0])), reverse=True)

    @property
    def reminder_after_list(self):
        return sorted(set(parse_int_list(self.overdue_reminder_days_after, [1, 3, 7])))


class AuditLog(ImmutableModel):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    actor_label = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=60, db_index=True)
    object_type = models.CharField(max_length=60, blank=True)
    object_id = models.CharField(max_length=60, blank=True)
    previous_values = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    new_values = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    comment = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-timestamp", "-id"]
        indexes = [models.Index(fields=["object_type", "object_id"])]

    def __str__(self):
        return f"{self.timestamp:%Y-%m-%d %I:%M %p} {self.action} {self.object_type}#{self.object_id}"


class ApprovalRecord(ImmutableModel):
    """Immutable history of every approval/verification decision."""

    object_type = models.CharField(max_length=30, db_index=True)  # admission | expense | payment | refund | invoice
    object_id = models.PositiveIntegerField()
    object_label = models.CharField(max_length=100, blank=True)
    stage = models.CharField(max_length=20)  # BDE, HEAD, MANAGER, FOUNDER, FINANCE
    action = models.CharField(max_length=20)  # SUBMIT, APPROVE, REJECT, CORRECTION, VERIFY, CANCEL...
    from_status = models.CharField(max_length=30, blank=True)
    to_status = models.CharField(max_length=30, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    actor_label = models.CharField(max_length=150, blank=True)
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["object_type", "object_id"])]


def document_upload_to(instance, filename):
    return f"documents/{timezone.now():%Y/%m}/{filename}"


class UploadedDocument(models.Model):
    PAYMENT_PROOF = "PAYMENT_PROOF"
    EXPENSE_RECEIPT = "EXPENSE_RECEIPT"
    REFUND_EVIDENCE = "REFUND_EVIDENCE"
    PROFILE_PHOTO = "PROFILE_PHOTO"
    OTHER = "OTHER"
    KINDS = [(PAYMENT_PROOF, "Payment proof"), (EXPENSE_RECEIPT, "Expense receipt"), (REFUND_EVIDENCE, "Refund evidence"), (PROFILE_PHOTO, "Profile photo"), (OTHER, "Other")]

    file = models.FileField(storage=private_storage, upload_to=document_upload_to, max_length=255)
    original_name = models.CharField(max_length=200)
    content_type = models.CharField(max_length=60)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64, db_index=True)
    kind = models.CharField(max_length=20, choices=KINDS, default=OTHER)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.original_name


class EmailLog(models.Model):
    QUEUED, SENDING, SENT, DELIVERED, FAILED = "QUEUED", "SENDING", "SENT", "DELIVERED", "FAILED"
    STATUSES = [
        (QUEUED, "Queued"),
        (SENDING, "Sending"),
        (SENT, "Sent to mail server"),
        (DELIVERED, "Delivered (provider confirmed)"),
        (FAILED, "Failed"),
    ]

    recipient = models.EmailField()
    cc = models.TextField(blank=True, default="", help_text="Comma separated addresses copied on the mail.")
    headers = models.JSONField(default=dict, blank=True)  # extra mail headers: Message-ID / In-Reply-To / References / Reply-To (threading)
    email_type = models.CharField(max_length=40, db_index=True)
    related_type = models.CharField(max_length=30, blank=True)
    related_id = models.CharField(max_length=30, blank=True)
    related_label = models.CharField(max_length=100, blank=True)
    subject = models.CharField(max_length=255)
    body_text = models.TextField(blank=True)
    body_html = models.TextField(blank=True)
    attachments = models.JSONField(default=list, blank=True)  # [{"path": ..., "name": ...}] in private storage
    status = models.CharField(max_length=10, choices=STATUSES, default=QUEUED, db_index=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error_details = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.email_type} -> {self.recipient} [{self.status}]"


class Notification(models.Model):
    """In-app notification centre entry (every role). Email copies are queued separately by core.notifications.notify()."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    title = models.CharField(max_length=160)
    message = models.CharField(max_length=400, blank=True)
    url = models.CharField(max_length=300, blank=True)
    kind = models.CharField(max_length=30, default="INFO", db_index=True)  # TASK, LEAD, APPROVAL, MARKETING, HR, ...
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "read_at"])]

    def __str__(self):
        return f"{self.user_id}: {self.title}"

    @property
    def is_read(self):
        return self.read_at is not None


class ChangeRequest(models.Model):
    """A configuration change made by a Manager. It is stored here, NOT applied, until the Founder approves it (then it is applied exactly as submitted)."""

    PENDING, APPROVED, REJECTED, FAILED = "PENDING", "APPROVED", "REJECTED", "FAILED"
    STATUSES = [(PENDING, "Waiting for Founder"), (APPROVED, "Approved and applied"), (REJECTED, "Rejected"), (FAILED, "Approved but could not be applied")]
    CREATE, UPDATE, DELETE, OTHER = "CREATE", "UPDATE", "DELETE", "OTHER"

    key = models.CharField(max_length=40)
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True)
    action = models.CharField(max_length=8, default=OTHER)
    target_model = models.CharField(max_length=80, blank=True)
    target_id = models.PositiveIntegerField(null=True, blank=True)
    data = models.JSONField(default=dict, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING, db_index=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)
    result = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class PushSubscription(models.Model):
    """One browser / phone that agreed to receive push notifications (works with the site closed). Created from the bell menu."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.CharField(max_length=600, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    user_agent = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.user_id}: {self.endpoint[:40]}"