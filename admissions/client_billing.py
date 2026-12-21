"""Invoice / receipt PDFs for clients. Reuses the branded layout of invoices.pdf; numbers are CINV / CRC per financial year."""
import hashlib
from decimal import Decimal
from types import SimpleNamespace

from django.core.files.base import ContentFile

from core.emailing import queue_email, site_url
from core.models import OrganizationSettings, Sequence
from core.utils import D, fy_label, today
from invoices.pdf import render_pdf

from .models import ClientBill

CLIENT_TERMS = "\n".join([
    "1. Payments are due on the dates agreed in the instalment schedule shared with you.",
    "2. Scope, deliverables and timelines are as agreed in the project proposal / agreement.",
    "3. Cheque and online payments are confirmed only after the amount is realised in our account.",
    "4. Please quote the document number and your client code in all communication about payments.",
])


class _Items:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


def _adapter(bill, status=""):
    c = bill.client
    is_inv = bill.doc_type == ClientBill.INVOICE
    return SimpleNamespace(
        doc_type="FEE_INVOICE" if is_inv else "RECEIPT", title_text="PROJECT INVOICE" if is_inv else "PAYMENT RECEIPT", id_label="Client ID", item_label="Project",
        balance_label="Remaining balance on project", revision=0, number=bill.number, issue_date=bill.issue_date, due_date=None, status="ISSUED",
        bill_to_name=c.name, bill_to_email=c.email, bill_to_mobile=c.mobile,
        items=_Items([SimpleNamespace(description=bill.description, amount=bill.total)]),
        subtotal=bill.total, discount=Decimal("0.00"), tax_label="", tax_percent=Decimal("0.00"), tax_amount=Decimal("0.00"), total=bill.total,
        amount_received=bill.amount_received, balance=bill.balance, payment_method=bill.payment_method, payment_reference=bill.payment_reference,
        payment_status_text="Paid" if not is_inv else ("Fully paid" if bill.balance <= 0 else "Balance due"), notes="", terms_text=CLIENT_TERMS,
        admission=SimpleNamespace(student=SimpleNamespace(student_id=c.client_code), course_name=c.project_title, course=None, batch_name="", payment_date=bill.payment_date),
    )


def _number(code, org):
    fy = fy_label(today())
    return f"{org.invoice_prefix}-{code}-{fy}-{Sequence.next(f'doc-{code}', fy):05d}"


def _issue(client, user, *, doc_type, description, total, received, method="", reference="", payment_date=None, installment=None, is_advance=False, payment=None):
    org = OrganizationSettings.load()
    code = "CINV" if doc_type == ClientBill.INVOICE else "CRC"
    bill = ClientBill(client=client, installment=installment, payment=payment, doc_type=doc_type, is_advance=is_advance, number=_number(code, org), issue_date=today(),
                      description=description, total=total, amount_received=received, balance=client.outstanding(), payment_method=method,
                      payment_reference=reference, payment_date=payment_date, issued_by=user)
    data = render_pdf(_adapter(bill))
    bill.pdf_sha256 = hashlib.sha256(data).hexdigest()
    bill.pdf.save(f"{bill.number}.pdf", ContentFile(data), save=False)
    bill.save()
    _email(bill, org)
    return bill


def _email(bill, org):
    c = bill.client
    kind = bill.get_doc_type_display()
    att = [{"path": bill.pdf.name, "name": f"{bill.number}.pdf"}]
    rows = [("Document No", bill.number), ("Project", c.project_title), ("Amount", f"Rs. {bill.total}"), ("Balance on project", f"Rs. {bill.balance}")]
    queue_email(to=c.email, subject=f"Your {kind.lower()} {bill.number} - {org.org_name}", heading=f"Your {kind.lower()}",
                lines=[f"Dear {c.contact_person or c.name}, please find attached your {kind.lower()} for {c.project_title}."], rows=rows,
                email_type="CLIENT_BILL", related_type="client_bill", related_id=bill.pk, related_label=c.client_code, attachments=att, student_facing=True)
    queue_email(to=org.admin_email, subject=f"[Organization copy] {kind} {bill.number} - {c.client_code}", heading="Organization copy",
                lines=[f"{kind} {bill.number} was issued to {c.name} ({c.client_code})."], rows=rows + [("Client", c.name)],
                action_url=site_url(f"/admissions/clients/{c.pk}/"), action_label="Open in ERP", email_type="CLIENT_BILL",
                related_type="client_bill", related_id=bill.pk, related_label=c.client_code, attachments=att)


def issue_project_invoice(client, user):
    """Called once, when the client is approved."""
    if client.bills.filter(doc_type=ClientBill.INVOICE).exists():
        return None
    return _issue(client, user, doc_type=ClientBill.INVOICE, description=f"{client.project_title} - {client.get_service_type_display()}",
                  total=client.project_value, received=client.verified_received())


def issue_receipt(client, user, *, amount, description, method, reference, payment_date, installment=None, is_advance=False, payment=None):
    return _issue(client, user, doc_type=ClientBill.RECEIPT, description=description, total=D(amount), received=D(amount), method=dict(client.METHODS).get(method, method),
                  reference=reference, payment_date=payment_date, installment=installment, is_advance=is_advance, payment=payment)