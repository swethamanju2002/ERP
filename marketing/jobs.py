"""Daily reminders for the marketing team (called from `manage.py run_daily_jobs` / Celery beat). All of them are safe to run twice a day."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.notifications import notify
from core.utils import today
from taskboard.models import Task
from . import workflow
from .models import ApprovalStep, Campaign, ContentItem, DailyReport, MarketingSettings, PublishingRecord


def run_daily(on=None):
    on = on or today()
    n = 0
    # task deadlines: due today or tomorrow
    for t in Task.objects.filter(is_marketing=True, status__in=Task.WORKING, due_date__in=[on, on + timedelta(days=1)]).select_related("assigned_to"):
        when = "today" if t.due_date == on else "tomorrow"
        n += notify(t.assigned_to, f"Task deadline {when}: {t.title}", f"Due {t.due_date:%d %b}. Progress {t.progress}%.", url=f"/tasks/{t.pk}/", kind="MARKETING", once_per_day=True, email=True)
    # campaigns ending within 3 days
    for c in Campaign.objects.filter(status=Campaign.ACTIVE, end_date__gte=on, end_date__lte=on + timedelta(days=3)):
        n += notify(list(c.team.all()) + [c.created_by], f"Campaign ending soon: {c.name}", f"Ends {c.end_date:%d %b}. Update the results.", url=f"/marketing/campaigns/{c.pk}/", kind="MARKETING", once_per_day=True)
    # approvals waiting longer than the threshold
    hours = MarketingSettings.load().approval_reminder_hours
    now = timezone.now()
    for s in ApprovalStep.objects.filter(status=ApprovalStep.PENDING, activated_at__lte=now - timedelta(hours=hours)).select_related("content", "campaign"):
        subj = s.subject
        if subj and subj.status == subj.IN_REVIEW and s.round == subj.approval_round:
            n += notify(workflow.eligible_users(s), f"Approval waiting {hours}+ hours: {subj}", "Please review it so the team is not blocked.", url=workflow._url(subj), kind="APPROVAL", once_per_day=True, email=True,
                        email_type="MARKETING_APPROVAL")
    # scheduled publishing that is due and not yet recorded
    for r in PublishingRecord.objects.filter(status=PublishingRecord.SCHEDULED, scheduled_for__lte=now).select_related("content", "content__assigned_to"):
        n += notify([r.content.assigned_to, r.content.created_by], f"Time to publish: {r.content}", f"Scheduled for {timezone.localtime(r.scheduled_for):%d %b %I:%M %p} on {r.content.get_platform_display()}. Publish it, then record the URL or proof.",
                    url=f"/marketing/content/{r.content_id}/", kind="MARKETING", once_per_day=True)
    # daily report reminder (weekdays, after being asked once)
    if on.weekday() < 5:
        done = set(DailyReport.objects.filter(date=on).values_list("user_id", flat=True))
        for u in User.objects.filter(is_active=True, role__in=(R.DME, R.MKT_INTERN, R.TEAM_LEAD, R.MARKETING_LEAD)).exclude(pk__in=done):
            n += notify(u, "Submit your daily report", "Tell your team lead what you worked on today.", url="/marketing/daily/new/", kind="MARKETING", once_per_day=True)
    return n