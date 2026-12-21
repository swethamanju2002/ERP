"""EMI schedule creation and the reminder engine."""
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal

from django.db import IntegrityError, transaction

from core import roles as R
from core.audit import log_audit
from core.emailing import notify_many, queue_email, site_url
from core.models import OrganizationSettings
from core.utils import TWO, D, add_months, q2, today

from .models import EMIInstallment, EMIPlan, ReminderLog


class EMIError(Exception):
    pass


def build_schedule(total, n, first_due, frequency="MONTHLY"):
    """Split `total` into n installments with Decimal math. Any rounding remainder is added to the LAST
    installment and returned explicitly (never silently dropped)."""
    total = q2(total)
    if n < 1:
        raise EMIError("At least one installment is required.")
    base = (total / n).quantize(TWO, rounding=ROUND_DOWN)
    rows = []
    for i in range(n):
        due = add_months(first_due, i) if frequency == "MONTHLY" else first_due + timedelta(days=7 * i)
        rows.append([due, base])
    remainder = total - base * n
    rows[-1][1] = rows[-1][1] + remainder
    return [(d, a) for d, a in rows], remainder


def validate_totals(initial, installment_amounts, final_fee):
    if q2(initial) + sum((q2(a) for a in installment_amounts), Decimal("0")) != q2(final_fee):
        raise EMIError("Initial payment plus installments must equal the final course fee.")


@transaction.atomic
def create_plan_from_admission(admission, user, approver=None):
    """Create the EMI plan + installments from the BDE's proposal (called at Founder approval)."""
    if hasattr(admission, "emi_plan"):
        return admission.emi_plan
    total_emi = q2(D(admission.final_fee) - D(admission.initial_amount))
    if total_emi <= 0:
        raise EMIError("No balance remains for an EMI plan.")
    n = admission.emi_installments
    first_due = admission.emi_first_due or add_months(admission.admission_date, 1)
    rows, remainder = build_schedule(total_emi, n, first_due, admission.emi_frequency)
    validate_totals(admission.initial_amount, [a for _, a in rows], admission.final_fee)
    plan = EMIPlan.objects.create(
        admission=admission, total_fee=admission.final_fee, initial_payment=admission.initial_amount, total_emi_amount=total_emi,
        installments_count=n, frequency=admission.emi_frequency, first_due_date=rows[0][0], final_due_date=rows[-1][0],
        rounding_adjustment=remainder, created_by=user, approved_by=approver or user,
    )
    for i, (due, amt) in enumerate(rows, 1):
        inst = EMIInstallment(plan=plan, number=i, due_date=due, amount_due=amt)
        inst.status = inst.compute_status()
        inst.save()
    log_audit("EMI_PLAN_CREATED", actor=user, obj=plan, new={"installments": n, "total": total_emi, "rounding_adjustment": remainder})
    return plan


@transaction.atomic
def update_schedule(plan, user, rows):
    """rows = [(installment, new_due_date, new_amount)]. Only installments with no payments may change;
    the grand total must still equal the plan's EMI total."""
    plan = EMIPlan.objects.select_for_update().get(pk=plan.pk)
    insts = {i.pk: i for i in plan.installments.select_for_update()}
    new_total = Decimal("0")
    for inst, due, amt in rows:
        cur = insts[inst.pk]
        amt = q2(amt)
        if (cur.amount_paid > 0 or cur.payments.exclude(status="REJECTED").exists()) and (cur.due_date != due or cur.amount_due != amt):
            raise EMIError(f"Installment #{cur.number} already has payments and cannot be changed.")
        if amt <= 0:
            raise EMIError("Installment amounts must be positive.")
        new_total += amt
    if new_total != plan.total_emi_amount:
        raise EMIError(f"Installments total Rs. {new_total} but the plan requires Rs. {plan.total_emi_amount}.")
    prev = {i.number: {"due": i.due_date, "amount": i.amount_due} for i in insts.values()}
    for inst, due, amt in rows:
        cur = insts[inst.pk]
        cur.due_date, cur.amount_due = due, q2(amt)
        cur.status = cur.compute_status()
        cur.save()
    plan.first_due_date = min(d for _, d, _ in rows)
    plan.final_due_date = max(d for _, d, _ in rows)
    plan.save(update_fields=["first_due_date", "final_due_date"])
    log_audit("EMI_SCHEDULE_EDITED", actor=user, obj=plan, previous=prev, new={i.number: {"due": d, "amount": a} for i, d, a in rows})
    return plan


# ----------------------------------------------------------------- reminders
def _reminder_key(delta_days, org):
    """delta_days = today - due_date. Returns the configured key that fires today, or None."""
    if delta_days <= 0:
        before = -delta_days
        if before in org.reminder_before_list:
            return "D0" if before == 0 else f"B{before}"
    elif delta_days in org.reminder_after_list:
        return f"A{delta_days}"
    return None


def _send_reminder(inst, key, org):
    adm = inst.plan.admission
    st = adm.student
    outstanding = inst.outstanding
    if key.startswith("A"):
        etype, heading = "EMI_OVERDUE", "EMI installment overdue"
        lead = f"Your installment #{inst.number} was due on {inst.due_date:%d %b %Y} and a balance remains unpaid."
    elif key == "D0":
        etype, heading = "EMI_DUE", "EMI installment due today"
        lead = f"Your installment #{inst.number} is due today."
    else:
        etype, heading = "EMI_UPCOMING", "Upcoming EMI installment"
        lead = f"Your installment #{inst.number} is due on {inst.due_date:%d %b %Y}."
    rows = [("Course", adm.course_name), ("Installment", f"#{inst.number} of {inst.plan.installments_count}"),
            ("Due date", f"{inst.due_date:%d %b %Y}"), ("Installment amount", f"Rs. {inst.amount_due}"),
            ("Already paid (verified)", f"Rs. {inst.amount_paid}"), ("Amount remaining", f"Rs. {outstanding}")]
    lines = [f"Dear {st.full_name},", lead, "If you have already paid, please share the payment reference with us so we can verify it."]
    queue_email(to=st.email, subject=f"{heading} - {adm.course_name}", heading=heading, lines=lines, rows=rows, email_type=etype,
                related_type="installment", related_id=inst.pk, related_label=st.student_id, student_facing=True)
    internal_rows = rows + [("Student ID", st.student_id), ("Student", st.full_name), ("Stage", heading), ("Next action", "Follow up and verify payment")]
    recipients = [org.admin_email]
    if key.startswith("A") and adm.bde.email:
        recipients.append(adm.bde.email)
    notify_many(recipients, subject=f"[EMI] {heading} - {st.student_id} #{inst.number}", heading=heading,
                lines=[f"{st.full_name} - installment #{inst.number}: Rs. {outstanding} outstanding."], rows=internal_rows,
                action_url=site_url(f"/emi/installments/{inst.pk}/"), action_label="Open installment", email_type=etype,
                related_type="installment", related_id=inst.pk, related_label=st.student_id)


def process_reminder(installment_id, key, on=None):
    """Re-check the latest DB state, then send, suppress or skip. Returns SENT / SUPPRESSED / DUPLICATE."""
    org = OrganizationSettings.load()
    on = on or today()
    try:
        with transaction.atomic():
            inst = EMIInstallment.objects.select_for_update().select_related("plan__admission__student", "plan__admission__bde").get(pk=installment_id)
            if ReminderLog.objects.filter(installment=inst, reminder_key=key).exists():
                return "DUPLICATE"
            status = inst.refresh(on=on)
            if inst.plan.status != EMIPlan.ACTIVE:
                ReminderLog.objects.create(installment=inst, reminder_key=key, scheduled_for=on, outcome=ReminderLog.SUPPRESSED, detail="EMI plan is not active")
                return "SUPPRESSED"
            if status == EMIInstallment.PAID:
                ReminderLog.objects.create(installment=inst, reminder_key=key, scheduled_for=on, outcome=ReminderLog.SUPPRESSED,
                                           detail="Installment fully paid and verified")
                return "SUPPRESSED"
            if status == EMIInstallment.VERIFICATION_PENDING and not org.remind_during_verification:
                ReminderLog.objects.create(installment=inst, reminder_key=key, scheduled_for=on, outcome=ReminderLog.SUPPRESSED,
                                           detail="Payment reported and awaiting verification", amount_outstanding=inst.outstanding)
                notify_many([org.admin_email], subject=f"[EMI] Payment awaiting verification - {inst.plan.admission.student.student_id} #{inst.number}",
                            heading="Payment verification pending", lines=["A reported EMI payment is awaiting verification; reminder suppressed."],
                            rows=[("Student ID", inst.plan.admission.student.student_id), ("Installment", f"#{inst.number}"),
                                  ("Outstanding", f"Rs. {inst.outstanding}"), ("Next action", "Verify the payment")],
                            action_url=site_url("/finance/payments/"), action_label="Open verification queue", email_type="PAYMENT_VERIFICATION",
                            related_type="installment", related_id=inst.pk, related_label=inst.plan.admission.student.student_id)
                return "SUPPRESSED"
            _send_reminder(inst, key, org)
            ReminderLog.objects.create(installment=inst, reminder_key=key, scheduled_for=on, outcome=ReminderLog.SENT,
                                       detail=f"Reminder queued ({status})", amount_outstanding=inst.outstanding)
            return "SENT"
    except IntegrityError:
        return "DUPLICATE"  # a parallel worker already handled this reminder


def run_reminders(on=None):
    on = on or today()
    org = OrganizationSettings.load()
    result = {"SENT": 0, "SUPPRESSED": 0, "DUPLICATE": 0}
    qs = EMIInstallment.objects.filter(plan__status=EMIPlan.ACTIVE).exclude(status=EMIInstallment.PAID)
    for inst in qs.select_related("plan"):
        key = _reminder_key((on - inst.due_date).days, org)
        if key:
            result[process_reminder(inst.pk, key, on)] += 1
    return result


def refresh_all_statuses(on=None):
    n = 0
    for inst in EMIInstallment.objects.filter(plan__status=EMIPlan.ACTIVE).exclude(status=EMIInstallment.PAID):
        before = inst.status
        if inst.refresh(on=on) != before:
            n += 1
    return n
