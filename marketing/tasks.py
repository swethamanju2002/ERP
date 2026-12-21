from celery import shared_task

from . import jobs


@shared_task
def marketing_reminders_task():
    return jobs.run_daily()
