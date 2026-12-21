"""Run every scheduled job once, without Celery/Redis. Put this in cron (or the PythonAnywhere task scheduler) daily.

    python manage.py run_daily_jobs

It is safe to run more than once a day: EMI reminders, target emails and monthly archives are all idempotent.
"""
from django.core.management.base import BaseCommand

from core.models import OrganizationSettings
from core.utils import today
from emi import services as emi
from reports import archive
from reports.models import MonthlyArchive
from targets import services as targets


class Command(BaseCommand):
    help = "Refresh EMI statuses, send EMI reminders, evaluate targets (achieved/warning/missed emails), retry failed emails, and create last month's archive if missing."

    def handle(self, *args, **opts):
        from core.tasks import retry_failed_emails

        self.stdout.write(f"EMI statuses changed: {emi.refresh_all_statuses()}")
        self.stdout.write(f"EMI reminders: {emi.run_reminders()}")
        from admissions.client_reminders import run_client_reminders

        self.stdout.write(f"Client instalment reminders: {run_client_reminders()}")
        self.stdout.write(f"Target emails: {targets.evaluate_targets()}")
        self.stdout.write(f"Failed emails retried: {retry_failed_emails()}")
        from hr import services as hr_services

        self.stdout.write(f"Forgotten check-outs closed: {hr_services.close_stale_sessions()}")
        from taskboard.services import send_overdue_notices

        n1, n2 = send_overdue_notices()
        self.stdout.write(f"Overdue task emails: {n1} reminders, {n2} escalations")
        from accounts.internships import send_internship_reminders

        self.stdout.write(f"Internship-ending reminders: {send_internship_reminders()}")
        from marketing.jobs import run_daily as marketing_daily

        self.stdout.write(f"Marketing reminders created: {marketing_daily()}")
        from leads.services import send_followup_digests

        self.stdout.write(f"Lead follow-up digests sent: {send_followup_digests()}")
        from hr.services import run_lunch_alerts
        from learning.r5_services import check_absences
        from meetings.services import send_reminders
        from recordings import services as rec

        self.stdout.write(f"Lunch alerts raised: {run_lunch_alerts()}")
        created, held = check_absences()
        self.stdout.write(f"Student absence alerts: {created} sent, {held} held back for a pending leave request")
        self.stdout.write(f"Meeting reminders: {send_reminders()}")
        arc = rec.archive_previous_month()
        self.stdout.write(f"Call-recording archive: {arc if arc else 'nothing to archive'}{' (' + arc.status + ')' if arc else ''}")
        self.stdout.write("Call recordings deleted after verified archive: %s, skipped: %s" % rec.apply_retention())
        if OrganizationSettings.load().monthly_archive_enabled:
            y, m = archive.previous_month()
            if not MonthlyArchive.objects.filter(year=y, month=m).exists():
                arc = archive.generate_archive(y, m)
                self.stdout.write(f"Monthly archive {arc} created and emailed to {arc.emailed_to}")
            else:
                self.stdout.write(f"Monthly archive for {y}-{m:02d} already exists")