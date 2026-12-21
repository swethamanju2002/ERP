from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from core.models import ImmutableModel, UploadedDocument
from core.utils import today

METHODS = [("CASH", "Cash"), ("BANK_TRANSFER", "Bank transfer"), ("UPI", "UPI"), ("CARD", "Card"), ("CHEQUE", "Cheque"), ("ONLINE", "Online gateway")]


class Payment(models.Model):
    """A reported/verified payment. Only VERIFIED payments count as money received."""

    REPORTED, VERIFIED, REJECTED, REVERSED = "REPORTED", "VERIFIED", "REJECTED", "REVERSED"
    STATUSES = [(REPORTED, "Reported - awaiting verification"), (VERIFIED, "Verified"), (REJECTED, "Rejected"), (REVERSED, "Reversed")]

    admission = models.ForeignKey("admissions.Admission", on_delete=models.PROTECT, related_name="payments")
    installment = models.ForeignKey("emi.EMIInstallment", null=True, blank=True, on_delete=models.PROTECT, related_name="payments")
    is_initial = models.BooleanField(default=False)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField(max_length=15, choices=METHODS)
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
        ordering = ["-reported_at"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
            # Duplicate prevention: the same method+reference cannot be live twice.
            models.UniqueConstraint(
                fields=["method", "reference"],
                condition=~Q(reference="") & Q(status__in=["REPORTED", "VERIFIED"]),
                name="uniq_live_payment_reference",
            ),
        ]

    def __str__(self):
        return f"Payment {self.pk} {self.amount} [{self.status}]"


class LedgerEntry(ImmutableModel):
    """Append-only financial ledger. Corrections are made with reversal entries, never edits."""

    FEE, EMI, OTHER_INCOME, EXPENSE, REFUND, REVERSAL, ADJUSTMENT = "FEE", "EMI", "OTHER_INCOME", "EXPENSE", "REFUND", "REVERSAL", "ADJUSTMENT"
    TYPES = [
        (FEE, "Course fee collection"), (EMI, "EMI collection"), (OTHER_INCOME, "Other income"),
        (EXPENSE, "Paid expense"), (REFUND, "Refund"), (REVERSAL, "Payment reversal"), (ADJUSTMENT, "Authorized adjustment"),
    ]
    INCOME_TYPES = (FEE, EMI, OTHER_INCOME)
    IN, OUT = "IN", "OUT"

    txn_id = models.CharField("Transaction ID", max_length=20, unique=True)
    txn_date = models.DateField(default=today, db_index=True)
    entry_type = models.CharField(max_length=15, choices=TYPES, db_index=True)
    direction = models.CharField(max_length=3, choices=[(IN, "Inflow"), (OUT, "Outflow")], db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    admission = models.ForeignKey("admissions.Admission", null=True, blank=True, on_delete=models.PROTECT, related_name="ledger_entries")
    expense = models.OneToOneField("finance.Expense", null=True, blank=True, on_delete=models.PROTECT, related_name="ledger_entry")
    payment = models.OneToOneField(Payment, null=True, blank=True, on_delete=models.PROTECT, related_name="ledger_entry")
    refund = models.OneToOneField("finance.Refund", null=True, blank=True, on_delete=models.PROTECT, related_name="ledger_entry")
    reverses = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by")
    method = models.CharField(max_length=15, blank=True)
    reference = models.CharField(max_length=80, blank=True)
    verification_status = models.CharField(max_length=15, default="VERIFIED")
    approval_status = models.CharField(max_length=15, default="APPROVED")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    document = models.ForeignKey(UploadedDocument, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-txn_date", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="ledger_amount_positive"),
            models.CheckConstraint(
                condition=Q(admission__isnull=False) | Q(expense__isnull=False) | Q(payment__isnull=False) | ~Q(notes=""),
                name="ledger_has_traceable_source",
            ),
        ]
        indexes = [models.Index(fields=["entry_type", "txn_date"])]

    def __str__(self):
        return f"{self.txn_id} {self.direction} {self.amount}"


class Refund(models.Model):
    REQUESTED, APPROVED, REJECTED = "REQUESTED", "APPROVED", "REJECTED"
    STATUSES = [(REQUESTED, "Requested"), (APPROVED, "Approved & paid out"), (REJECTED, "Rejected")]

    admission = models.ForeignKey("admissions.Admission", on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.TextField()
    method = models.CharField(max_length=15, choices=METHODS, default="BANK_TRANSFER")
    reference = models.CharField(max_length=80, blank=True)
    evidence = models.ForeignKey(UploadedDocument, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=STATUSES, default=REQUESTED, db_index=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="refund_amount_positive")]

    def __str__(self):
        return f"Refund {self.pk} {self.amount}"


class ExpenseCategory(models.Model):
    name = models.CharField(max_length=80, unique=True)
    monthly_budget = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "expense categories"

    def __str__(self):
        return self.name


class Expense(models.Model):
    SUBMITTED, MANAGER_APPROVED, APPROVED, REJECTED = "SUBMITTED", "MANAGER_APPROVED", "APPROVED", "REJECTED"
    STATUSES = [(SUBMITTED, "Submitted - manager review"), (MANAGER_APPROVED, "Manager approved - founder review"), (APPROVED, "Approved"), (REJECTED, "Rejected")]
    UNPAID, PAID = "UNPAID", "PAID"
    TRAINING, SERVICES = "TRAINING", "SERVICES"
    BUSINESSES = [(TRAINING, "IT Training"), (SERVICES, "IT Services")]

    business = models.CharField("Expense for", max_length=10, choices=BUSINESSES, default=TRAINING, db_index=True,
                                help_text="The amount is deducted from this business's figures (IT Training or IT Services).")
    expense_id = models.CharField(max_length=20, unique=True, blank=True)
    expense_date = models.DateField(default=today, db_index=True)
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT, related_name="expenses")
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField("Payment method", max_length=15, choices=METHODS, default="BANK_TRANSFER")
    paid_by = models.CharField(max_length=100, blank=True)
    vendor = models.CharField("Vendor / payee", max_length=120, blank=True)
    reference = models.CharField(max_length=80, blank=True)
    receipt = models.ForeignKey(UploadedDocument, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reimbursable = models.BooleanField(default=False)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="submitted_expenses")
    status = models.CharField(max_length=20, choices=STATUSES, default=SUBMITTED, db_index=True)
    manager_reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approval_date = models.DateTimeField(null=True, blank=True)
    payment_status = models.CharField(max_length=6, choices=[(UNPAID, "Unpaid"), (PAID, "Paid")], default=UNPAID)
    paid_on = models.DateField(null=True, blank=True)
    paid_marked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-expense_date", "-id"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="expense_amount_positive")]

    def __str__(self):
        return f"{self.expense_id} {self.description}"

    def save(self, *args, **kwargs):
        if not self.expense_id:
            from core.models import Sequence

            self.expense_id = f"EXP-{Sequence.next('expense'):06d}"
        super().save(*args, **kwargs)