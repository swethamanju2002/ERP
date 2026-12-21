from celery import shared_task

from . import services


@shared_task
def followup_digest_task():
    return services.send_followup_digests()
