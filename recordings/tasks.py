from celery import shared_task

from . import services


@shared_task
def monthly_archive_task():
    arc = services.archive_previous_month()
    return arc.pk if arc else None


@shared_task
def retention_task():
    return services.apply_retention()
