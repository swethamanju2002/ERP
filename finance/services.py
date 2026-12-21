"""Financial business logic. Everything that moves money runs inside a DB transaction with row locks."""
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from admissions.models import Admission
from core import roles as R
from core.audit import log_audit, record_approval
from core.emailing import notify_many, queue_email, site_url, user_emails
from core.models import OrganizationSettings, Sequence
from core.utils import D, q2, today

from .models import Expense, LedgerEntry, Payment, Refund


class FinanceError(Exception):
    """A business-rule violation that should be shown to the user."""


# ------------------------------------------------------------------ ledger
def post_ledger(*, entry_type, direction, amount, txn_date=None, admission=None, expense=None, payment=None,
                refund=None, reverses=None, method="", reference="", created_by=None, approved_by=None,
                document=None, notes=""):
    return LedgerEntry.objects.create(
        txn_id=f"TXN-{Sequence.next('ledger'):07d}", txn_date=txn_date or today(), entry_type=entry_type,
        direction=direction, amount=q2(amount), admission=admission, expense=expense, payment=payment,
        refund=refund, reverses=reverses, method=method, reference=reference, created_by=created_by,
        approved_by=approved_by, document=document, notes=notes,
    )


def _internal_notify(recipients, subject, heading, lines, rows, path, email_type, related_type="", related_id="", related_label=""):
    return notify_many(
        recipients, subject=subject, heading=heading, lines=lines, rows=rows, action_url=site_url(path),
        action_label="Open in ERP", email_type=email_type, related_type=related_type, related_id=related_id,
        related_label=related_label,
    )


# ---------------------------------------------------------------- payments
def report_payment(*, admission, amount, method, reference, paid_on, proof, user, installment=None, is_initial=False):
    """Record that a payment was received/claimed. NOT income until verified."""
    amount = q2(amount)
    reference = (reference or "").strip()
    if amount <= 0:
        raise FinanceError("Amount must be greater than zero.")
    if method != "CASH" and not reference:
        raise FinanceError("A transaction/payment reference is required for non-cash payments.")
    if reference and Payment.objects.filter(method=method, reference=reference, status__in=[Payment.REPORTED, Payment.VERIFIED]).exists():
        raise FinanceError("Duplicate payment: this method and reference has already been submitted.")
    if installment is not None:
        if installment.plan.admission_id != admission.pk:
            raise FinanceError("Installment does not belong to this admission.")
        pending = sum((p.amount for p in installment.payments.filter(status=Payment.REPORTED)), Decimal("0.00"))
        if amount > installment.outstanding - pending:
            raise FinanceError("Amount exceeds the outstanding balance of this installment (including payments awaiting verification).")
    try:
        with transaction.atomic():
            payment = Payment.objects.create(
                admission=admission, installment=installment, is_initial=is_initial, amount=amount, method=method,
                reference=reference, paid_on=paid_on or today(), proof=proof, reported_by=user,
            )
    except IntegrityError:
        raise FinanceError("Duplicate payment: this method and reference has already been submitted.")
    if installment is not None:
        installment.refresh()
    admission.recompute_payment_status()
    log_audit("PAYMENT_REPORTED", actor=user, obj=payment, new={"amount": amount, "method": method, "reference": reference, "admission": admission.pk})
    return payment


def verify_payment(payment_id, user, note=""):
    """Confirm that real money was received. Posts the ledger entry and issues the receipt."""
    from emi.models import EMIInstallment, ReminderLog
    from invoices import services as invoice_services

    if user.role not in (R.FOUNDER, R.FINANCE):
        raise FinanceError("Only the Founder or Finance can verify payments.")
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status != Payment.REPORTED:
            raise FinanceError("This payment has already been processed.")
        if payment.reported_by_id == user.id and user.role != R.FOUNDER:  # the Founder (super admin) may verify their own entry
            raise FinanceError("You cannot verify a payment that you reported yourself.")
        adm = Admission.objects.select_for_update().get(pk=payment.admission_id)
        if adm.status != Admission.APPROVED:
            raise FinanceError("The admission must be finally approved by the Founder before payments are verified.")
        if payment.amount > adm.balance():
            raise FinanceError("Verified total would exceed the final course fee. Review this payment.")
        inst = None
        if payment.installment_id:
            inst = EMIInstallment.objects.select_for_update().get(pk=payment.installment_id)
            if payment.amount > inst.outstanding:
                raise FinanceError("Amount exceeds the outstanding balance of the installment.")
        payment.status = Payment.VERIFIED
        payment.verified_by = user
        payment.verified_at = timezone.now()
        payment.verification_note = note
        payment.save(update_fields=["status", "verified_by", "verified_at", "verification_note"])
        post_ledger(
            entry_type=LedgerEntry.EMI if inst else LedgerEntry.FEE, direction=LedgerEntry.IN, amount=payment.amount,
            txn_date=payment.paid_on, admission=adm, payment=payment, method=payment.method, reference=payment.reference,
            created_by=payment.reported_by, approved_by=user, document=payment.proof,
            notes=note or ("EMI installment collection" if inst else "Course fee collection"),
        )
        if inst:
            inst.amount_paid = D(inst.amount_paid) + payment.amount
            inst.last_payment_reference = payment.reference
            if inst.outstanding <= 0:
                inst.paid_date = payment.paid_on
                ReminderLog.objects.get_or_create(
                    installment=inst, reminder_key="PAID",
                    defaults={"scheduled_for": today(), "outcome": ReminderLog.SUPPRESSED,
                              "detail": "Installment fully paid and verified: pending reminders suppressed."},
                )
            inst.status = inst.compute_status()
            inst.save()
            plan = inst.plan
            if all(i.outstanding <= 0 for i in plan.installments.all()):
                plan.status = "COMPLETED"
                plan.save(update_fields=["status"])
        adm.recompute_payment_status()
        record_approval("payment", payment, user, "FINANCE" if user.role == R.FINANCE else "FOUNDER", "VERIFY",
                        Payment.REPORTED, Payment.VERIFIED, note, label=f"{adm.student.student_id} Rs.{payment.amount}")
        log_audit("PAYMENT_VERIFIED", actor=user, obj=payment, new={"amount": payment.amount, "reference": payment.reference}, comment=note)
        invoice_services.issue_receipt(payment, user)
        # Verified money may complete a target: evaluate right away (after commit) so the team is told at once.
        from targets.services import evaluate_targets

        transaction.on_commit(evaluate_targets)
    return payment


def reject_payment(payment_id, user, note):
    from invoices import services as invoice_services  # noqa: F401

    if user.role not in (R.FOUNDER, R.FINANCE):
        raise FinanceError("Only the Founder or Finance can reject payments.")
    if not (note or "").strip():
        raise FinanceError("A reason is required to reject a payment.")
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status != Payment.REPORTED:
            raise FinanceError("This payment has already been processed.")
        payment.status = Payment.REJECTED
        payment.verified_by = user
        payment.verified_at = timezone.now()
        payment.verification_note = note
        payment.save(update_fields=["status", "verified_by", "verified_at", "verification_note"])
        if payment.installment_id:
            payment.installment.refresh()
        payment.admission.recompute_payment_status()
        record_approval("payment", payment, user, "FINANCE" if user.role == R.FINANCE else "FOUNDER", "REJECT",
                        Payment.REPORTED, Payment.REJECTED, note, label=f"{payment.admission.student.student_id} Rs.{payment.amount}")
        log_audit("PAYMENT_REJECTED", actor=user, obj=payment, comment=note)
        _internal_notify(
            [payment.reported_by.email] + user_emails(R.MANAGER), f"Payment rejected - {payment.admission.student.student_id}",
            "Payment rejected", [f"A reported payment was rejected during verification. Reason: {note}"],
            [("Student ID", payment.admission.student.student_id), ("Amount", f"Rs. {payment.amount}"), ("Stage", "Verification rejected"),
             ("Next action", "Correct the details and resubmit the payment")],
            f"/admissions/{payment.admission_id}/", "PAYMENT_VERIFICATION", "payment", payment.pk, payment.admission.student.student_id,
        )
    return payment


def reverse_payment(payment_id, user, reason):
    """Founder-only correction: posts an opposite ledger entry; original entry is never edited."""
    from invoices import services as invoice_services

    if user.role != R.FOUNDER:
        raise FinanceError("Only the Founder can reverse a verified payment.")
    if not (reason or "").strip():
        raise FinanceError("A reason is required.")
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status != Payment.VERIFIED:
            raise FinanceError("Only verified payments can be reversed.")
        original = payment.ledger_entry
        post_ledger(
            entry_type=LedgerEntry.REVERSAL, direction=LedgerEntry.OUT, amount=payment.amount, admission=payment.admission,
            reverses=original, method=payment.method, reference=payment.reference, created_by=user, approved_by=user,
            notes=f"Reversal of {original.txn_id}: {reason}",
        )
        payment.status = Payment.REVERSED
        payment.verification_note = f"{payment.verification_note}\nREVERSED: {reason}".strip()
        payment.save(update_fields=["status", "verification_note"])
        if payment.installment_id:
            inst = payment.installment
            inst.amount_paid = D(inst.amount_paid) - payment.amount
            inst.paid_date = None
            inst.status = inst.compute_status()
            inst.save()
            if inst.plan.status == "COMPLETED":
                inst.plan.status = "ACTIVE"
                inst.plan.save(update_fields=["status"])
        payment.admission.recompute_payment_status()
        receipt = getattr(payment, "receipt", None)
        if receipt is not None and receipt.status == "ISSUED":
            invoice_services.cancel_invoice(receipt, user, f"Payment reversed: {reason}")
        record_approval("payment", payment, user, "FOUNDER", "REVERSE", Payment.VERIFIED, Payment.REVERSED, reason,
                        label=f"{payment.admission.student.student_id} Rs.{payment.amount}")
        log_audit("PAYMENT_REVERSED", actor=user, obj=payment, comment=reason)
    return payment


# ----------------------------------------------------------------- refunds
def request_refund(*, admission, amount, reason, method, reference, evidence, user):
    if user.role not in (R.FOUNDER, R.FINANCE, R.MANAGER):
        raise FinanceError("You are not allowed to request refunds.")
    amount = q2(amount)
    refundable = admission.verified_received() - admission.refunded_total()
    pending = sum((r.amount for r in admission.refunds.filter(status=Refund.REQUESTED)), Decimal("0.00"))
    if amount <= 0 or amount > refundable - pending:
        raise FinanceError(f"Refund must be between 0 and the refundable balance (Rs. {refundable - pending}).")
    if not (reason or "").strip():
        raise FinanceError("A reason is required.")
    refund = Refund.objects.create(admission=admission, amount=amount, reason=reason, method=method, reference=reference or "",
                                   evidence=evidence, requested_by=user)
    record_approval("refund", refund, user, "REQUEST", "SUBMIT", "", Refund.REQUESTED, reason, label=admission.student.student_id)
    log_audit("REFUND_REQUESTED", actor=user, obj=refund, new={"amount": amount, "admission": admission.pk}, comment=reason)
    _internal_notify(user_emails(R.FOUNDER), f"Refund approval needed - {admission.student.student_id}", "Refund awaiting your approval",
                     [reason], [("Student ID", admission.student.student_id), ("Amount", f"Rs. {amount}"), ("Stage", "Refund requested"),
                                ("Next action", "Founder to approve or reject")], "/finance/refunds/", "REFUND", "refund", refund.pk,
                     admission.student.student_id)
    return refund


def decide_refund(refund_id, user, approve, note=""):
    from invoices import services as invoice_services

    if user.role != R.FOUNDER:
        raise FinanceError("Only the Founder can approve refunds.")
    with transaction.atomic():
        refund = Refund.objects.select_for_update().get(pk=refund_id)
        if refund.status != Refund.REQUESTED:
            raise FinanceError("This refund has already been decided.")
        if refund.requested_by_id == user.id:
            raise FinanceError("You cannot approve a refund you requested yourself.")
        if not approve and not (note or "").strip():
            raise FinanceError("A reason is required to reject a refund.")
        adm = Admission.objects.select_for_update().get(pk=refund.admission_id)
        if approve:
            if refund.amount > adm.verified_received() - adm.refunded_total():
                raise FinanceError("Refund exceeds the refundable balance.")
            refund.status = Refund.APPROVED
        else:
            refund.status = Refund.REJECTED
        refund.decided_by = user
        refund.decided_at = timezone.now()
        refund.decision_note = note
        refund.save()
        if approve:
            post_ledger(entry_type=LedgerEntry.REFUND, direction=LedgerEntry.OUT, amount=refund.amount, admission=adm, refund=refund,
                        method=refund.method, reference=refund.reference, created_by=refund.requested_by, approved_by=user,
                        document=refund.evidence, notes=f"Refund: {refund.reason}")
            fully_refunded = adm.refunded_total() >= adm.verified_received()
            if fully_refunded:
                adm.status = Admission.CANCELLED
                adm.save(update_fields=["status", "updated_at"])
                plan = getattr(adm, "emi_plan", None)
                if plan is not None:
                    plan.status = "CANCELLED"
                    plan.save(update_fields=["status"])
            adm.recompute_payment_status()
            invoice_services.issue_credit_note(refund, user)
        record_approval("refund", refund, user, "FOUNDER", "APPROVE" if approve else "REJECT", Refund.REQUESTED, refund.status, note,
                        label=adm.student.student_id)
        log_audit("REFUND_APPROVED" if approve else "REFUND_REJECTED", actor=user, obj=refund, comment=note)
        _internal_notify([refund.requested_by.email], f"Refund {refund.get_status_display().lower()} - {adm.student.student_id}",
                         f"Refund {refund.get_status_display().lower()}", [note] if note else [],
                         [("Student ID", adm.student.student_id), ("Amount", f"Rs. {refund.amount}"), ("Stage", refund.get_status_display())],
                         "/finance/refunds/", "REFUND", "refund", refund.pk, adm.student.student_id)
    return refund


# ---------------------------------------------------------------- expenses
def _expense_rows(expense, stage):
    return [("Expense ID", expense.expense_id), ("Amount", f"Rs. {expense.amount}"), ("Category", str(expense.category)),
            ("Stage", stage), ("Submitted by", str(expense.submitted_by))]


def submit_expense(expense, user):
    """Route a newly saved expense into the approval workflow according to organisation policy."""
    org = OrganizationSettings.load()
    old = expense.status
    if user.role == R.FOUNDER:
        expense.status = Expense.APPROVED
        expense.approved_by = user
        expense.approval_date = timezone.now()
        comment = "Submitted by the Founder (final authority) - auto-approved"
    elif org.expense_manager_required and user.role != R.MANAGER:
        expense.status = Expense.SUBMITTED
        comment = "Submitted for manager review"
    elif org.expense_founder_required:
        expense.status = Expense.MANAGER_APPROVED
        comment = "Submitted for Founder approval"
    else:
        expense.status = Expense.APPROVED
        comment = "Auto-approved by policy (no approvals required)"
        expense.approval_date = timezone.now()
    expense.save()
    record_approval("expense", expense, user, "SUBMIT", "SUBMIT", old, expense.status, comment, label=expense.expense_id)
    log_audit("EXPENSE_SUBMITTED", actor=user, obj=expense, new={"amount": expense.amount, "status": expense.status})
    if expense.status == Expense.SUBMITTED:
        _internal_notify(user_emails(R.MANAGER), f"Expense awaiting review - {expense.expense_id}", "Expense awaiting manager review", [expense.description],
                         _expense_rows(expense, "Manager review") + [("Next action", "Manager to approve or reject")], "/finance/expenses/queue/",
                         "EXPENSE", "expense", expense.pk, expense.expense_id)
    elif expense.status == Expense.MANAGER_APPROVED:
        _internal_notify(user_emails(R.FOUNDER), f"Expense awaiting approval - {expense.expense_id}", "Expense awaiting Founder approval", [expense.description],
                         _expense_rows(expense, "Founder approval") + [("Next action", "Founder to approve or reject")], "/finance/expenses/queue/",
                         "EXPENSE", "expense", expense.pk, expense.expense_id)
    return expense


def decide_expense(expense_id, user, approve, comment=""):
    org = OrganizationSettings.load()
    with transaction.atomic():
        expense = Expense.objects.select_for_update().get(pk=expense_id)
        if expense.submitted_by_id == user.id and user.role != R.FOUNDER:
            raise FinanceError("You cannot approve your own expense.")
        if expense.submitted_by_id == user.id:
            raise FinanceError("Founder-submitted expenses are auto-approved; nothing to decide.")
        if not approve and not (comment or "").strip():
            raise FinanceError("A reason is required to reject an expense.")
        old = expense.status
        if user.role == R.MANAGER and expense.status == Expense.SUBMITTED:
            expense.manager_reviewer = user
            if not approve:
                expense.status = Expense.REJECTED
            elif org.expense_founder_required:
                expense.status = Expense.MANAGER_APPROVED
            else:
                expense.status = Expense.APPROVED
                expense.approval_date = timezone.now()
            stage = "MANAGER"
        elif user.role == R.FOUNDER and expense.status in (Expense.MANAGER_APPROVED, Expense.SUBMITTED):
            if expense.status == Expense.SUBMITTED and org.expense_manager_required:
                raise FinanceError("This expense must be reviewed by the Manager first.")
            expense.approved_by = user
            expense.approval_date = timezone.now()
            expense.status = Expense.APPROVED if approve else Expense.REJECTED
            stage = "FOUNDER"
        else:
            raise FinanceError("You cannot act on this expense at its current stage.")
        expense.save()
        record_approval("expense", expense, user, stage, "APPROVE" if approve else "REJECT", old, expense.status, comment, label=expense.expense_id)
        log_audit("EXPENSE_APPROVED" if approve else "EXPENSE_REJECTED", actor=user, obj=expense, comment=comment)
        if expense.status == Expense.MANAGER_APPROVED:
            _internal_notify(user_emails(R.FOUNDER), f"Expense awaiting approval - {expense.expense_id}", "Expense awaiting Founder approval",
                             [expense.description], _expense_rows(expense, "Founder approval") + [("Next action", "Founder to approve or reject")],
                             "/finance/expenses/queue/", "EXPENSE", "expense", expense.pk, expense.expense_id)
        else:
            _internal_notify([expense.submitted_by.email], f"Expense {expense.get_status_display().lower()} - {expense.expense_id}",
                             f"Expense {expense.get_status_display().lower()}", [comment] if comment else [],
                             _expense_rows(expense, expense.get_status_display()) + ([("Next action", "Finance to record payment")] if expense.status == Expense.APPROVED else []),
                             f"/finance/expenses/{expense.pk}/", "EXPENSE", "expense", expense.pk, expense.expense_id)
    return expense


def mark_expense_paid(expense_id, user, paid_on=None):
    """Only an actual payment creates a cash outflow in the ledger."""
    if user.role not in (R.FOUNDER, R.FINANCE):
        raise FinanceError("Only Finance or the Founder can record expense payments.")
    with transaction.atomic():
        expense = Expense.objects.select_for_update().get(pk=expense_id)
        if expense.status != Expense.APPROVED:
            raise FinanceError("Only approved expenses can be paid.")
        if expense.payment_status == Expense.PAID:
            raise FinanceError("This expense is already marked as paid.")
        if expense.submitted_by_id == user.id and user.role != R.FOUNDER:
            raise FinanceError("Separation of duties: someone else must record payment of your own expense.")
        expense.payment_status = Expense.PAID
        expense.paid_on = paid_on or today()
        expense.paid_marked_by = user
        expense.save(update_fields=["payment_status", "paid_on", "paid_marked_by"])
        post_ledger(entry_type=LedgerEntry.EXPENSE, direction=LedgerEntry.OUT, amount=expense.amount, txn_date=expense.paid_on, expense=expense,
                    method=expense.method, reference=expense.reference, created_by=user, approved_by=expense.approved_by,
                    document=expense.receipt, notes=expense.description)
        log_audit("EXPENSE_PAID", actor=user, obj=expense, new={"amount": expense.amount, "paid_on": expense.paid_on})
    return expense


# ---------------------------------------------------- founder manual entries
def post_manual_entry(*, user, entry_type, direction, amount, method="", reference="", notes="", document=None, txn_date=None):
    """Founder-only: other authorised income or a documented adjustment. Never edits history - appends a new entry."""
    if user.role != R.FOUNDER:
        raise FinanceError("Only the Founder can post manual ledger entries.")
    if entry_type not in (LedgerEntry.OTHER_INCOME, LedgerEntry.ADJUSTMENT):
        raise FinanceError("Invalid entry type.")
    if not (notes or "").strip():
        raise FinanceError("A documented reason is required for manual entries.")
    amount = q2(amount)
    if amount <= 0:
        raise FinanceError("Amount must be greater than zero.")
    with transaction.atomic():
        entry = post_ledger(entry_type=entry_type, direction=direction, amount=amount, txn_date=txn_date, method=method, reference=reference,
                            created_by=user, approved_by=user, document=document, notes=notes)
        log_audit("LEDGER_MANUAL_ENTRY", actor=user, obj=entry, new={"type": entry_type, "direction": direction, "amount": amount}, comment=notes)
    return entry