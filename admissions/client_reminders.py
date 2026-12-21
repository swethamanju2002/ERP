"""Daily reminders for client instalments (same B3/B1/D0/A1/A3/A7 schedule as student EMI; configured in Organization Settings)."""
from django.db import IntegrityError, transaction

from core.emailing import notify_many, queue_email, site_url
from core.models import OrganizationSettings
from core.notifications import notify
from core.utils import today
from emi.services import _reminder_key

from .models import Client, ClientInstallment, ClientReminderLog


def _send(inst, key, org):
    c = inst.client
    if key.startswith("A"):
        etype, heading, lead = "CLIENT_INSTALMENT_OVERDUE", "Instalment overdue", f"Instalment #{inst.number} was due on {inst.due_date:%d %b %Y} and is still unpaid."
    elif key == "D0":
        etype, heading, lead = "CLIENT_INSTALMENT_DUE", "Instalment due today", f"Instalment #{inst.number} is due today."
    else:
        etype, heading, lead = "CLIENT_INSTALMENT_UPCOMING", "Upcoming instalment", f"Instalment #{inst.number} is due on {inst.due_date:%d %b %Y}."
    rows = [("Project", c.project_title), ("Instalment", f"#{inst.number} of {c.installments.count()}"), ("Due date", f"{inst.due_date:%d %b %Y}"), ("Amount outstanding", f"Rs. {inst.outstanding}")]
    queue_email(to=c.email, subject=f"{heading} - {c.project_title}", heading=heading,
                lines=[f"Dear {c.contact_person or c.name},", lead, "If you have already paid, please share the payment reference with us."], rows=rows,
                email_type=etype, related_type="client_installment", related_id=inst.pk, related_label=c.client_code, student_facing=True)
    notify_many([org.admin_email], subject=f"[Client] {heading} - {c.client_code} #{inst.number}", heading=heading,
                lines=[f"{c.name} - instalment #{inst.number}: Rs. {inst.outstanding} unpaid."], rows=rows + [("Client", c.name)],
                action_url=site_url(f"/admissions/clients/{c.pk}/"), action_label="Open client", email_type=etype,
                related_type="client_installment", related_id=inst.pk, related_label=c.client_code)
    if key.startswith("A") or key == "D0":
        notify(c.created_by, f"{heading}: {c.name}", f"Instalment #{inst.number} - Rs. {inst.outstanding}", url=f"/admissions/clients/{c.pk}/", kind="CLIENT")


def run_client_reminders(on=None):
    on = on or today()
    org = OrganizationSettings.load()
    sent = skipped = 0
    qs = ClientInstallment.objects.filter(paid_on__isnull=True, client__status=Client.APPROVED).select_related("client", "client__created_by")
    for inst in qs:
        key = _reminder_key((on - inst.due_date).days, org)
        if not key:
            continue
        try:
            with transaction.atomic():
                ClientReminderLog.objects.create(installment=inst, reminder_key=key)
                _send(inst, key, org)
            sent += 1
        except IntegrityError:
            skipped += 1  # already sent today / earlier
    return {"sent": sent, "already_sent": skipped}