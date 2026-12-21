"""Client payments - the same rules as student fees: reported -> verified by Founder/Finance (not by the reporter) -> receipt; Founder-only reversal."""
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from core import roles as R
from core.audit import log_audit, record_approval
from core.notifications import notify
from core.utils import D, today

from . import client_billing as billing
from .models import Client, ClientInstallment, ClientPayment
from .services import WorkflowError

VERIFIERS = (R.FOUNDER, R.FINANCE)


def _url(c):
    return f"/admissions/clients/{c.pk}/"


def q2(v):
    return D(v).quantize(Decimal("0.01"))


def report_payment(*, client, user, amount, method, reference, paid_on, proof=None, installment=None, is_advance=False):
    amount, reference = q2(amount), (reference or "").strip()
    if client.status != Client.APPROVED:
        raise WorkflowError("Payments can be reported only after the client is approved.")
    if amount <= 0:
        raise WorkflowError("Amount must be greater than zero.")
    if method not in dict(Client.METHODS):
        raise WorkflowError("Select the payment method.")
    if method != "CASH" and not reference:
        raise WorkflowError("A transaction / payment reference is required for non-cash payments.")
    if paid_on and paid_on > today():
        raise WorkflowError("The payment date cannot be in the future.")
    if reference and ClientPayment.objects.filter(method=method, reference=reference, status__in=[ClientPayment.REPORTED, ClientPayment.VERIFIED]).exists():
        raise WorkflowError("Duplicate payment: this method and reference has already been submitted.")
    pending = client.reported_pending()
    if amount > client.outstanding() - pending:
        raise WorkflowError("Amount exceeds the outstanding project balance (including payments awaiting verification).")
    if installment is not None:
        if installment.client_id != client.pk:
            raise WorkflowError("Instalment does not belong to this client.")
        if amount > installment.outstanding - installment.pending_reported:
            raise WorkflowError("Amount exceeds the outstanding balance of this instalment (including payments awaiting verification).")
    try:
        with transaction.atomic():
            p = ClientPayment.objects.create(client=client, installment=installment, is_advance=is_advance, amount=amount, method=method, reference=reference,
                                             paid_on=paid_on or today(), proof=proof, reported_by=user)
    except IntegrityError:
        raise WorkflowError("Duplicate payment: this method and reference has already been submitted.")
    log_audit("CLIENT_PAYMENT_REPORTED", actor=user, obj=p, new={"amount": amount, "method": method, "reference": reference, "client": client.pk})
    from accounts.models import User

    notify(User.objects.filter(is_active=True, role__in=VERIFIERS).exclude(pk=user.pk), f"Client payment to verify: {client.name}", f"{user} reported Rs. {amount} ({method}).",
           url="/admissions/clients/payments/", kind="CLIENT")
    return p


def report_advance(client, user):
    """The advance typed on the client form becomes a REPORTED payment when the client is approved; Founder/Finance then verify it."""
    if client.advance_amount <= 0 or client.payments.filter(is_advance=True).exists():
        return None
    return report_payment(client=client, user=client.created_by if user is None else user, amount=client.advance_amount, method=client.payment_method,
                          reference=client.payment_reference, paid_on=client.payment_date, is_advance=True)


def verify_payment(pk, user, note=""):
    if user.role not in VERIFIERS:
        raise WorkflowError("Only the Founder or Finance can verify payments.")
    with transaction.atomic():
        p = ClientPayment.objects.select_for_update().select_related("client", "installment").get(pk=pk)
        if p.status != ClientPayment.REPORTED:
            raise WorkflowError("This payment has already been processed.")
        if p.reported_by_id == user.pk and user.role != R.FOUNDER:
            raise WorkflowError("You cannot verify a payment that you reported yourself.")
        c = Client.objects.select_for_update().get(pk=p.client_id)
        if c.status != Client.APPROVED:
            raise WorkflowError("The client must be approved before payments are verified.")
        if p.amount > c.outstanding():
            raise WorkflowError("Verified total would exceed the project value. Review this payment.")
        inst = None
        if p.installment_id:
            inst = ClientInstallment.objects.select_for_update().get(pk=p.installment_id)
            if p.amount > inst.outstanding:
                raise WorkflowError("Amount exceeds the outstanding balance of the instalment.")
        p.status, p.verified_by, p.verified_at, p.verification_note = ClientPayment.VERIFIED, user, timezone.now(), note
        p.save()
        c = Client.objects.get(pk=c.pk)
        if p.is_advance:
            c.advance_verified_by, c.advance_verified_at = user, timezone.now()
            c.save(update_fields=["advance_verified_by", "advance_verified_at"])
        desc = f"Advance payment - {c.project_title}"
        if inst:
            inst.amount_paid = D(inst.amount_paid) + p.amount
            if inst.outstanding <= 0:
                inst.paid_on, inst.paid_method, inst.paid_reference, inst.marked_by = p.paid_on, p.method, p.reference, user
            inst.save()
            desc = f"Instalment #{inst.number} - {c.project_title}"
        elif not p.is_advance:
            desc = f"Payment - {c.project_title}"
        billing.issue_receipt(c, user, amount=p.amount, description=desc, method=p.method, reference=p.reference, payment_date=p.paid_on, installment=inst,
                              is_advance=p.is_advance, payment=p)
        record_approval("client_payment", p, user, "FINANCE" if user.role == R.FINANCE else "FOUNDER", "VERIFY", ClientPayment.REPORTED, ClientPayment.VERIFIED, note,
                        label=f"{c.client_code} Rs.{p.amount}")
        log_audit("CLIENT_PAYMENT_VERIFIED", actor=user, obj=p, comment=note)
        notify(p.reported_by, f"Payment verified: {c.name}", f"Rs. {p.amount} confirmed by {user}. Receipt issued.", url=_url(c), kind="CLIENT")
    return p


def reject_payment(pk, user, note):
    if user.role not in VERIFIERS:
        raise WorkflowError("Only the Founder or Finance can reject payments.")
    if not (note or "").strip():
        raise WorkflowError("A reason is required to reject a payment.")
    with transaction.atomic():
        p = ClientPayment.objects.select_for_update().select_related("client").get(pk=pk)
        if p.status != ClientPayment.REPORTED:
            raise WorkflowError("This payment has already been processed.")
        p.status, p.verified_by, p.verified_at, p.verification_note = ClientPayment.REJECTED, user, timezone.now(), note
        p.save()
        record_approval("client_payment", p, user, "FINANCE" if user.role == R.FINANCE else "FOUNDER", "REJECT", ClientPayment.REPORTED, ClientPayment.REJECTED, note,
                        label=f"{p.client.client_code} Rs.{p.amount}")
        log_audit("CLIENT_PAYMENT_REJECTED", actor=user, obj=p, comment=note)
        notify(p.reported_by, f"Payment rejected: {p.client.name}", f"Reason: {note}. Correct the details and report it again.", url=_url(p.client), kind="CLIENT", email=True,
               email_type="CLIENT_PAYMENT_REJECTED")
    return p


def reverse_payment(pk, user, reason):
    if user.role != R.FOUNDER:
        raise WorkflowError("Only the Founder can reverse a verified payment.")
    if not (reason or "").strip():
        raise WorkflowError("A reason is required.")
    with transaction.atomic():
        p = ClientPayment.objects.select_for_update().select_related("client", "installment").get(pk=pk)
        if p.status != ClientPayment.VERIFIED:
            raise WorkflowError("Only verified payments can be reversed.")
        p.status = ClientPayment.REVERSED
        p.verification_note = f"{p.verification_note}\nREVERSED: {reason}".strip()
        p.save()
        if p.installment_id:
            i = p.installment
            i.amount_paid = max(D(i.amount_paid) - p.amount, D(0))
            i.paid_on, i.paid_method, i.paid_reference, i.marked_by = None, "", "", None
            i.save()
        if p.is_advance:
            c = p.client
            c.advance_verified_by, c.advance_verified_at = None, None
            c.save(update_fields=["advance_verified_by", "advance_verified_at"])
        r = getattr(p, "receipt", None)
        if r is not None and not r.cancelled:
            r.cancelled, r.cancel_reason = True, f"Payment reversed: {reason}"[:250]
            r.save(update_fields=["cancelled", "cancel_reason"])
        record_approval("client_payment", p, user, "FOUNDER", "REVERSE", ClientPayment.VERIFIED, ClientPayment.REVERSED, reason, label=f"{p.client.client_code} Rs.{p.amount}")
        log_audit("CLIENT_PAYMENT_REVERSED", actor=user, obj=p, comment=reason)
    return p