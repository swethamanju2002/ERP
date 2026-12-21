from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import User
from core import roles as R

DEMO_USERNAMES = ["founder", "manager", "bdehead", "bde1", "bde2", "finance", "techadmin", "hr", "trainer", "emp1", "techlead", "dev1", "intern1", "testlead", "tester1", "trainerlead",
                  "officeadmin", "mktlead", "teamlead", "dme1", "mktintern", "student1"]  # exactly the accounts `seed_demo` creates


class Command(BaseCommand):
    help = ("Remove the demo accounts created by `seed_demo`. Safe by default: nothing happens without --yes, the last active Founder is never removed, "
            "and demo users that already own records are DISABLED instead of deleted.")

    def add_arguments(self, parser):
        parser.add_argument("--yes", action="store_true", help="Actually delete (otherwise only lists what would happen).")
        parser.add_argument("--keep", nargs="*", default=[], help="Usernames to keep (e.g. your own accounts).")
        parser.add_argument("--username", nargs="*", default=[], help="Extra usernames to remove besides the standard demo list.")

    def handle(self, *args, **opts):
        names = [n for n in DEMO_USERNAMES + list(opts["username"]) if n not in opts["keep"]]
        users = list(User.objects.filter(username__in=names))
        if not users:
            self.stdout.write("No demo users found.")
            return
        for u in users:
            others = User.objects.filter(role=R.FOUNDER, is_active=True).exclude(pk=u.pk).exclude(username__in=names).count()
            if u.role == R.FOUNDER and others == 0:
                self.stdout.write(self.style.WARNING(f"SKIP {u.username}: it is the only remaining Founder (create your own Founder first)."))
                continue
            if not opts["yes"]:
                self.stdout.write(f"would remove {u.username} ({u.get_role_display()})")
                continue
            try:
                with transaction.atomic():
                    u.delete()
                self.stdout.write(self.style.SUCCESS(f"deleted {u.username}"))
            except Exception:  # has records -> keep history, just switch the login off
                u.is_active = False
                u.save()
                self.stdout.write(self.style.WARNING(f"disabled {u.username} (it owns records and cannot be deleted)"))
        if not opts["yes"]:
            self.stdout.write("Run again with --yes to apply. Use --keep your_username to protect your own accounts.")
