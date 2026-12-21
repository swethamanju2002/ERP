from celery import shared_task

from . import services


@shared_task
def process_emi_reminders():
    """Daily (09:00 Asia/Kolkata): send configured reminders; paid installments are suppressed and logged."""
    return services.run_reminders()


@shared_task
def refresh_installment_statuses():
    """Daily (00:30): roll Upcoming -> Due Today -> Overdue."""
    return services.refresh_all_statuses()
