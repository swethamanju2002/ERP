from celery import shared_task

from .internships import send_internship_reminders


@shared_task
def internship_reminders_task():
    return send_internship_reminders()