from django.core.management.base import BaseCommand, CommandError

from reports import archive
from reports.models import MonthlyArchive


class Command(BaseCommand):
    help = "Generate the monthly archive (XLSX + PDF), store it and email it to the admin email. Default: previous month."

    def add_arguments(self, parser):
        parser.add_argument("--month", help="YYYY-MM (default: previous month)")
        parser.add_argument("--force", action="store_true", help="Create a new version even if one already exists")

    def handle(self, *args, **opts):
        if opts["month"]:
            try:
                y, m = [int(x) for x in opts["month"].split("-")]
                assert 1 <= m <= 12
            except Exception:
                raise CommandError("Use --month YYYY-MM")
        else:
            y, m = archive.previous_month()
        if MonthlyArchive.objects.filter(year=y, month=m).exists() and not opts["force"]:
            self.stdout.write(f"Archive for {y}-{m:02d} already exists (use --force for a new version).")
            return
        arc = archive.generate_archive(y, m)
        self.stdout.write(self.style.SUCCESS(f"Generated {arc}; emailed to: {arc.emailed_to}"))
