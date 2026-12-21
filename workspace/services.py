import calendar
from collections import defaultdict
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.emailing import queue_email, site_url
from core.models import EmailLog
from core.notifications import notify
from core.utils import today
from hr import services as hr_services
from hr.models import Attendance, HRSettings, Holiday, Request
from taskboard.models import Task
from .models import DailyWorkReport, Message, TeamReport


class ReportError(Exception):
    pass


# =============================================================== daily reports
def management():
    return list(User.objects.filter(role__in=(R.MANAGER, R.FOUNDER), is_active=True))


def reviewers_for(report):
    """The reporting person; if the person has none (or is inactive), Manager / Founder review."""
    boss = report.reviewer
    return [boss] if boss and boss.is_active else [u for u in management() if u.pk != report.user_id]


def can_review(user, report):
    return report.user_id != user.pk and any(u.pk == user.pk for u in reviewers_for(report))


def _mail_report(to, subject, heading, lines, report, label="Open report"):
    for u in to:
        if u and u.email:
            queue_email(to=u.email, subject=subject, heading=heading, lines=lines, rows=[("Employee", str(report.user)), ("Date", f"{report.date:%d %b %Y}"), ("Work done", report.summary[:300]),
                                                                                      ("Issues", report.issues[:200] or "-"), ("Tomorrow", report.tomorrow_plan[:200] or "-")],
                        action_url=site_url(f"/workspace/daily/{report.pk}/"), action_label=label, email_type="DAILY_REPORT", related_type="DailyWorkReport", related_id=report.pk)


@transaction.atomic
def submit_daily(user, date_, data, instance=None):
    """Create or resubmit a daily report; the reporting person is notified by in-app message and email."""
    boss = user.reports_to if user.reports_to and user.reports_to.is_active else None
    rep = instance or DailyWorkReport(user=user, date=date_)
    if rep.pk and rep.status == DailyWorkReport.APPROVED:
        raise ReportError("This report was already approved and can no longer be changed.")
    for k, v in data.items():
        setattr(rep, k, v)
    rep.status, rep.reviewer, rep.submitted_at = DailyWorkReport.SUBMITTED, boss, timezone.now()
    rep.reviewed_by, rep.reviewed_at, rep.review_comment = None, None, "" if not instance else rep.review_comment
    rep.save()
    log_audit("DAILY_REPORT_SUBMITTED", actor=user, obj=rep, new={"date": str(rep.date)})
    who = reviewers_for(rep)
    transaction.on_commit(lambda: (notify(who, f"Daily report from {user} ({rep.date:%d %b})", rep.summary[:200], url=f"/workspace/daily/{rep.pk}/", kind="REPORT"),
                                   _mail_report(who, f"Daily report to approve: {user} - {rep.date:%d %b}", "A daily report needs your approval", [f"{user} submitted the report for {rep.date:%d %b %Y}."], rep, "Review report")))
    return rep


@transaction.atomic
def review_daily(report_id, reviewer, decision, comment=""):
    rep = DailyWorkReport.objects.select_for_update().select_related("user", "reviewer").get(pk=report_id)
    if not can_review(reviewer, rep):
        raise ReportError("You cannot review this report.")
    if rep.status == DailyWorkReport.APPROVED:
        raise ReportError("This report is already approved.")
    comment = (comment or "").strip()
    if decision == "RETURN" and not comment:
        raise ReportError("Tell the employee what to change.")
    rep.status = DailyWorkReport.APPROVED if decision == "APPROVE" else DailyWorkReport.RETURNED
    rep.reviewed_by, rep.reviewed_at, rep.review_comment = reviewer, timezone.now(), comment
    rep.save()
    log_audit("DAILY_REPORT_" + decision, actor=reviewer, obj=rep, comment=comment)
    word = "approved" if decision == "APPROVE" else "returned for changes"
    transaction.on_commit(lambda: (notify(rep.user, f"Your daily report ({rep.date:%d %b}) was {word}", comment or f"{reviewer} {word} it.", url=f"/workspace/daily/{rep.pk}/", kind="REPORT"),
                                   _mail_report([rep.user], f"Your daily report for {rep.date:%d %b} was {word}", f"Daily report {word}", [f"{reviewer} {word} your report." + (f" Comment: {comment}" if comment else "")], rep)))
    return rep


def pending_to_review(user):
    """Submitted reports this person must decide: their direct reports' (or, for people without a reporting person, management reviews)."""
    qs = DailyWorkReport.objects.filter(status__in=(DailyWorkReport.SUBMITTED,)).select_related("user", "reviewer")
    mine = Q(reviewer=user)
    if user.has_role(R.MANAGER, R.FOUNDER):
        mine |= Q(reviewer__isnull=True)
    return qs.filter(mine).exclude(user=user).order_by("date")


def send_evening_digest(on=None):
    """HR, Manager and Founder see how the day's reports stand (also emailed). Returns the number of emails queued."""
    on = on or today()
    tracked = User.objects.filter(is_active=True, track_attendance=True, role__in=R.STAFF)
    reports = DailyWorkReport.objects.filter(date=on)
    done_ids = set(reports.values_list("user_id", flat=True))
    missing = [u for u in tracked.order_by("first_name") if u.pk not in done_ids]
    counts = dict(reports.values_list("status").annotate(n=Count("id")))
    title = f"Daily reports {on:%d %b}: {reports.count()} submitted, {len(missing)} missing"
    lines = [f"Approved {counts.get('APPROVED', 0)} · waiting for approval {counts.get('SUBMITTED', 0)} · returned {counts.get('RETURNED', 0)} · not submitted {len(missing)}."]
    rows = [(str(u), "no report yet") for u in missing[:25]]
    audience = list(User.objects.filter(role__in=(R.HR, R.MANAGER, R.FOUNDER), is_active=True))
    notify(audience, title, lines[0], url="/workspace/daily/all/", kind="REPORT", once_per_day=True)
    already = set(EmailLog.objects.filter(email_type="DAILY_DIGEST", created_at__date=on).values_list("recipient", flat=True))
    sent = 0
    for u in audience:
        if u.email and u.email not in already:
            queue_email(to=u.email, subject=title, heading="Daily report summary", lines=lines, rows=rows, action_url=site_url("/workspace/daily/all/"), action_label="Open all reports", email_type="DAILY_DIGEST")
            sent += 1
    return sent


def remind_missing(on=None):
    on = on or today()
    cfg = HRSettings.load()
    if on.weekday() in cfg.weekoff_set() or Holiday.objects.filter(date=on).exists():
        return 0
    done = set(DailyWorkReport.objects.filter(date=on).values_list("user_id", flat=True))
    users = User.objects.filter(is_active=True, track_attendance=True, role__in=R.STAFF).exclude(pk__in=done)
    return notify(users, "Submit your daily report", "Your reporting person is waiting for today's report.", url="/workspace/daily/", kind="REPORT", once_per_day=True)


# =============================================================== team (weekly / monthly) reports
def team_leads():
    """Everyone who has at least one active person reporting to them - in every department."""
    ids = User.objects.filter(is_active=True, reports_to__isnull=False).values_list("reports_to_id", flat=True).distinct()
    return User.objects.filter(pk__in=ids, is_active=True).order_by("first_name", "username")


def has_team(user):
    return User.objects.filter(reports_to=user, is_active=True).exists()


def period_bounds(period, ref):
    if period == TeamReport.WEEK:
        start = ref - timedelta(days=ref.weekday())
        return start, start + timedelta(days=6)
    return ref.replace(day=1), ref.replace(day=calendar.monthrange(ref.year, ref.month)[1])


def build_team_data(lead, start, end):
    """The team's daily records, attendance and tasks for the period (live data; frozen into `snapshot` on submit)."""
    cfg = HRSettings.load()
    t = today()
    upto = min(end, t)
    members = list(User.objects.filter(reports_to=lead, is_active=True).order_by("first_name", "username"))
    ids = [m.pk for m in members]
    holidays = set(Holiday.objects.filter(date__gte=start, date__lte=end).values_list("date", flat=True))
    leave = hr_services.leave_days_in_range(ids, start, end, Request.LEAVE_KINDS, cfg, holidays)
    att = defaultdict(list)
    for a in Attendance.objects.filter(user_id__in=ids, date__gte=start, date__lte=end):
        att[a.user_id].append(a)
    reports = defaultdict(list)
    for r in DailyWorkReport.objects.filter(user_id__in=ids, date__gte=start, date__lte=end).order_by("date"):
        reports[r.user_id].append(r)
    rows, tot = [], defaultdict(int)
    for m in members:
        days = [start + timedelta(days=i) for i in range((upto - start).days + 1)] if upto >= start else []
        working = [d for d in days if hr_services.is_working_day(d, cfg, holidays)]
        present = sum({"PRESENT": 1, "HALF_DAY": 0.5}.get(a.status, 0) for a in att[m.pk] if hr_services.is_working_day(a.date, cfg, holidays))
        late = sum(1 for a in att[m.pk] if a.is_late)
        on_leave = float(sum(leave[m.pk].values()))
        have = {r.date for r in reports[m.pk]}
        missing = [d for d in working if d not in have and d not in leave[m.pk]]
        tasks = Task.objects.filter(assigned_to=m)
        t_assigned = tasks.filter(created_at__date__gte=start, created_at__date__lte=end).count()
        t_done = tasks.filter(status=Task.DONE, completed_at__date__gte=start, completed_at__date__lte=end).count()
        t_over = tasks.filter(status__in=Task.OPEN, due_date__lt=t).count()
        issues = [{"date": r.date.strftime("%a %d %b"), "text": r.issues} for r in reports[m.pk] if r.issues.strip()]
        row = {"id": m.pk, "name": str(m), "role": m.get_role_display(), "working_days": len(working), "present": present, "late": late, "leave": on_leave,
               "reports": len(have), "approved": sum(1 for r in reports[m.pk] if r.status == "APPROVED"), "missing_days": [d.strftime("%a %d %b") for d in missing],
               "tasks_assigned": t_assigned, "tasks_done": t_done, "tasks_overdue": t_over, "issues": issues,
               "records": [{"date": r.date.strftime("%a %d %b"), "summary": r.summary, "plan": r.tomorrow_plan, "status": r.get_status_display()} for r in reports[m.pk]]}
        rows.append(row)
        for k in ("present", "late", "leave", "reports", "approved", "tasks_assigned", "tasks_done", "tasks_overdue"):
            tot[k] += row[k]
        tot["missing"] += len(missing)
        tot["issues"] += len(issues)
    return {"members": rows, "totals": dict(tot), "period": f"{start:%d %b} - {end:%d %b %Y}"}


@transaction.atomic
def prepare(lead, period, ref=None):
    start, end = period_bounds(period, ref or today())
    rep, created = TeamReport.objects.get_or_create(lead=lead, period=period, start=start, defaults={"end": end})
    return rep, created


def data_for(report):
    return report.snapshot if report.status == TeamReport.SUBMITTED and report.snapshot else build_team_data(report.lead, report.start, report.end)


@transaction.atomic
def submit_team_report(report_id, user):
    rep = TeamReport.objects.select_for_update().select_related("lead").get(pk=report_id)
    if rep.lead_id != user.pk:
        raise ReportError("Only the team lead can submit this report.")
    if rep.status == TeamReport.SUBMITTED:
        raise ReportError("Already submitted.")
    rep.snapshot = build_team_data(rep.lead, rep.start, rep.end)
    rep.status, rep.submitted_at = TeamReport.SUBMITTED, timezone.now()
    rep.save()
    log_audit("TEAM_REPORT_SUBMITTED", actor=user, obj=rep, new={"period": rep.period, "start": str(rep.start)})
    audience = [rep.lead.reports_to] + list(User.objects.filter(role__in=(R.HR, R.MANAGER, R.FOUNDER), is_active=True))
    title = f"{rep.get_period_display()} team report: {rep.lead} ({rep.start:%d %b} - {rep.end:%d %b})"
    transaction.on_commit(lambda: notify(audience, title, (rep.issues or "No issues raised.")[:200], url=f"/workspace/team-reports/{rep.pk}/", kind="REPORT", email=True, email_type="TEAM_REPORT"))
    return rep


def prepare_scheduled(on=None):
    """Evening job: on Friday prepare this week's report, on the last day of the month prepare the month's - for every team lead - and remind them."""
    on = on or today()
    made = 0
    jobs = []
    if on.weekday() == 4:
        jobs.append(TeamReport.WEEK)
    if on.day == calendar.monthrange(on.year, on.month)[1]:
        jobs.append(TeamReport.MONTH)
    for period in jobs:
        for lead in team_leads():
            rep, created = prepare(lead, period, on)
            if created or rep.status == TeamReport.DRAFT:
                made += notify(lead, f"Your {rep.get_period_display().lower()} team report is ready", "Add the issues and next plan, then submit it for the review meeting.",
                               url=f"/workspace/team-reports/{rep.pk}/", kind="REPORT", once_per_day=True, email=created, email_type="TEAM_REPORT")
    return made


def remind_open_team_reports(on=None):
    on = on or today()
    old = TeamReport.objects.filter(status=TeamReport.DRAFT, end__lt=on).select_related("lead")
    return sum(notify(r.lead, f"Submit your {r.get_period_display().lower()} team report", f"The period {r.start:%d %b} - {r.end:%d %b} is over and the report is still a draft.",
                      url=f"/workspace/team-reports/{r.pk}/", kind="REPORT", once_per_day=True) for r in old)


# =============================================================== messages
def send_message(sender, recipient, body):
    body = (body or "").strip()
    if not body:
        raise ReportError("Write a message first.")
    if len(body) > 2000:
        raise ReportError("Messages can have at most 2000 characters.")
    if sender.pk == recipient.pk:
        raise ReportError("You cannot message yourself.")
    if not recipient.is_active or recipient.role not in R.STAFF:
        raise ReportError("You can only message active staff.")
    msg = Message.objects.create(sender=sender, recipient=recipient, body=body)
    notify(recipient, f"Message from {sender}", body[:140], url=f"/workspace/messages/{sender.pk}/", kind="MESSAGE")
    return msg


def conversation(user, other):
    return Message.objects.filter(Q(sender=user, recipient=other) | Q(sender=other, recipient=user)).select_related("sender", "recipient")
