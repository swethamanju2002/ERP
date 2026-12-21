"""Client approval workflow.

creator is a sales person (BDE / BDE Lead)  -> the Manager approves
creator is a Manager                        -> the Founder approves
creator is the Founder                      -> approved immediately on submit
(the Founder may also approve anything that is waiting for the Manager)
"""
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit, record_approval
from core.notifications import notify

from core.utils import today

from . import client_billing as billing
from .client_payments import report_advance
from .models import Client, ClientInstallment
from .services import WorkflowError

CREATOR_ROLES = (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE)


def _url(c):
    return f"/admissions/clients/{c.pk}/"


def create_schedule(c):
    """Build the instalment schedule from the creator's proposal (called once, when the client is approved)."""
    from emi.services import build_schedule

    if not c.emi_applicable or c.installments.exists() or c.balance_after_advance <= 0:
        return
    rows, _ = build_schedule(c.balance_after_advance, c.emi_installments, c.emi_first_due, c.emi_frequency)
    ClientInstallment.objects.bulk_create([ClientInstallment(client=c, number=i, due_date=d, amount_due=a) for i, (d, a) in enumerate(rows, 1)])


def can_decide(user, c):
    if c.status != Client.PENDING or not user.is_authenticated:
        return False
    if user.role == R.FOUNDER:
        return True
    return user.role == R.MANAGER and c.approver_role == R.MANAGER and c.created_by_id != user.pk


def submit_client(pk, user):
    with transaction.atomic():
        c = Client.objects.select_for_update().get(pk=pk)
        if c.created_by_id != user.pk:
            raise WorkflowError("You can only submit your own clients.")
        if c.status not in Client.EDITABLE:
            raise WorkflowError("This client has already been submitted.")
        if c.advance_amount > 0:
            if not c.payment_method:
                raise WorkflowError("Select the payment method for the advance amount.")
            if c.payment_method != "CASH" and not c.payment_reference:
                raise WorkflowError("A payment reference is required for non-cash payments.")
        old, now = c.status, timezone.now()
        c.submitted_at = now
        if user.role == R.FOUNDER:  # nobody above the Founder: approved straight away
            c.status, c.approver_role, c.approved_by, c.approved_at = Client.APPROVED, R.FOUNDER, user, now
            c.save()
            create_schedule(c)
            billing.issue_project_invoice(c, user)
            report_advance(c, user)
            record_approval("client", c, user, "FOUNDER", "APPROVE", old, c.status, "Created by the Founder", label=c.client_code)
            log_audit("CLIENT_APPROVED", actor=user, obj=c, comment="Founder-created")
            return c
        c.status, c.approver_role = Client.PENDING, Client.approver_role_for(user)
        c.save()
        record_approval("client", c, user, "SUBMIT", "SUBMIT", old, c.status, "", label=c.client_code)
        log_audit("CLIENT_SUBMITTED", actor=user, obj=c, new={"value": c.project_value, "approver": c.approver_role})
        approvers = User.objects.filter(is_active=True, role=c.approver_role)
        notify(approvers, f"Client awaiting your approval: {c.name}", f"{user} submitted {c.client_code} ({c.project_title}).", url=_url(c), kind="CLIENT", email=True, email_type="CLIENT_SUBMITTED")
        notify(user, f"Client submitted: {c.name}", f"Now with the {c.approver_role.title()} for approval.", url=_url(c), kind="CLIENT")
    return c


def decide_client(pk, user, decision, comment=""):
    comment = (comment or "").strip()
    if decision not in ("APPROVE", "REJECT", "CORRECTION"):
        raise WorkflowError("Unknown decision.")
    if decision != "APPROVE" and not comment:
        raise WorkflowError("A reason / comment is required.")
    with transaction.atomic():
        c = Client.objects.select_for_update().get(pk=pk)
        if c.status != Client.PENDING:
            raise WorkflowError("This client is not waiting for approval (it may already be decided).")
        if not can_decide(user, c):
            raise WorkflowError("You cannot approve this client." if user.role != R.MANAGER else "This client has to be approved by the Founder.")
        old = c.status
        c.status = {"APPROVE": Client.APPROVED, "REJECT": Client.REJECTED, "CORRECTION": Client.CORRECTION}[decision]
        if decision == "APPROVE":
            c.approved_by, c.approved_at = user, timezone.now()
        c.save()
        if decision == "APPROVE":
            create_schedule(c)
            billing.issue_project_invoice(c, user)
            report_advance(c, c.created_by)
        record_approval("client", c, user, user.role, decision, old, c.status, comment, label=c.client_code)
        log_audit("CLIENT_" + decision, actor=user, obj=c, comment=comment)
        word = {"APPROVE": "approved", "REJECT": "rejected", "CORRECTION": "returned for correction"}[decision]
        notify(c.created_by, f"Client {word}: {c.name}", comment or f"{user} {word} {c.client_code}.", url=_url(c), kind="CLIENT", email=True, email_type="CLIENT_DECISION")
    return c


def cancel_client(pk, user, reason):
    reason = (reason or "").strip()
    if not reason:
        raise WorkflowError("A reason is required to cancel.")
    with transaction.atomic():
        c = Client.objects.select_for_update().get(pk=pk)
        if c.status in (Client.CANCELLED, Client.APPROVED):
            raise WorkflowError("An approved or cancelled client cannot be cancelled here.")
        if not (user.role == R.FOUNDER or c.created_by_id == user.pk):
            raise WorkflowError("Only the creator or the Founder can cancel this client.")
        old = c.status
        c.status = Client.CANCELLED
        c.save()
        record_approval("client", c, user, "CANCEL", "CANCEL", old, c.status, reason, label=c.client_code)
        log_audit("CLIENT_CANCELLED", actor=user, obj=c, comment=reason)
    return c