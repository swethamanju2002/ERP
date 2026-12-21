from celery import shared_task

from . import services


@shared_task
def overdue_notices_task():
    return services.send_overdue_notices()
