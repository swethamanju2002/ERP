from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.models import ImmutableRecordError, private_storage


def invoice_upload_to(instance, filename):
    return f"invoices/{timezone.now():%Y/%m}/{filename}"


class Invoice(models.Model):
    FEE_INVOICE, RECEIPT, EMI_RECEIPT, CREDIT_NOTE = "FEE_INVOICE", "RECEIPT", "EMI_RECEIPT", "CREDIT_NOTE"
    DOC_TYPES = [(FEE_INVOICE, "Fee Invoice"), (RECEIPT, "Payment Receipt"), (EMI_RECEIPT, "EMI Payment Receipt"), (CREDIT_NOTE, "Credit Note / Refund")]
    DRAFT, ISSUED, CANCELLED = "DRAFT", "ISSUED", "CANCELLED"
    STATUSES = [(DRAFT, "Draft"), (ISSUED, "Issued"), (CANCELLED, "Cancelled")]

    doc_type = models.CharField(max_length=12, choices=DOC_TYPES, default=FEE_INVOICE, db_index=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT, db_index=True)
    number = models.CharField(max_length=40, unique=True, null=True, blank=True)
    base_number = models.CharField(max_length=40, blank=True)
    revision = models.PositiveSmallIntegerField(default=0)
    replaces = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="replaced_by")

    admission = models.ForeignKey("admissions.Admission", on_delete=models.PROTECT, related_name="invoices")
    payment = models.OneToOneField("finance.Payment", null=True, blank=True, on_delete=models.PROTECT, related_name="receipt")
    refund = models.OneToOneField("finance.Refund", null=True, blank=True, on_delete=models.PROTECT, related_name="credit_note")

    bill_to_name = models.CharField(max_length=150)
    bill_to_email = models.EmailField()
    bill_to_mobile = models.CharField(max_length=15, blank=True)
    issue_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)

    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    tax_label = models.CharField(max_length=20, blank=True)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    amount_received = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    payment_method = models.CharField(max_length=30, blank=True)
    payment_reference = models.CharField(max_length=80, blank=True)
    payment_status_text = models.CharField(max_length=40, blank=True)

    notes = models.TextField(blank=True)
    terms = models.TextField(blank=True)
    manually_edited = models.BooleanField(default=False)
    edit_reason = models.CharField(max_length=255, blank=True)

    pdf = models.FileField(storage=private_storage, upload_to=invoice_upload_to, null=True, blank=True, max_length=255)
    pdf_sha256 = models.CharField(max_length=64, blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    issued_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True)
    correction_requested = models.BooleanField(default=False)
    correction_reason = models.CharField(max_length=255, blank=True)
    correction_requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(total__gte=0), name="invoice_total_non_negative"),
            models.CheckConstraint(condition=Q(status="DRAFT") | Q(number__isnull=False), name="issued_invoice_has_number"),
        ]

    def __str__(self):
        return self.number or f"Draft #{self.pk}"

    def save(self, *args, **kwargs):
        # Issued documents are never silently overwritten; only the DRAFT->ISSUED and ISSUED->CANCELLED
        # transitions (performed by invoices.services) are allowed.
        if not self._state.adding:
            old = Invoice.objects.filter(pk=self.pk).values_list("status", flat=True).first()
            if old == self.ISSUED and self.status == self.ISSUED and not getattr(self, "_allow_issued_update", False):
                raise ImmutableRecordError("Issued documents cannot be edited. Create a revision instead.")
            if old == self.CANCELLED and not getattr(self, "_allow_issued_update", False):
                raise ImmutableRecordError("Cancelled documents cannot be edited.")
        super().save(*args, **kwargs)

    @property
    def terms_text(self):
        """What is printed / shown as Terms & Conditions (standard institute terms unless custom wording was typed)."""
        from core.branding import effective_terms

        return effective_terms(self.terms)

    @property
    def is_draft(self):
        return self.status == self.DRAFT

    @property
    def is_receipt(self):
        return self.doc_type in (self.RECEIPT, self.EMI_RECEIPT)


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    position = models.PositiveSmallIntegerField(default=0)
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.description