"""Internship-ending reminders: during the last 15 days of an internship the Founder, Manager, HR and the intern's reporting person are told every day."""
from datetime import timedelta

from django.urls import reverse

from core import roles as R
from core.notifications import notify
from core.utils import today

from .models import User

REMIND_DAYS = 15
EMAIL_ON_DAYS_LEFT = (15, 7, 3, 1, 0)  # the in-app alert comes every day; an email copy only on these days so inboxes are not flooded


def _left(days):
    return "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"


def send_internship_reminders(on=None):
    """Returns the number of notifications created. Safe to run more than once a day."""
    on = on or today()
    interns = (User.objects.filter(is_active=True, internship_end__gte=on, internship_end__lte=on + timedelta(days=REMIND_DAYS))
               .select_related("reports_to").order_by("internship_end", "first_name"))
    office = list(User.objects.filter(is_active=True, role__in=(R.FOUNDER, R.MANAGER, R.HR)))
    made = 0
    for u in interns:
        days = (u.internship_end - on).days
        title = f"Internship ending soon: {u.get_full_name() or u.username}"
        msg = f"{u.get_full_name() or u.username} ({u.employee_code or u.username}) - internship ends {_left(days)} on {u.internship_end:%d %b %Y}."
        rows = [("Intern", u.get_full_name() or u.username), ("Employee ID", u.employee_code or "-"), ("Start date", f"{u.internship_start:%d %b %Y}" if u.internship_start else "-"),
                ("End date", f"{u.internship_end:%d %b %Y}"), ("Days left", str(days))]
        email = days in EMAIL_ON_DAYS_LEFT
        boss = [u.reports_to] if u.reports_to_id and u.reports_to.is_active and u.reports_to not in office else []
        made += notify(office, title, msg, url=reverse("accounts:user_edit", args=[u.pk]), kind="HR", email=email, email_type="INTERNSHIP_END", once_per_day=True, rows=rows)
        if boss:
            made += notify(boss, title, msg, url="/notifications/", kind="HR", email=email, email_type="INTERNSHIP_END", once_per_day=True, rows=rows)
    return made