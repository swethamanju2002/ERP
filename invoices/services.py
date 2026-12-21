"""Invoice lifecycle: auto draft -> manual edit -> Founder issue -> email. Issued documents are never overwritten."""
import hashlib
from decimal import Decimal

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from core import roles as R
from core.audit import log_audit, record_approval
from core.branding import effective_terms
from core.emailing import notify_many, queue_email, site_url, user_emails
from core.models import OrganizationSettings, Sequence
from core.utils import D, fy_label, q2, today

from .models import Invoice, InvoiceItem
from .pdf import render_pdf

CODES = {Invoice.FEE_INVOICE: "INV", Invoice.RECEIPT: "RCP", Invoice.EMI_RECEIPT: "ERC", Invoice.CREDIT_NOTE: "CRN"}


class InvoiceError(Exception):
    pass


def recalc(inv, org=None):
    """Totals use Decimal only. Tax stays zero unless the Founder has enabled and configured it."""
    org = org or OrganizationSettings.load()
    inv.subtotal = q2(sum((D(i.amount) for i in inv.items.all()), Decimal("0")))
    inv.discount = q2(inv.discount)
    taxable = max(inv.subtotal - inv.discount, Decimal("0"))
    if org.tax_enabled:
        inv.tax_label = org.tax_label
        if not inv.tax_percent:
            inv.tax_percent = D(org.default_tax_percent)
        inv.tax_amount = q2(taxable * D(inv.tax_percent) / 100)
    else:
        inv.tax_label, inv.tax_percent, inv.tax_amount = "", Decimal("0.00"), Decimal("0.00")
    inv.total = q2(taxable + inv.tax_amount)
    return inv


def ensure_draft_invoice(admission, user):
    """Auto-generate (or refresh) the draft fee invoice when an admission is submitted."""
    if admission.invoices.filter(doc_type=Invoice.FEE_INVOICE, status=Invoice.ISSUED).exists():
        return None
    org = OrganizationSettings.load()
    inv = admission.invoices.filter(doc_type=Invoice.FEE_INVOICE, status=Invoice.DRAFT, replaces__isnull=True).first()
    if inv is not None and inv.manually_edited:
        return inv  # never clobber a manual edit with auto data
    if inv is None:
        inv = Invoice(admission=admission, doc_type=Invoice.FEE_INVOICE, status=Invoice.DRAFT, created_by=user)
    st = admission.student
    inv.bill_to_name, inv.bill_to_email, inv.bill_to_mobile = st.full_name, st.email, st.mobile
    inv.discount = admission.discount_amount
    inv.tax_percent = Decimal("0.00")
    inv.terms = effective_terms(org.invoice_terms)
    inv.payment_method = admission.get_payment_method_display() if admission.payment_method else ""
    inv.payment_reference = admission.payment_reference
    inv.payment_status_text = "Awaiting verification" if admission.initial_amount else "Unpaid"
    inv.save()
    inv.items.all().delete()
    InvoiceItem.objects.create(invoice=inv, position=0, description=f"{admission.course_name or admission.course.name} - course fee", amount=admission.original_fee)
    recalc(inv, org)
    inv.save()
    return inv


def _next_number(doc_type, org):
    fy = fy_label(today())
    seq = Sequence.next(f"doc-{CODES[doc_type]}", fy)
    return f"{org.invoice_prefix}-{CODES[doc_type]}-{fy}-{seq:05d}"


def _store_pdf(inv):
    data = render_pdf(inv)
    inv.pdf_sha256 = hashlib.sha256(data).hexdigest()
    inv.pdf.save(f"{inv.number}.pdf", ContentFile(data), save=False)


def _email_document(inv, student_subject, intro_lines, rows, email_type):
    org = OrganizationSettings.load()
    att = [{"path": inv.pdf.name, "name": f"{inv.number}.pdf"}]
    adm = inv.admission
    queue_email(
        to=inv.bill_to_email, subject=student_subject, heading=student_subject, lines=intro_lines, rows=rows,
        email_type=email_type, related_type="invoice", related_id=inv.pk, related_label=adm.student.student_id,
        attachments=att, student_facing=True,
    )
    queue_email(
        to=org.admin_email, subject=f"[Organization copy] {student_subject} - {adm.student.student_id}",
        heading="Organization copy", lines=[f"{inv.get_doc_type_display()} {inv.number} was issued to {inv.bill_to_name} ({adm.student.student_id})."],
        rows=rows + [("Student ID", adm.student.student_id)], action_url=site_url(f"/invoices/{inv.pk}/"), action_label="Open in ERP",
        email_type=email_type, related_type="invoice", related_id=inv.pk, related_label=adm.student.student_id, attachments=att,
    )


def issue_invoice(invoice, user):
    """Founder-only. Assigns the number, freezes totals, stores the PDF and emails the student."""
    if user.role != R.FOUNDER:
        raise InvoiceError("Only the Founder can issue invoices.")
    org = OrganizationSettings.load()
    with transaction.atomic():
        inv = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if inv.status != Invoice.DRAFT or inv.doc_type != Invoice.FEE_INVOICE:
            raise InvoiceError("Only draft fee invoices can be issued.")
        adm = inv.admission
        if adm.status != "APPROVED":
            raise InvoiceError("The invoice can be issued only after the admission is finally approved.")
        recalc(inv, org)
        inv.amount_received = adm.verified_received()
        inv.balance = max(inv.total - inv.amount_received, Decimal("0.00"))
        inv.payment_status_text = adm.get_payment_status_display()
        inv.terms = effective_terms(inv.terms or org.invoice_terms)
        if inv.replaces_id:
            base = inv.replaces.base_number or inv.replaces.number
            inv.revision = inv.replaces.revision + 1
            inv.base_number = base
            inv.number = f"{base}-R{inv.revision}"
        else:
            inv.number = _next_number(Invoice.FEE_INVOICE, org)
            inv.base_number = inv.number
        inv.status = Invoice.ISSUED
        inv.issue_date = today()
        inv.issued_by = user
        inv.issued_at = timezone.now()
        _store_pdf(inv)
        inv._allow_issued_update = True
        inv.save()
        if inv.replaces_id and inv.replaces.status == Invoice.ISSUED:
            cancel_invoice(inv.replaces, user, f"Superseded by revision {inv.number}")
        record_approval("invoice", inv, user, "FOUNDER", "ISSUE", "DRAFT", "ISSUED", inv.edit_reason, label=inv.number)
        log_audit("INVOICE_ISSUED", actor=user, obj=inv, new={"number": inv.number, "total": inv.total})
        rows = [("Invoice No", inv.number), ("Course", adm.course_name), ("Total fee", f"Rs. {inv.total}"),
                ("Received to date", f"Rs. {inv.amount_received}"), ("Balance", f"Rs. {inv.balance}")]
        _email_document(inv, f"Your fee invoice {inv.number} - {org.org_name}",
                        [f"Dear {inv.bill_to_name}, please find attached your fee invoice for {adm.course_name}.",
                         "For any questions please reply to this email or contact us using the details below."],
                        rows, "INVOICE")
    return inv


def issue_receipt(payment, user):
    """Create the receipt for money that has actually been VERIFIED. Never for unverified payments."""
    if payment.status != "VERIFIED":
        raise InvoiceError("A receipt can only be issued for a verified payment.")
    org = OrganizationSettings.load()
    adm = payment.admission
    doc_type = Invoice.EMI_RECEIPT if payment.installment_id else Invoice.RECEIPT
    with transaction.atomic():
        if Invoice.objects.filter(payment=payment).exists():
            return Invoice.objects.get(payment=payment)
        st = adm.student
        inv = Invoice(
            doc_type=doc_type, status=Invoice.ISSUED, admission=adm, payment=payment, bill_to_name=st.full_name, bill_to_email=st.email,
            bill_to_mobile=st.mobile, issue_date=today(), subtotal=payment.amount, total=payment.amount, amount_received=payment.amount,
            balance=adm.balance(), payment_method=payment.get_method_display(), payment_reference=payment.reference,
            payment_status_text="Received and verified", terms=effective_terms(org.invoice_terms), created_by=user, issued_by=user, issued_at=timezone.now(),
            notes=(f"EMI installment #{payment.installment.number} of {payment.installment.plan.installments_count}" if payment.installment_id else ""),
        )
        inv.number = _next_number(doc_type, org)
        inv.base_number = inv.number
        inv.save()
        desc = (f"Payment received - EMI installment #{payment.installment.number} ({adm.course_name})" if payment.installment_id
                else f"Payment received towards {adm.course_name} course fee")
        InvoiceItem.objects.create(invoice=inv, description=desc, amount=payment.amount)
        _store_pdf(inv)
        inv._allow_issued_update = True
        inv.save()
        log_audit("RECEIPT_ISSUED", actor=user, obj=inv, new={"number": inv.number, "amount": payment.amount})
        rows = [("Receipt No", inv.number), ("Amount received", f"Rs. {payment.amount}"), ("Payment date", f"{payment.paid_on:%d %b %Y}"),
                ("Remaining balance", f"Rs. {inv.balance}")]
        _email_document(inv, f"Payment receipt {inv.number} - {org.org_name}",
                        [f"Dear {st.full_name}, we confirm receipt of your payment. Your receipt is attached."], rows, "RECEIPT")
    return inv


def issue_credit_note(refund, user):
    org = OrganizationSettings.load()
    adm = refund.admission
    st = adm.student
    with transaction.atomic():
        inv = Invoice(
            doc_type=Invoice.CREDIT_NOTE, status=Invoice.ISSUED, admission=adm, refund=refund, bill_to_name=st.full_name,
            bill_to_email=st.email, bill_to_mobile=st.mobile, issue_date=today(), subtotal=refund.amount, total=refund.amount,
            amount_received=refund.amount, balance=Decimal("0.00"), payment_method=refund.get_method_display(),
            payment_reference=refund.reference, payment_status_text="Refunded", terms=effective_terms(org.invoice_terms), created_by=user,
            issued_by=user, issued_at=timezone.now(), notes=f"Reason: {refund.reason}",
        )
        inv.number = _next_number(Invoice.CREDIT_NOTE, org)
        inv.base_number = inv.number
        inv.save()
        InvoiceItem.objects.create(invoice=inv, description=f"Refund towards {adm.course_name}", amount=refund.amount)
        _store_pdf(inv)
        inv._allow_issued_update = True
        inv.save()
        log_audit("CREDIT_NOTE_ISSUED", actor=user, obj=inv, new={"number": inv.number, "amount": refund.amount})
        _email_document(inv, f"Refund document {inv.number} - {org.org_name}",
                        [f"Dear {st.full_name}, your refund has been processed. The credit note is attached."],
                        [("Document No", inv.number), ("Refund amount", f"Rs. {refund.amount}")], "REFUND")
    return inv


def cancel_invoice(inv, user, reason):
    if user.role != R.FOUNDER:
        raise InvoiceError("Only the Founder can cancel issued documents.")
    if not (reason or "").strip():
        raise InvoiceError("A cancellation reason is required.")
    with transaction.atomic():
        obj = Invoice.objects.select_for_update().get(pk=inv.pk)
        if obj.status != Invoice.ISSUED:
            raise InvoiceError("Only issued documents can be cancelled.")
        obj.status = Invoice.CANCELLED
        obj.cancelled_by = user
        obj.cancelled_at = timezone.now()
        obj.cancel_reason = reason[:255]
        obj._allow_issued_update = True
        obj.save()
        record_approval("invoice", obj, user, "FOUNDER", "CANCEL", "ISSUED", "CANCELLED", reason, label=obj.number)
        log_audit("INVOICE_CANCELLED", actor=user, obj=obj, comment=reason)
    return obj


def request_correction(inv, user, reason):
    """Finance/Manager ask the Founder to revise an issued invoice (shows in the Founder queue)."""
    if user.role not in (R.FOUNDER, R.MANAGER, R.FINANCE):
        raise InvoiceError("You cannot request invoice corrections.")
    if inv.status != Invoice.ISSUED or inv.doc_type != Invoice.FEE_INVOICE:
        raise InvoiceError("Corrections can only be requested for issued fee invoices.")
    if not (reason or "").strip():
        raise InvoiceError("A reason is required.")
    Invoice.objects.filter(pk=inv.pk).update(correction_requested=True, correction_reason=reason[:255], correction_requested_by=user)
    log_audit("INVOICE_CORRECTION_REQUESTED", actor=user, obj=inv, comment=reason)
    notify_many(user_emails(R.FOUNDER), subject=f"Invoice correction requested - {inv.number}", heading="Invoice correction requested",
                lines=[reason], rows=[("Invoice", inv.number), ("Student ID", inv.admission.student.student_id), ("Next action", "Founder to create a revision")],
                action_url=site_url("/admissions/founder/"), action_label="Open Founder Approval Center", email_type="INVOICE_CORRECTION",
                related_type="invoice", related_id=inv.pk, related_label=inv.number)


@transaction.atomic
def start_revision(inv, user, reason):
    """Create an editable draft revision of an issued invoice. The original stays valid until the revision is issued."""
    if user.role != R.FOUNDER:
        raise InvoiceError("Only the Founder can start a revision.")
    old = Invoice.objects.select_for_update().get(pk=inv.pk)
    if old.status != Invoice.ISSUED or old.doc_type != Invoice.FEE_INVOICE:
        raise InvoiceError("Only issued fee invoices can be revised.")
    if Invoice.objects.filter(replaces=old).exists():
        raise InvoiceError("A revision already exists for this invoice.")
    if not (reason or "").strip():
        raise InvoiceError("A reason is required.")
    new = Invoice(
        doc_type=old.doc_type, status=Invoice.DRAFT, admission=old.admission, replaces=old, base_number=old.base_number or old.number,
        revision=old.revision + 1, bill_to_name=old.bill_to_name, bill_to_email=old.bill_to_email, bill_to_mobile=old.bill_to_mobile,
        due_date=old.due_date, discount=old.discount, tax_label=old.tax_label, tax_percent=old.tax_percent, notes=old.notes, terms=old.terms,
        payment_method=old.payment_method, payment_reference=old.payment_reference, manually_edited=True, edit_reason=reason[:255], created_by=user,
    )
    new.save()
    for it in old.items.all():
        InvoiceItem.objects.create(invoice=new, position=it.position, description=it.description, amount=it.amount)
    recalc(new)
    new.save()
    Invoice.objects.filter(pk=old.pk).update(correction_requested=False)
    log_audit("INVOICE_REVISION_STARTED", actor=user, obj=new, previous={"number": old.number}, comment=reason)
    return new


@transaction.atomic
def reset_draft_from_admission(inv, user):
    """Discard manual edits of a DRAFT and rebuild it from the admission data (the change is audit-logged)."""
    if inv.status != Invoice.DRAFT or inv.doc_type != Invoice.FEE_INVOICE or inv.replaces_id:
        raise InvoiceError("Only an auto-generated draft can be reset.")
    inv.manually_edited = False
    inv.edit_reason = ""
    inv.save()
    ensure_draft_invoice(inv.admission, user)
    log_audit("INVOICE_DRAFT_RESET", actor=user, obj=inv, comment="Manual edits discarded; regenerated from admission data")
    return Invoice.objects.get(pk=inv.pk)