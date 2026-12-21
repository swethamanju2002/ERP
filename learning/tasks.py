from celery import shared_task

from . import r5_services


@shared_task
def absence_check_task():
    return r5_services.check_absences()
