"""Numbers for the marketing dashboard, intern evaluation and reports. Everything is filtered by what the logged-in role may see."""
import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.utils import month_bounds, today
from leads.models import Lead
from taskboard.models import Task, TaskUpdate
from taskboard.services import visible_tasks
from . import access, workflow
from .models import ApprovalStep, Campaign, ContentItem, MarketingActivity, MarketingMetric, MarketingSettings, PublishingRecord, STAGES

MARKETING_LEAD_Q = Q(campaign__isnull=False) | Q(source__in=Lead.MARKETING_SOURCES)


def marketing_tasks(user):
    return visible_tasks(user).filter(is_marketing=True)


def people_in_scope(user):
    if user.role in access.SEE_ALL:
        return User.objects.filter(is_active=True, role__in=R.MARKETING_ROLES + (R.TEAM_LEAD,)).order_by("first_name", "username")
    if user.role == R.TEAM_LEAD:
        return User.objects.filter(is_active=True).filter(Q(reports_to=user) | Q(role__in=(R.DME, R.MKT_INTERN))).order_by("first_name", "username")
    return User.objects.none()


def dashboard(user):
    t = today()
    content, campaigns, tasks = access.visible_content(user), access.visible_campaigns(user), marketing_tasks(user)
    cards = [
        {"label": "Marketing tasks", "value": tasks.count(), "icon": "list-task", "tone": "primary", "hint": f"{tasks.filter(status__in=Task.OPEN).count()} pending"},
        {"label": "Completed tasks", "value": tasks.filter(status=Task.DONE).count(), "icon": "check2-circle", "tone": "success"},
        {"label": "Overdue tasks", "value": tasks.filter(status__in=Task.WORKING, due_date__lt=t).count(), "icon": "exclamation-triangle", "tone": "danger"},
        {"label": "Content created", "value": content.count(), "icon": "images", "tone": "info", "hint": f"{content.filter(status=ContentItem.DRAFT).count()} drafts"},
        {"label": "Pending approvals", "value": content.filter(status=ContentItem.IN_REVIEW).count(), "icon": "hourglass-split", "tone": "warning"},
        {"label": "Approved posts", "value": content.filter(status=ContentItem.APPROVED).count(), "icon": "patch-check", "tone": "success", "hint": "ready to schedule"},
        {"label": "Scheduled", "value": content.filter(status=ContentItem.SCHEDULED).count(), "icon": "calendar-event", "tone": "info"},
        {"label": "Published", "value": content.filter(status=ContentItem.PUBLISHED).count(), "icon": "send-check", "tone": "success"},
        {"label": "Campaigns", "value": campaigns.count(), "icon": "megaphone", "tone": "primary", "hint": f"{campaigns.filter(status=Campaign.ACTIVE).count()} active"},
    ]
    status_counts = dict(content.order_by().values_list("status").annotate(n=Count("id")))
    task_counts = dict(tasks.order_by().values_list("status").annotate(n=Count("id")))
    weeks = []
    monday = t - timedelta(days=t.weekday())
    for i in range(5, -1, -1):
        s = monday - timedelta(weeks=i)
        weeks.append((f"{s:%d %b}", content.filter(created_at__date__gte=s, created_at__date__lte=s + timedelta(days=6)).count()))
    team = []
    for p in people_in_scope(user)[:40]:
        pt = Task.objects.filter(is_marketing=True, assigned_to=p)
        team.append({"user": p, "assigned": pt.count(), "done": pt.filter(status=Task.DONE).count(), "overdue": pt.filter(status__in=Task.WORKING, due_date__lt=t).count(),
                     "content": ContentItem.objects.filter(created_by=p).count(), "published": ContentItem.objects.filter(created_by=p, status=ContentItem.PUBLISHED).count(),
                     "feedback": ApprovalStep.objects.filter(content__created_by=p, status__in=(ApprovalStep.REVISION, ApprovalStep.REJECTED)).count()})
    if user.role in access.SEE_ALL:
        acts = MarketingActivity.objects.all()
    else:
        acts = MarketingActivity.objects.filter(Q(actor=user) | Q(content__in=content) | Q(campaign__in=campaigns))
    upcoming = content.filter(planned_date__gte=t, planned_date__lte=t + timedelta(days=14), status__in=(ContentItem.DRAFT, ContentItem.IN_REVIEW, ContentItem.REVISION, ContentItem.APPROVED,
                                                                                                          ContentItem.SCHEDULED)).order_by("planned_date")[:8]
    return {"cards": cards, "status_counts": status_counts, "task_counts": task_counts, "weeks": weeks, "team": team, "activities": list(acts.select_related("actor")[:10]), "upcoming": list(upcoming),
            "pending_for_me": workflow.pending_for(user)[:6], "my_revisions": list(content.filter(created_by=user, status__in=(ContentItem.REVISION, ContentItem.REJECTED))[:5])}


# ---------------------------------------------------------------------------------------------- intern evaluation
def intern_metrics(intern, month_start):
    start, end = month_bounds(month_start)
    tasks = Task.objects.filter(is_marketing=True, assigned_to=intern)
    assigned = tasks.filter(created_at__date__gte=start, created_at__date__lte=end)
    completed = tasks.filter(status=Task.DONE, completed_at__date__gte=start, completed_at__date__lte=end)
    pending = tasks.filter(status__in=Task.OPEN).filter(Q(created_at__date__lte=end))
    content = ContentItem.objects.filter(created_by=intern, created_at__date__gte=start, created_at__date__lte=end)
    revisions = (ApprovalStep.objects.filter(content__created_by=intern, status__in=(ApprovalStep.REVISION, ApprovalStep.REJECTED), acted_at__date__gte=start, acted_at__date__lte=end).count()
                 + TaskUpdate.objects.filter(task__in=tasks, kind="REOPENED", created_at__date__gte=start, created_at__date__lte=end).count())
    first_submit = {}
    for u in TaskUpdate.objects.filter(task__in=tasks, status=Task.SUBMITTED, kind="UPDATE", created_at__date__gte=start, created_at__date__lte=end).order_by("created_at"):
        first_submit.setdefault(u.task_id, u.created_at.date())
    due = dict(Task.objects.filter(pk__in=first_submit).values_list("pk", "due_date"))
    judged = [(d, due[pk]) for pk, d in first_submit.items() if due.get(pk)]
    on_time = sum(1 for d, dd in judged if d <= dd)
    return {"assigned": assigned.count(), "completed": completed.count(), "pending": pending.count(), "content": content.count(), "revisions": revisions,
            "submissions": len(judged), "on_time": on_time, "punctuality": round(on_time * 100 / len(judged), 1) if judged else None}


def intern_score(metrics, quality_rating):
    assigned = metrics["assigned"]
    completion = min(metrics["completed"] / assigned, 1) if assigned else 0
    punct = (metrics["punctuality"] or 0) / 100
    rev_penalty = min(metrics["revisions"] / max(metrics["content"] + metrics["assigned"], 1), 1)
    score = 40 * completion + 25 * punct + 25 * (quality_rating / 5) + 10 * (1 - rev_penalty)
    return Decimal(str(round(score, 1)))


# ---------------------------------------------------------------------------------------------- reports
def _section(title, headers, rows, note=""):
    return {"title": title, "headers": headers, "rows": rows, "note": note}


def _leads(start, end):
    return Lead.objects.filter(MARKETING_LEAD_Q, created_at__date__gte=start, created_at__date__lte=end)


def daily_report(d):
    users = list(User.objects.filter(is_active=True, role__in=R.MARKETING_ROLES + (R.TEAM_LEAD,)).order_by("first_name"))
    acts = MarketingActivity.objects.filter(created_at__date=d)
    done = Task.objects.filter(is_marketing=True, status=Task.DONE, completed_at__date=d)
    created = ContentItem.objects.filter(created_at__date=d)
    is_vid = Q(content_type__in=("REEL", "SHORT_VIDEO"))
    summary = _section(f"Daily summary - {d:%d %b %Y}", ["Metric", "Count"], [
        ["Tasks completed", done.count()], ["Posts created", created.exclude(is_vid).count()], ["Reels / short videos created", created.filter(is_vid).count()],
        ["Content submitted for approval", acts.filter(verb="SUBMITTED").count()], ["Content fully approved", ContentItem.objects.filter(approved_at__date=d).count()],
        ["Campaign activities", acts.filter(campaign__isnull=False).count()], ["Leads generated", _leads(d, d).count()]])
    rows = []
    for u in users:
        rows.append([str(u), u.get_role_display(), done.filter(assigned_to=u).count(), created.filter(created_by=u).exclude(is_vid).count(), created.filter(created_by=u).filter(is_vid).count(),
                     acts.filter(actor=u, verb="SUBMITTED").count(), _leads(d, d).filter(created_by=u).count()])
    return [summary, _section("By person", ["Person", "Role", "Tasks done", "Posts", "Reels", "Submitted", "Leads logged"], rows)]


def weekly_report(start, end):
    users = list(User.objects.filter(is_active=True, role__in=R.MARKETING_ROLES + (R.TEAM_LEAD,)).order_by("first_name"))
    t = today()
    prod, team = [], defaultdict(lambda: [0, 0, 0, 0])
    for u in users:
        tasks = Task.objects.filter(is_marketing=True, assigned_to=u)
        a = tasks.filter(created_at__date__gte=start, created_at__date__lte=end).count()
        dn = tasks.filter(status=Task.DONE, completed_at__date__gte=start, completed_at__date__lte=end).count()
        pend = tasks.filter(status__in=Task.OPEN).count()
        cc = ContentItem.objects.filter(created_by=u, created_at__date__gte=start, created_at__date__lte=end).count()
        sub = MarketingActivity.objects.filter(actor=u, verb="SUBMITTED", created_at__date__gte=start, created_at__date__lte=end).count()
        rev = ApprovalStep.objects.filter(content__created_by=u, status__in=(ApprovalStep.REVISION, ApprovalStep.REJECTED), acted_at__date__gte=start, acted_at__date__lte=end).count()
        ld = _leads(start, end).filter(created_by=u).count()
        prod.append([str(u), u.get_role_display(), a, dn, pend, cc, sub, rev, ld])
        key = str(u.reports_to) if u.reports_to else "No reporting person"
        for i, v in enumerate((dn, cc, sub, pend)):
            team[key][i] += v
    plat = []
    for code, label in ContentItem._meta.get_field("platform").choices:
        qs = ContentItem.objects.filter(platform=code, created_at__date__gte=start, created_at__date__lte=end)
        plat.append([label, qs.count(), qs.filter(status=ContentItem.APPROVED).count(), qs.filter(status=ContentItem.SCHEDULED).count(),
                     PublishingRecord.objects.filter(platform=code, status="PUBLISHED", published_at__date__gte=start, published_at__date__lte=end).count()])
    camp = []
    for c in Campaign.objects.exclude(status=Campaign.CANCELLED).order_by("-start_date")[:30]:
        ld = c.leads.all()
        won = ld.filter(status=Lead.WON)
        camp.append([c.name, c.get_status_display(), c.content.count(), ld.count(), won.count(), str(won.aggregate(v=Sum("deal_value"))["v"] or 0)])
    pending = [[x.title, str(x.assigned_to), x.get_status_display(), f"{x.due_date:%d %b}" if x.due_date else "-", "OVERDUE" if x.is_overdue else ""] for x in
               Task.objects.filter(is_marketing=True, status__in=Task.OPEN).select_related("assigned_to").order_by("due_date")[:40]]
    delays = []
    cfg_hours = MarketingSettings.load().approval_reminder_hours
    now = timezone.now()
    steps = ApprovalStep.objects.filter(activated_at__isnull=False).filter(Q(acted_at__date__gte=start, acted_at__date__lte=end) | Q(status=ApprovalStep.PENDING)).select_related("content", "campaign", "acted_by")
    for s in steps:
        hrs = ((s.acted_at or now) - s.activated_at).total_seconds() / 3600
        if hrs >= cfg_hours:
            delays.append([str(s.subject), dict(STAGES)[s.stage], s.get_status_display(), round(hrs, 1)])
    return [_section("Employee-wise productivity", ["Person", "Role", "Tasks assigned", "Tasks done", "Pending tasks", "Content created", "Submitted", "Revisions received", "Leads logged"], prod),
            _section("Team-wise performance (by reporting person)", ["Team (reports to)", "Tasks done", "Content created", "Submitted", "Pending tasks"], [[k] + v for k, v in sorted(team.items())]),
            _section("Platform-wise activity", ["Platform", "Created", "Approved", "Scheduled", "Published"], plat),
            _section("Campaign performance", ["Campaign", "Status", "Content", "Leads", "Won", "Revenue (Rs.)"], camp),
            _section("Pending tasks", ["Task", "Assigned to", "Status", "Deadline", ""], pending),
            _section(f"Approval delays (over {cfg_hours} h)", ["Item", "Stage", "Status", "Hours waiting"], delays, "Only stages that took longer than the delay threshold.")]


def monthly_report(year, month):
    start, end = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    metrics = MarketingMetric.objects.filter(month=start)
    agg = metrics.aggregate(reach=Sum("reach"), imp=Sum("impressions"), eng=Sum("engagement"), fol=Sum("followers_gained"), web=Sum("website_traffic"), spend=Sum("spend"))
    leads = _leads(start, end)
    n_leads = leads.count()
    spend = agg["spend"] or Decimal("0")
    won = leads.filter(status=Lead.WON)
    published = PublishingRecord.objects.filter(status="PUBLISHED", published_at__date__gte=start, published_at__date__lte=end).count()
    api_rows, manual_rows = metrics.filter(source="API").count(), metrics.filter(source="MANUAL").count()
    note = f"Analytics source: {manual_rows} manually entered row(s), {api_rows} API row(s). " + ("No platform API is connected - reach, impressions, engagement, followers and traffic are typed in by the team." if not api_rows else "")
    summary = _section(f"Monthly summary - {calendar.month_name[month]} {year}", ["Metric", "Value", "Source"], [
        ["Content published", published, "ERP records"], ["Total reach", agg["reach"] or 0, "Manual" if manual_rows else "-"], ["Impressions", agg["imp"] or 0, "Manual" if manual_rows else "-"],
        ["Engagement", agg["eng"] or 0, "Manual" if manual_rows else "-"], ["Followers gained", agg["fol"] or 0, "Manual" if manual_rows else "-"],
        ["Website traffic", agg["web"] or 0, "Manual" if manual_rows else "-"], ["Leads generated (CRM)", n_leads, "ERP records"], ["Campaign spending (Rs.)", str(spend), "Manual" if manual_rows else "-"],
        ["Cost per lead (Rs.)", str(round(spend / n_leads, 2)) if n_leads and spend else "-", "Calculated"], ["Conversions (leads won)", won.count(), "ERP records"],
        ["Revenue from won leads (Rs.)", str(won.aggregate(v=Sum("deal_value"))["v"] or 0), "ERP records"]], note)
    detail = _section("Analytics entries", ["Platform", "Campaign", "Reach", "Impressions", "Engagement", "Followers", "Traffic", "Spend", "Source", "Note"],
                      [[m.get_platform_display(), str(m.campaign or "-"), m.reach, m.impressions, m.engagement, m.followers_gained, m.website_traffic, str(m.spend), "API" if m.source == "API" else "Manual", m.note] for m in metrics])
    by_source = _section("Leads by source", ["Source", "Leads", "Won", "Revenue (Rs.)"],
                         [[dict(Lead.SOURCES).get(r["source"], r["source"]), r["n"], r["w"], str(r["v"] or 0)] for r in
                          leads.values("source").annotate(n=Count("id"), w=Count("id", filter=Q(status=Lead.WON)), v=Sum("deal_value", filter=Q(status=Lead.WON))).order_by("-n")])
    return [summary, detail, by_source]
