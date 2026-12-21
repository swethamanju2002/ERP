"""Email queueing, rendering and delivery with a database log.

Status honesty: SENT means the SMTP server accepted the message. DELIVERED is reserved for provider
confirmation (webhook) and is never set automatically by this code.
"""
import logging
import os

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from .models import EmailLog, OrganizationSettings, private_storage

log = logging.getLogger(__name__)


def site_url(path=""):
    return f"{settings.SITE_URL}{path}"


def user_emails(*role_names):
    from django.contrib.auth import get_user_model

    qs = get_user_model().objects.filter(is_active=True, role__in=role_names).exclude(email="")
    return list(qs.values_list("email", flat=True))


def _dispatch(pk):
    from .tasks import send_email_task

    try:
        send_email_task.delay(pk)
    except Exception:  # broker down -> deliver synchronously so nothing is lost
        log.exception("Celery dispatch failed; delivering email %s synchronously", pk)
        deliver_email(pk)


def queue_email(*, to, subject, heading, lines=(), rows=(), action_url="", action_label="", email_type="GENERAL",
                related_type="", related_id="", related_label="", attachments=None, student_facing=False, cc=(), body_text=None, body_html=None, headers=None):
    """Create an EmailLog row and hand delivery to Celery after the surrounding transaction commits."""
    if not to:
        return None
    org = OrganizationSettings.load()
    ctx = {
        "org": org, "heading": heading, "lines": list(lines), "rows": list(rows),
        "action_url": action_url, "action_label": action_label, "student_facing": student_facing,
    }
    cc = [c.strip() for c in cc if c and c.strip() and c.strip().lower() != to.strip().lower()]
    entry = EmailLog.objects.create(
        recipient=to, cc=",".join(cc), headers=headers or {}, email_type=email_type, related_type=related_type, related_id=str(related_id),
        related_label=related_label, subject=subject[:255],
        body_text=body_text if body_text is not None else render_to_string("emails/generic.txt", ctx),
        body_html=body_html if body_html is not None else render_to_string("emails/generic.html", ctx),
        attachments=attachments or [],
    )
    transaction.on_commit(lambda: _dispatch(entry.pk))
    return entry


def notify_many(recipients, **kwargs):
    """Queue the same email for several distinct addresses."""
    seen = set()
    entries = []
    for addr in recipients:
        key = (addr or "").strip().lower()
        if key and key not in seen:
            seen.add(key)
            entries.append(queue_email(to=addr.strip(), **kwargs))
    return entries


def deliver_email(pk):
    """Send one queued/failed email. Claim-by-update makes concurrent workers safe (no double sends)."""
    claimed = EmailLog.objects.filter(pk=pk, status__in=[EmailLog.QUEUED, EmailLog.FAILED]).update(
        status=EmailLog.SENDING, last_attempt_at=timezone.now()
    )
    if not claimed:
        return False
    entry = EmailLog.objects.get(pk=pk)
    entry.attempt_count += 1
    try:
        msg = EmailMultiAlternatives(entry.subject, entry.body_text, settings.DEFAULT_FROM_EMAIL, [entry.recipient],
                                     cc=[c for c in entry.cc.split(",") if c], headers=entry.headers or None)
        msg.attach_alternative(entry.body_html, "text/html")
        for att in entry.attachments:
            with private_storage.open(att["path"], "rb") as fh:
                name = att.get("name") or os.path.basename(att["path"])
                mime = "application/pdf" if name.lower().endswith(".pdf") else (
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if name.lower().endswith(".xlsx") else "application/octet-stream")
                msg.attach(name, fh.read(), mime)
        msg.send(fail_silently=False)
    except Exception as exc:
        entry.status = EmailLog.FAILED
        entry.error_details = f"{exc.__class__.__name__}: {exc}"[:2000]
        entry.save(update_fields=["status", "error_details", "attempt_count"])
        log.warning("Email %s failed: %s", pk, exc)
        return False
    entry.status = EmailLog.SENT
    entry.sent_at = timezone.now()
    entry.error_details = ""
    entry.save(update_fields=["status", "sent_at", "error_details", "attempt_count"])
    return True