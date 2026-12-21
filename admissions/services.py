"""Admission workflow: BDE submit -> Manager review -> Founder final approval -> invoice + emails + EMI."""
from django.db import transaction
from django.utils import timezone

from core import roles as R
from core.audit import log_audit, record_approval
from core.emailing import notify_many, queue_email, site_url, user_emails
from core.models import OrganizationSettings
from core.utils import D

from .models import Admission


class WorkflowError(Exception):
    pass


def _rows(adm, stage, nxt):
    return [("Student ID", adm.student.student_id), ("Student", adm.student.full_name), ("Course", adm.course_name),
            ("Final fee", f"Rs. {adm.final_fee}"), ("Amount claimed received", f"Rs. {adm.initial_amount}"),
            ("Stage", stage), ("Next action", nxt)]


def _head_email(adm):
    team = adm.bde.team
    return [team.head.email] if team and team.head and team.head.email else []


def submit_admission(admission_id, user):
    from invoices import services as invoice_services

    with transaction.atomic():
        adm = Admission.objects.select_for_update().get(pk=admission_id)
        if adm.bde_id != user.id:
            raise WorkflowError("You can only submit your own admissions.")
        if adm.status not in Admission.EDITABLE:
            raise WorkflowError("This admission has already been submitted.")
        if adm.initial_amount > 0:
            if not adm.payment_method:
                raise WorkflowError("Select the payment method for the initial amount.")
            if adm.payment_method != "CASH" and not adm.payment_reference:
                raise WorkflowError("A payment reference is required for non-cash payments.")
        if adm.emi_applicable and adm.final_fee - adm.initial_amount <= 0:
            raise WorkflowError("EMI is not possible when no balance remains.")
        old = adm.status
        adm.status = Admission.MANAGER_REVIEW
        adm.submitted_at = timezone.now()
        adm.save()
        # Initial payment is recorded as REPORTED (never income until verified by Founder/Finance).
        from finance import services as fin
        from finance.models import Payment

        # A resubmission after "correction required" supersedes the earlier, still-unverified claim.
        Payment.objects.filter(admission=adm, is_initial=True, status=Payment.REPORTED).update(
            status=Payment.REJECTED, verification_note="Superseded by resubmission")
        if adm.initial_amount > 0 and not adm.payments.filter(is_initial=True, status=Payment.VERIFIED).exists():
            try:
                fin.report_payment(admission=adm, amount=adm.initial_amount, method=adm.payment_method, reference=adm.payment_reference,
                                   paid_on=adm.payment_date, proof=adm.payment_proof, user=user, is_initial=True)
            except fin.FinanceError as exc:
                raise WorkflowError(str(exc))
        # Automatic DRAFT invoice (manual editing possible before the Founder issues it).
        invoice_services.ensure_draft_invoice(adm, user)
        record_approval("admission", adm, user, "BDE", "SUBMIT", old, adm.status, "", label=adm.student.student_id)
        log_audit("ADMISSION_SUBMITTED", actor=user, obj=adm, new={"fee": adm.final_fee, "initial": adm.initial_amount})
        if user.role == R.FOUNDER:  # the Founder is the final authority: no review / approval cycle for their own admissions
            adm.status = Admission.FOUNDER_PENDING
            adm.save(update_fields=["status"])
        else:
            notify_many(user_emails(R.MANAGER), subject=f"Admission awaiting review - {adm.student.student_id}", heading="Admission awaiting manager review",
                        lines=[f"{user} submitted a new admission."], rows=_rows(adm, "Manager review", "Manager to approve, reject or request correction"),
                        action_url=site_url(f"/admissions/{adm.pk}/"), action_label="Review admission", email_type="ADMISSION_SUBMITTED",
                        related_type="admission", related_id=adm.pk, related_label=adm.student.student_id)
            notify_many([user.email] + _head_email(adm), subject=f"Admission submitted - {adm.student.student_id}", heading="Admission submitted",
                        lines=["Your submission is now with the Manager."], rows=_rows(adm, "Manager review", "Wait for manager decision"),
                        action_url=site_url(f"/admissions/{adm.pk}/"), action_label="View admission", email_type="ADMISSION_SUBMITTED",
                        related_type="admission", related_id=adm.pk, related_label=adm.student.student_id)
    if user.role == R.FOUNDER:
        adm = founder_decision(adm.pk, user, "APPROVE", "Created by the Founder - approved automatically", discount_ok=True, confirm_received=True)
    return adm


def manager_decision(admission_id, user, decision, comment=""):
    if user.role != R.MANAGER:
        raise WorkflowError("Only a Manager can perform the manager review.")
    comment = (comment or "").strip()
    if decision in ("REJECT", "CORRECTION") and not comment:
        raise WorkflowError("A reason / comment is required.")
    with transaction.atomic():
        adm = Admission.objects.select_for_update().get(pk=admission_id)
        if adm.status != Admission.MANAGER_REVIEW:
            raise WorkflowError("This admission is not waiting for manager review.")
        old = adm.status
        adm.manager_reviewer = user
        if decision == "APPROVE":
            adm.status = Admission.FOUNDER_PENDING
        elif decision == "REJECT":
            adm.status = Admission.REJECTED
        elif decision == "CORRECTION":
            adm.status = Admission.CORRECTION
        else:
            raise WorkflowError("Unknown decision.")
        adm.save()
        record_approval("admission", adm, user, "MANAGER", decision, old, adm.status, comment, label=adm.student.student_id)
        log_audit("MANAGER_" + decision, actor=user, obj=adm, comment=comment)
        label = {"APPROVE": "approved by Manager", "REJECT": "rejected by Manager", "CORRECTION": "returned for correction"}[decision]
        etype = {"APPROVE": "MANAGER_APPROVED", "REJECT": "MANAGER_REJECTED", "CORRECTION": "CORRECTION_REQUESTED"}[decision]
        if decision == "APPROVE":
            notify_many(user_emails(R.FOUNDER), subject=f"Final approval needed - {adm.student.student_id}", heading="Admission awaiting your final approval",
                        lines=[f"Manager {user} approved this admission."] + ([f"Manager comment: {comment}"] if comment else []),
                        rows=_rows(adm, "Founder final approval", "Founder to approve, reject or return"), action_url=site_url("/admissions/founder/"),
                        action_label="Open Founder Approval Center", email_type=etype, related_type="admission", related_id=adm.pk,
                        related_label=adm.student.student_id)
        notify_many([adm.bde.email] + _head_email(adm), subject=f"Admission {label} - {adm.student.student_id}", heading=f"Admission {label}",
                    lines=[comment] if comment else [],
                    rows=_rows(adm, adm.get_status_display(), "Founder final approval" if decision == "APPROVE" else "Correct and resubmit" if decision == "CORRECTION" else "None"),
                    action_url=site_url(f"/admissions/{adm.pk}/"), action_label="View admission", email_type=etype,
                    related_type="admission", related_id=adm.pk, related_label=adm.student.student_id)
    return adm


def founder_decision(admission_id, user, decision, comment="", discount_ok=False, confirm_received=False):
    """Final approval. On APPROVE: finalise, create EMI plan, activate the invoice, notify the student."""
    from emi import services as emi_services
    from invoices import services as invoice_services

    if user.role != R.FOUNDER:
        raise WorkflowError("Only the Founder can give final approval.")
    comment = (comment or "").strip()
    if decision in ("REJECT", "CORRECTION") and not comment:
        raise WorkflowError("A reason / comment is required.")
    org = OrganizationSettings.load()
    with transaction.atomic():
        adm = Admission.objects.select_for_update().get(pk=admission_id)
        if adm.status not in (Admission.FOUNDER_PENDING, Admission.MANAGER_REVIEW):  # the Founder may also decide in place of the Manager
            raise WorkflowError("This admission is not waiting for Founder approval (it may already be finalised).")
        old = adm.status
        if decision == "APPROVE":
            if adm.discount_exceeds_limit(org):
                if not discount_ok:
                    raise WorkflowError(f"Discount of {adm.discount_percent()}% exceeds the {org.max_discount_percent}% limit. "
                                        "Tick 'I authorize this discount' to approve.")
                adm.discount_authorized_by = user
            if adm.initial_amount > 0 and org.require_receipt_confirmation and not confirm_received:
                raise WorkflowError("Confirm that the initial payment has actually been received (tick the confirmation box) before approving.")
            adm.status = Admission.APPROVED
            adm.founder_approver = user
            adm.approved_at = timezone.now()
        elif decision == "REJECT":
            adm.status, adm.founder_approver = Admission.REJECTED, user
        elif decision == "CORRECTION":
            adm.status = Admission.CORRECTION
        else:
            raise WorkflowError("Unknown decision.")
        adm.save()
        record_approval("admission", adm, user, "FOUNDER", decision, old, adm.status, comment, label=adm.student.student_id)
        log_audit("FOUNDER_" + decision, actor=user, obj=adm, comment=comment)
        st = adm.student
        if decision == "APPROVE":
            if adm.emi_applicable and not hasattr(adm, "emi_plan"):
                emi_services.create_plan_from_admission(adm, adm.bde, approver=user)
            reported = adm.payments.filter(is_initial=True, status="REPORTED").first()
            if confirm_received and reported is not None:
                # Founder confirms real receipt: post the ledger entry and issue the receipt BEFORE the invoice,
                # so the invoice shows the verified amount received.
                from finance import services as fin

                try:
                    fin.verify_payment(reported.pk, user, "Receipt confirmed by Founder at final approval")
                except fin.FinanceError as exc:
                    raise WorkflowError(str(exc))
            inv = adm.invoices.filter(doc_type="FEE_INVOICE", status="DRAFT", replaces__isnull=True).first() or invoice_services.ensure_draft_invoice(adm, user)
            if inv is not None and inv.status == "DRAFT":
                # Founder's final approval of the admission issues the (possibly manually-edited) invoice
                # and emails it to the student. Founder may instead edit it first via the invoice page
                # BEFORE approving; see README "Invoice generation flow".
                invoice_services.issue_invoice(inv, user)
            queue_email(to=st.email, subject=f"Admission confirmed - {adm.course_name}", heading="Your admission is confirmed",
                        lines=[f"Dear {st.full_name}, your admission for {adm.course_name} has been approved. Welcome to {org.org_name}!",
                               "Your fee invoice has been sent in a separate email." + (" Your EMI schedule will be shared through reminders before each due date." if adm.emi_applicable else "")],
                        rows=[("Student ID", st.student_id), ("Course", adm.course_name), ("Batch", adm.batch_name or "-")],
                        email_type="FOUNDER_APPROVED", related_type="admission", related_id=adm.pk, related_label=st.student_id, student_facing=True)
            if adm.initial_amount > 0 and adm.payments.filter(status="REPORTED").exists():  # not confirmed at approval
                notify_many(user_emails(R.FOUNDER, R.FINANCE), subject=f"Verify initial payment - {st.student_id}", heading="Initial payment needs verification",
                            lines=["Confirm the money has actually been received (cash/bank/UPI statement), then verify."],
                            rows=_rows(adm, "Payment verification", "Verify or reject the payment"), action_url=site_url("/finance/payments/"),
                            action_label="Open verification queue", email_type="PAYMENT_VERIFICATION", related_type="admission", related_id=adm.pk,
                            related_label=st.student_id)
        label = {"APPROVE": "approved by the Founder", "REJECT": "rejected by the Founder", "CORRECTION": "returned for correction by the Founder"}[decision]
        etype = {"APPROVE": "FOUNDER_APPROVED", "REJECT": "FOUNDER_REJECTED", "CORRECTION": "CORRECTION_REQUESTED"}[decision]
        notify_many([adm.bde.email, adm.manager_reviewer.email if adm.manager_reviewer else ""] + _head_email(adm),
                    subject=f"Admission {label} - {st.student_id}", heading=f"Admission {label}", lines=[comment] if comment else [],
                    rows=_rows(adm, adm.get_status_display(), "Collect/verify payment" if decision == "APPROVE" else "Correct and resubmit" if decision == "CORRECTION" else "None"),
                    action_url=site_url(f"/admissions/{adm.pk}/"), action_label="View admission", email_type=etype, related_type="admission",
                    related_id=adm.pk, related_label=st.student_id)
    if decision == "APPROVE":
        from targets.services import evaluate_targets

        transaction.on_commit(evaluate_targets)
    return adm


def cancel_admission(admission_id, user, reason):
    """BDE (own, before approval) or Founder may cancel an admission that has not been finalised."""
    reason = (reason or "").strip()
    if not reason:
        raise WorkflowError("A reason is required to cancel.")
    with transaction.atomic():
        adm = Admission.objects.select_for_update().get(pk=admission_id)
        if not (user.role == R.FOUNDER or (user.role in R.ADMISSION_CREATORS and adm.bde_id == user.id)):
            raise WorkflowError("You cannot cancel this admission.")
        if adm.status not in (Admission.DRAFT, Admission.CORRECTION, Admission.MANAGER_REVIEW, Admission.FOUNDER_PENDING):
            raise WorkflowError("Only admissions that are not yet approved can be cancelled. Use the refund workflow for approved ones.")
        old = adm.status
        adm.status = Admission.CANCELLED
        adm.save()
        adm.payments.filter(status="REPORTED").update(status="REJECTED", verification_note="Admission cancelled")
        adm.invoices.filter(status="DRAFT").delete()
        adm.recompute_payment_status()
        record_approval("admission", adm, user, "FOUNDER" if user.role == R.FOUNDER else "BDE", "CANCEL", old, adm.status, reason,
                        label=adm.student.student_id)
        log_audit("ADMISSION_CANCELLED", actor=user, obj=adm, comment=reason)
    return adm