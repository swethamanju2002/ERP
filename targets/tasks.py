from celery import shared_task

from . import services


@shared_task
def evaluate_targets_task():
    """Daily 18:00 IST: send achieved / warning / missed target emails (idempotent)."""
    return services.evaluate_targets()
