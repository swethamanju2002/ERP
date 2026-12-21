from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.utils import D, today


class EMIPlan(models.Model):
    ACTIVE, COMPLETED, CANCELLED = "ACTIVE", "COMPLETED", "CANCELLED"
    STATUSES = [(ACTIVE, "Active"), (COMPLETED, "Completed"), (CANCELLED, "Cancelled")]

    admission = models.OneToOneField("admissions.Admission", on_delete=models.PROTECT, related_name="emi_plan")
    total_fee = models.DecimalField(max_digits=10, decimal_places=2)
    initial_payment = models.DecimalField(max_digits=10, decimal_places=2)
    total_emi_amount = models.DecimalField(max_digits=10, decimal_places=2)
    installments_count = models.PositiveSmallIntegerField()
    frequency = models.CharField(max_length=10, default="MONTHLY")
    first_due_date = models.DateField()
    final_due_date = models.DateField()
    rounding_adjustment = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"),
                                              help_text="Rounding remainder added to the final installment (transparent, never discarded).")
    status = models.CharField(max_length=10, choices=STATUSES, default=ACTIVE, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(total_emi_amount__gt=0), name="emi_total_positive"),
            models.CheckConstraint(condition=Q(installments_count__gte=1), name="emi_count_positive"),
        ]

    def __str__(self):
        return f"EMI-{self.pk:05d}"

    @property
    def plan_code(self):
        return f"EMI-{self.pk:05d}"

    def total_paid(self):
        return sum((i.amount_paid for i in self.installments.all()), Decimal("0.00"))

    def total_outstanding(self):
        return self.total_emi_amount - self.total_paid()


class EMIInstallment(models.Model):
    UPCOMING, DUE_TODAY, PARTIAL, PAID, OVERDUE, VERIFICATION_PENDING = (
        "UPCOMING", "DUE_TODAY", "PARTIAL", "PAID", "OVERDUE", "VERIFICATION_PENDING")
    STATUSES = [
        (UPCOMING, "Upcoming"), (DUE_TODAY, "Due Today"), (PARTIAL, "Partially Paid"),
        (PAID, "Paid"), (OVERDUE, "Overdue"), (VERIFICATION_PENDING, "Verification Pending"),
    ]

    plan = models.ForeignKey(EMIPlan, on_delete=models.CASCADE, related_name="installments")
    number = models.PositiveSmallIntegerField()
    due_date = models.DateField(db_index=True)
    amount_due = models.DecimalField(max_digits=10, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))  # VERIFIED money only
    status = models.CharField(max_length=22, choices=STATUSES, default=UPCOMING, db_index=True)
    paid_date = models.DateField(null=True, blank=True)
    last_payment_reference = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["plan", "number"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "number"], name="uniq_installment_number_per_plan"),
            models.CheckConstraint(condition=Q(amount_due__gt=0), name="installment_due_positive"),
            models.CheckConstraint(condition=Q(amount_paid__gte=0) & Q(amount_paid__lte=models.F("amount_due")), name="installment_paid_within_due"),
        ]

    def __str__(self):
        return f"{self.plan.plan_code} #{self.number}"

    @property
    def outstanding(self):
        return D(self.amount_due) - D(self.amount_paid)

    def compute_status(self, on=None):
        """Single source of truth for installment status (priority order documented in README)."""
        on = on or today()
        if self.outstanding <= 0:
            return self.PAID
        if self.pk and self.payments.filter(status="REPORTED").exists():
            return self.VERIFICATION_PENDING
        if self.due_date < on:
            return self.OVERDUE
        if self.due_date == on:
            return self.DUE_TODAY
        if D(self.amount_paid) > 0:
            return self.PARTIAL
        return self.UPCOMING

    def refresh(self, on=None, save=True):
        new = self.compute_status(on)
        changed = new != self.status
        self.status = new
        if save and changed:
            self.save(update_fields=["status"])
        return new


class ReminderLog(models.Model):
    SENT, SUPPRESSED, FAILED = "SENT", "SUPPRESSED", "FAILED"
    installment = models.ForeignKey(EMIInstallment, on_delete=models.CASCADE, related_name="reminders")
    reminder_key = models.CharField(max_length=20)  # e.g. B3 (3 days before), D0 (due day), A7 (7 days after), PAID
    scheduled_for = models.DateField()
    outcome = models.CharField(max_length=12, choices=[(SENT, "Sent"), (SUPPRESSED, "Suppressed"), (FAILED, "Failed")])
    detail = models.CharField(max_length=255, blank=True)
    amount_outstanding = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # Idempotency: one reminder per installment per key. Re-running the job can never double-send.
            models.UniqueConstraint(fields=["installment", "reminder_key"], name="uniq_reminder_per_installment_key"),
        ]
