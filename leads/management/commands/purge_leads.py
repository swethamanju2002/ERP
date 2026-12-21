"""Delete ALL lead data (leads, their activity timeline, upload batches).

    python manage.py purge_leads            -> only shows what WOULD be deleted (nothing is changed)
    python manage.py purge_leads --yes      -> really deletes

Admissions created from leads are kept (they only lose the link to the lead). Call recordings are tied to leads, so if any exist the
command stops, unless you add --include-recordings (then those recording rows AND their audio files are deleted too).
Take a database backup first - this cannot be undone.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from leads.models import Lead, LeadActivity, LeadBatch


class Command(BaseCommand):
    help = "Delete all leads, lead activity and lead upload batches (dry-run unless --yes)."

    def add_arguments(self, parser):
        parser.add_argument("--yes", action="store_true", help="Really delete (without it nothing is changed).")
        parser.add_argument("--include-recordings", action="store_true", help="Also delete call recordings (rows and files) that belong to leads.")

    def handle(self, *args, **opts):
        from recordings.models import CallRecording

        counts = {"Leads": Lead.objects.count(), "Lead activity entries": LeadActivity.objects.count(), "Upload batches": LeadBatch.objects.count(),
                  "Call recordings linked to leads": CallRecording.objects.count()}
        for k, v in counts.items():
            self.stdout.write(f"  {k}: {v}")
        if counts["Call recordings linked to leads"] and not opts["include_recordings"]:
            raise CommandError("Call recordings exist for these leads. Add --include-recordings to delete them as well (or keep the leads).")
        if not opts["yes"]:
            self.stdout.write(self.style.WARNING("Dry run - nothing deleted. Run again with --yes to delete."))
            return
        with transaction.atomic():
            if opts["include_recordings"]:
                for rec in CallRecording.objects.all():
                    if rec.file:
                        rec.file.delete(save=False)
                    rec.delete()
            LeadActivity.objects.all().delete()
            Lead.objects.all().delete()
            LeadBatch.objects.all().delete()
        self.stdout.write(self.style.SUCCESS("All lead data deleted."))