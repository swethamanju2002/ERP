from celery import shared_task
from django.conf import settings

from .emailing import deliver_email
from .models import EmailLog


@shared_task
def send_email_task(pk):
    return deliver_email(pk)


@shared_task
def retry_failed_emails():
    """Retry temporary failures (called by Celery Beat every 15 minutes)."""
    retried = 0
    for pk in EmailLog.objects.filter(status=EmailLog.FAILED, attempt_count__lt=settings.EMAIL_MAX_ATTEMPTS).values_list("pk", flat=True)[:200]:
        deliver_email(pk)
        retried += 1
    return retried
