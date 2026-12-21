"""Weekly / monthly performance report for a team lead's teammates (attendance, tasks and role-specific activity). Read-only; built from existing records."""
import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q

from core.utils import pct, today
from . import services
from .models import Attendance, Holiday, HRSettings, OnDutyRequest, Request


def period_bounds(kind, anchor):
    """('week'|'month', any date inside it) -> (start, end, label). Weeks run Monday-Sunday."""
    if kind == "month":
        s = anchor.replace(day=1)
        e = anchor.replace(day=calendar.monthrange(anchor.year, anchor.month)[1])
        return s, e, f"{calendar.month_name[anchor.month]} {anchor.year}"
    s = anchor - timedelta(days=anchor.weekday())
    e = s + timedelta(days=6)
    return s, e, f"Week {s:%d %b} - {e:%d %b %Y}"


def shift_period(kind, anchor, delta):
    if kind == "month":
        y, m = services.shift_month(anchor.year, anchor.month, delta)
        return date(y, m, 1)
    return anchor + timedelta(days=7 * delta)


def _extras(users, start, end):
    """Role specific counters; every block is optional so the report never breaks when a module has no data."""
    ids = [u.pk for u in users]
    ex = defaultdict(dict)
    try:
        from leads.models import LeadActivity

        for r in LeadActivity.objects.filter(user_id__in=ids, kind__in=LeadActivity.CONVERSATIONS, created_at__date__gte=start, created_at__date__lte=end).values("user").annotate(n=Count("id")):
            ex[r["user"]]["conversations"] = r["n"]
        from admissions.models import Admission

        for r in Admission.objects.filter(bde_id__in=ids, status=Admission.APPROVED, approved_at__date__gte=start, approved_at__date__lte=end).values("bde").annotate(n=Count("id")):
            ex[r["bde"]]["admissions"] = r["n"]
    except Exception:
        pass
    try:
        from recordings.models import CallRecording

        for r in CallRecording.objects.filter(uploaded_by_id__in=ids, uploaded_at__date__gte=start, uploaded_at__date__lte=end).values("uploaded_by").annotate(n=Count("id")):
            ex[r["uploaded_by"]]["recordings"] = r["n"]
    except Exception:
        pass
    try:
        from learning.models import StudentProject, ValidationTest

        for r in ValidationTest.objects.filter(trainer_id__in=ids, test_date__gte=start, test_date__lte=end).values("trainer").annotate(n=Count("id")):
            ex[r["trainer"]]["tests"] = r["n"]
        for r in StudentProject.objects.filter(reviewed_by_id__in=ids, reviewed_at__date__gte=start, reviewed_at__date__lte=end).values("reviewed_by").annotate(n=Count("id")):
            ex[r["reviewed_by"]]["projects_reviewed"] = r["n"]
    except Exception:
        pass
    return ex


def build(users, start, end):
    """-> list of per-person dicts for [start, end] (days after today are not counted)."""
    from taskboard.models import Task

    cfg = HRSettings.load()
    t = today()
    upto = min(end, t)
    ids = [u.pk for u in users]
    holidays = set(Holiday.objects.filter(date__gte=start, date__lte=end).values_list("date", flat=True))
    work_days = [start + timedelta(days=i) for i in range((upto - start).days + 1)] if upto >= start else []
    work_days = [d for d in work_days if services.is_working_day(d, cfg, holidays)]
    att = defaultdict(dict)
    for a in Attendance.objects.filter(user_id__in=ids, date__gte=start, date__lte=end):
        att[a.user_id][a.date] = a
    leave = services.leave_days_in_range(ids, start, end, Request.LEAVE_KINDS, cfg, holidays)
    sick = services.leave_days_in_range(ids, start, end, (Request.LEAVE,), cfg, holidays, leave_type=Request.SICK)
    od = defaultdict(set)
    for r in OnDutyRequest.objects.filter(user_id__in=ids, status=OnDutyRequest.APPROVED, from_date__lte=end, to_date__gte=start):
        d = max(r.from_date, start)
        while d <= min(r.to_date, end):
            od[r.user_id].add(d)
            d += timedelta(days=1)
    tasks = defaultdict(lambda: {"due": 0, "done": 0, "on_time": 0, "overdue": 0, "completed": 0})
    for tk in Task.objects.filter(assigned_to_id__in=ids).filter(Q(due_date__gte=start, due_date__lte=end) | Q(completed_at__date__gte=start, completed_at__date__lte=end)):
        row = tasks[tk.assigned_to_id]
        if tk.due_date and start <= tk.due_date <= end:
            row["due"] += 1
            if tk.status == Task.DONE:
                row["done"] += 1
                if tk.completed_at and timezone_date(tk.completed_at) <= tk.due_date:
                    row["on_time"] += 1
            elif tk.status in Task.OPEN and tk.due_date < t:
                row["overdue"] += 1
        if tk.status == Task.DONE and tk.completed_at and start <= timezone_date(tk.completed_at) <= end:
            row["completed"] += 1
    extras = _extras(users, start, end)
    rows = []
    for u in users:
        present = Decimal("0")
        late = secs = wfh = onduty = lunch_over = absent = 0
        for d in work_days:
            a = att[u.pk].get(d)
            f = {Attendance.PRESENT: Decimal("1"), Attendance.HALF_DAY: Decimal("0.5")}.get(a.status if a else "", Decimal("0"))
            lv = leave[u.pk].get(d, Decimal("0"))
            credit = min(Decimal("1"), f + lv + (Decimal("1") if (d in od[u.pk] and not a) else Decimal("0")))
            if not (d == t and not a) and not (a and a.status == Attendance.WORKING):
                absent += Decimal("1") - credit
            present += f
        for d, a in att[u.pk].items():
            late += 1 if a.is_late else 0
            secs += a.worked_seconds
            wfh += 1 if (a.work_mode == "WFH" and not a.on_duty) else 0
            onduty += 1 if a.on_duty else 0
            lunch_over += 1 if (not a.lunch_auto and a.lunch_seconds > cfg.lunch_minutes * 60) else 0
        leave_days = sum(leave[u.pk].values(), Decimal("0"))
        eligible = max(Decimal(len(work_days)) - leave_days, Decimal("0"))
        tk = tasks[u.pk]
        rows.append({"user": u, "working_days": len(work_days), "present": present, "leave": leave_days, "sick": sum(sick[u.pk].values(), Decimal("0")), "absent": absent, "late": late, "hours": round(secs / 3600, 1), "wfh": wfh, "onduty": onduty,
                     "lunch_over": lunch_over, "attendance_pct": float(pct(present, eligible)) if eligible else None, "tasks": tk,
                     "task_pct": float(pct(tk["on_time"], tk["due"])) if tk["due"] else None, "extra": extras.get(u.pk, {})})
    return rows


def timezone_date(dt):
    from django.utils import timezone

    return timezone.localtime(dt).date()
