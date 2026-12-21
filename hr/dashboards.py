"""Dashboard contexts for the employee (attendance home) and HR roles. Registered in core.dashboards.DISPATCH."""
from django.db.models import Count, Q

from accounts.models import User
from core import roles as R
from core.utils import today
from . import services, workflow
from .models import Attendance, Holiday, HRSettings, Request


def employee_ctx(request):
    from hr.views import _month_page
    from taskboard.models import Task

    user = request.user
    ctx = _month_page(request, user, own=True)
    ctx["state"] = services.today_state(user)
    ctx["shift"] = services.shift_for(user)
    ctx["cfg"] = ctx["state"]["cfg"]
    ctx["presence"] = services.get_presence(user)
    ctx["presence_choices"] = services.Presence.STATUSES
    ctx["pending_requests"] = Request.objects.filter(user=user, status=Request.PENDING).count()
    ctx["waiting_for_me"] = len(workflow.actionable_steps(user, strict=True))
    t = today()
    mine = Task.objects.filter(assigned_to=user)
    ctx["task_counts"] = mine.aggregate(open=Count("id", filter=Q(status__in=Task.OPEN)), overdue=Count("id", filter=Q(status__in=Task.OPEN, due_date__lt=t)),
                                        review=Count("id", filter=Q(status=Task.SUBMITTED)))
    ctx["upcoming_tasks"] = list(mine.filter(status__in=Task.OPEN).order_by("due_date", "-created_at")[:5])
    ctx["today"] = t
    ctx["dashboard"] = True
    return ctx


def employee_context(request):
    ctx = employee_ctx(request)
    ctx["template"] = "hr/me.html"
    return ctx


def hr_context(request):
    cfg = HRSettings.load()
    t = today()
    users = list(User.objects.filter(is_active=True, track_attendance=True, role__in=R.STAFF).select_related("reports_to").order_by("first_name", "username"))
    ids = [u.pk for u in users]
    att = {a.user_id: a for a in Attendance.objects.filter(date=t, user_id__in=ids).prefetch_related("sessions")}
    leave = services.leave_days_in_range(ids, t, t, Request.LEAVE_KINDS, cfg)
    sick_today = services.leave_days_in_range(ids, t, t, (Request.LEAVE,), cfg, leave_type=Request.SICK)
    holiday = Holiday.objects.filter(date=t).first()
    working = services.is_working_day(t, cfg, {t} if holiday else set())
    board, c = [], {"in": 0, "out": 0, "leave": 0, "missing": 0, "late": 0}
    for u in users:
        a = att.get(u.pk)
        lf = leave[u.pk].get(t, 0)
        open_lunch = bool(a and any(x.kind == "LUNCH" and x.check_out is None for x in a.sessions.all()))
        if open_lunch:
            state, c["in"] = "On lunch", c["in"] + 1
        elif a and a.status == Attendance.WORKING:
            state, c["in"] = "Checked in", c["in"] + 1
        elif a and a.first_in:
            state, c["out"] = "Checked out", c["out"] + 1
        elif lf >= 1:
            state, c["leave"] = "On leave", c["leave"] + 1
        elif not working:
            state = "Holiday" if holiday else "Week off"
        else:
            state, c["missing"] = "Not checked in", c["missing"] + 1
        if a and a.is_late:
            c["late"] += 1
        live = (a.worked_seconds + sum(x.seconds for x in a.sessions.all() if x.check_out is None and x.kind == "WORK")) if a else 0
        board.append({"user": u, "state": state, "leave_note": "Sick leave" if (state == "On leave" and sick_today[u.pk].get(t)) else "", "first_in": a.first_in if a else None, "last_out": a.last_out if a and state not in ("Checked in", "On lunch") else None, "late": bool(a and a.is_late),
                      "worked": services.fmt_seconds(live) if a else "-"})
    from taskboard.models import Task

    pending_total = Request.objects.filter(status=Request.PENDING).count()
    overdue = Task.objects.filter(status__in=Task.OPEN, due_date__lt=t).count()
    cards = [
        {"label": "Employees tracked", "value": len(users), "icon": "people", "tone": "primary", "hint": "Holiday: " + holiday.name if holiday else ("Working day" if working else "Week off")},
        {"label": "Checked in now", "value": c["in"], "icon": "box-arrow-in-right", "tone": "success", "hint": f"{c['out']} already checked out"},
        {"label": "On leave today", "value": c["leave"], "icon": "calendar2-x", "tone": "info"},
        {"label": "Not checked in", "value": c["missing"] if working else 0, "icon": "person-x", "tone": "danger", "hint": f"{c['late']} late today"},
        {"label": "Requests pending", "value": pending_total, "icon": "inbox", "tone": "warning", "hint": f"{len(workflow.actionable_steps(request.user, strict=True))} waiting for you"},
        {"label": "Overdue tasks", "value": overdue, "icon": "exclamation-triangle", "tone": "danger", "hint": "across all employees"},
    ]
    pending = Request.objects.filter(status=Request.PENDING).select_related("user").prefetch_related("steps")[:8]
    from . import views_interviews

    return {"template": "hr/dashboard_hr.html", "interview_chips": views_interviews.counts(), "interviews_next": list(views_interviews.upcoming()), "cards": cards, "board": board, "pending": pending, "today": t, "can_pay": request.user.role in R.PAYROLL_VIEWERS}