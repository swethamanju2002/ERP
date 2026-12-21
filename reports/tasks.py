from celery import shared_task

from core.models import OrganizationSettings

from . import archive
from .models import MonthlyArchive


@shared_task
def monthly_archive_task(year=None, month=None, force=False):
    """1st of every month 06:00 IST: archive the PREVIOUS month and email it to the admin email."""
    if not OrganizationSettings.load().monthly_archive_enabled and not force:
        return "disabled"
    if not year or not month:
        year, month = archive.previous_month()
    if MonthlyArchive.objects.filter(year=year, month=month).exists() and not force:
        return "already-generated"
    arc = archive.generate_archive(year, month)
    return f"generated {arc}"
