"""Round 5 HR screens: on-duty requests, lunch history/alerts, availability, weekly/monthly team performance report."""
import csv
from datetime import date

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.permissions import role_required
from core.utils import today
from core.viewkit import FilterForm, action, cell, form_page, render_table
from . import onduty, scope, services, teamreport
from .forms import DecisionForm, OnDutyForm
from .models import Attendance, HRSettings, LunchAlert, OnDutyRequest

staff_only = role_required(*R.STAFF)
BADGE = {OnDutyRequest.PENDING: "SUBMITTED", OnDutyRequest.APPROVED: "APPROVED", OnDutyRequest.REJECTED: "REJECTED", OnDutyRequest.CANCELLED: "CANCELLED"}


# ============================================================ on duty
@staff_only
def onduty_list(request):
    qs = OnDutyRequest.objects.filter(user=request.user)
    f = FilterForm.build(request.GET, {"status": forms.ChoiceField(required=False, choices=[("", "All statuses")] + OnDutyRequest.STATUSES)})
    if f.is_valid() and f.cleaned_data["status"]:
        qs = qs.filter(status=f.cleaned_data["status"])
    return render_table(request, title="My on-duty requests", columns=["Dates", "Location / visit", "Reason", "Status", "Raised on"], qs=qs, filter_form=f,
                        row=lambda r: [cell(r.summary(), f"/hr/onduty/{r.pk}/"), cell(r.location[:50]), cell(r.reason[:50]), cell(r.get_status_display(), badge=BADGE[r.status]), cell(f"{timezone.localtime(r.created_at):%d %b %Y}")],
                        actions=[action("New on-duty request", "/hr/onduty/new/", "btn-primary", "briefcase"), action("Approvals waiting for me", "/hr/onduty/approvals/", "btn-outline-secondary", "check2-square")],
                        subtitle="For office-based employees who need to work outside the office. Approved by your reporting person, a Manager or the Founder; HR is informed.",
                        empty="You have not raised any on-duty request.")


@staff_only
def onduty_new(request):
    form = OnDutyForm(request.POST or None, request.FILES or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        req = form.save()
        onduty.submit(req, request.user)
        messages.success(request, "On-duty request submitted.")
        return redirect("hr:onduty_detail", pk=req.pk)
    return form_page(request, form, title="New on-duty request", submit="Submit request", multipart=True, breadcrumbs=[("On-duty", "/hr/onduty/")], cancel_url="/hr/onduty/",
                     help_text="Once approved, you can check in on those dates without the office-location check, and attendance reports show 'On duty' instead of absent.")


@staff_only
def onduty_detail(request, pk):
    req = get_object_or_404(OnDutyRequest.objects.select_related("user", "decided_by", "user__reports_to"), pk=pk)
    if not onduty.can_view(request.user, req):
        raise PermissionDenied
    return render(request, "hr/onduty_detail.html", {"req": req, "can_decide": req.status == OnDutyRequest.PENDING and onduty.can_decide(request.user, req), "decision_form": DecisionForm(),
                                                    "can_cancel": req.user_id == request.user.pk and req.status == OnDutyRequest.PENDING, "title": "On-duty request", "breadcrumbs": [("On-duty", "/hr/onduty/")]})


@staff_only
@require_POST
def onduty_decide(request, pk):
    decision = {"APPROVE": "APPROVE", "REJECT": "REJECT"}.get(request.POST.get("decision"))
    if not decision:
        raise PermissionDenied
    try:
        onduty.decide(pk, request.user, decision, request.POST.get("comment", ""))
        messages.success(request, "Approved." if decision == "APPROVE" else "Rejected.")
    except onduty.OnDutyError as e:
        messages.error(request, str(e))
    except OnDutyRequest.DoesNotExist:
        raise Http404
    return redirect("hr:onduty_detail", pk=pk)


@staff_only
@require_POST
def onduty_cancel(request, pk):
    try:
        onduty.cancel(pk, request.user)
        messages.success(request, "Request cancelled.")
    except onduty.OnDutyError as e:
        messages.error(request, str(e))
    return redirect("hr:onduty_detail", pk=pk)


@staff_only
def onduty_approvals(request):
    tabs = lambda h: [{"label": "Waiting for me", "url": "?", "active": not h}, {"label": "My approval history", "url": "?tab=history", "active": h}]  # noqa: E731
    if request.GET.get("tab") == "history":
        qs = OnDutyRequest.objects.filter(decided_by=request.user).select_related("user").order_by("-decided_at", "-pk")
        return render_table(request, title="On-duty approvals", subtitle="Every on-duty request you have decided.",
                            columns=["Employee", "Dates", "Location", "Reason", "My decision", "Decided on", ""], qs=qs,
                            row=lambda r: [cell(str(r.user), f"/hr/onduty/{r.pk}/"), cell(r.summary()), cell(r.location[:50]), cell(r.reason[:50]), cell(r.get_status_display(), badge=r.status),
                                           cell(f"{timezone.localtime(r.decided_at):%d %b %Y, %I:%M %p}" if r.decided_at else "-"), cell("View", f"/hr/onduty/{r.pk}/")],
                            empty="You have not decided any on-duty request yet.", extra={"tabs": tabs(True)})
    qs = OnDutyRequest.objects.filter(status=OnDutyRequest.PENDING).exclude(user=request.user).select_related("user", "user__reports_to")
    if request.user.role not in (R.MANAGER, R.FOUNDER):
        qs = qs.filter(user__reports_to=request.user)
    if request.user.role in (R.HR,) and not request.user.has_role(R.MANAGER, R.FOUNDER):
        qs = qs.filter(user__reports_to=request.user)  # HR monitors via the attendance pages; deciding is for the reporting person / Manager / Founder
    return render_table(request, title="On-duty approvals", columns=["Employee", "Dates", "Location", "Reason", ""], qs=qs,
                        row=lambda r: [cell(str(r.user), f"/hr/onduty/{r.pk}/"), cell(r.summary()), cell(r.location[:50]), cell(r.reason[:50]), cell("Review", f"/hr/onduty/{r.pk}/")],
                        empty="No on-duty request is waiting for you.", extra={"tabs": tabs(False)})


@staff_only
def onduty_file(request, pk):
    req = get_object_or_404(OnDutyRequest, pk=pk)
    if not req.document or not (onduty.can_view(request.user, req)):
        raise Http404
    log_audit("ONDUTY_DOCUMENT_ACCESSED", request=request, obj=req)
    name = req.document.name.lower()
    ctype = "application/pdf" if name.endswith(".pdf") else "image/png" if name.endswith(".png") else "image/jpeg"
    resp = FileResponse(req.document.open("rb"), content_type=ctype)
    resp["Content-Disposition"] = f'inline; filename="onduty-{req.pk}{name[name.rfind("."):]}"'
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


# ============================================================ lunch
@staff_only
@require_GET
def lunch_status_api(request):
    """Polled by the clock widget while on lunch: returns live used/remaining time and raises the 45-minute alert once."""
    st = services.lunch_status(request.user)
    if st["used_seconds"]:
        services.check_lunch_alerts(request.user)
    return JsonResponse({k: st[k] for k in ("used_seconds", "limit_seconds", "remaining_seconds", "level", "message", "on_lunch", "warn_seconds")})


@staff_only
def lunch_history(request):
    """Lunch usage per day. Default: the signed-in user. Leads can pick a team member (or the whole team); Founder / Manager / HR can pick anybody."""
    me = request.user
    if me.role in R.HR_VIEWERS:
        people = list(User.objects.filter(is_active=True, role__in=R.STAFF).exclude(pk=me.pk).order_by("first_name", "username"))
    else:
        people = list(User.objects.filter(is_active=True, role__in=R.STAFF, pk__in=scope.subordinate_ids(me)).exclude(pk=me.pk).order_by("first_name", "username"))
    allowed = {str(u.pk): u for u in people}
    who = (request.GET.get("user") or "").strip()
    multi = False
    if who == "all" and people:
        multi, target, qs_users = True, None, [me.pk] + [u.pk for u in people]
    elif who in allowed:
        target = allowed[who]
        qs_users = [target.pk]
    else:
        who, target, qs_users = "", me, [me.pk]
    cfg = HRSettings.load()
    qs = Attendance.objects.filter(user_id__in=qs_users, lunch_seconds__gt=0).select_related("user").order_by("-date", "user__first_name")
    alerts = {(a.user_id, a.date, a.kind) for a in LunchAlert.objects.filter(user_id__in=qs_users)}
    st = services.lunch_status(me) if target == me else None

    def row(a):
        over = max(a.lunch_seconds // 60 - cfg.lunch_minutes, 0)
        cells = [cell(f"{a.date:%d %b %Y}")]
        if multi:
            cells.append(cell(str(a.user)))
        cells += [cell(f"{a.lunch_seconds // 60} min" + (" (auto-deducted)" if a.lunch_auto else "")), cell(f"{max(cfg.lunch_minutes - a.lunch_seconds // 60, 0)} min"),
                  cell(f"{over} min over" if over and not a.lunch_auto else "Within allowance", badge="REJECTED" if over and not a.lunch_auto else "APPROVED"),
                  cell("Warned" if (a.user_id, a.date, LunchAlert.WARN) in alerts else "-")]
        return cells
    filter_form = None
    if people:
        choices = [("", "My own history"), ("all", "Everyone I can see")] + [(str(u.pk), f"{u}") for u in people]
        filter_form = FilterForm.build(request.GET, {"user": forms.ChoiceField(choices=choices, required=False, label="Show history of")})
    columns = ["Date"] + (["Person"] if multi else []) + ["Lunch used", "Remaining", "Result", "45-min alert"]
    title = "Lunch break history" + (" - everyone" if multi else "" if target == me else f" - {target}")
    return render_table(request, title=title, columns=columns, qs=qs, row=row, filter_form=filter_form,
                        subtitle=f"Allowance: {cfg.lunch_minutes} minutes per working day. A reminder appears at {cfg.lunch_warn_minutes} minutes.", empty="No lunch break recorded yet.", extra={"lunch_now": st})


# ============================================================ availability
@staff_only
def team_status(request):
    users = list(scope.visible_staff(request.user).select_related("reports_to", "presence").order_by("first_name", "username"))
    avail = services.availability_map(users)
    q = (request.GET.get("q") or "").strip().lower()
    want = request.GET.get("status") or ""
    rows, counts = [], {}
    for u in users:
        a = avail[u.pk]
        counts[a["code"]] = counts.get(a["code"], 0) + 1
        if q and q not in f"{u} {u.username} {u.employee_code} {u.email} {u.phone}".lower():
            continue
        if want and a["code"] != want:
            continue
        rows.append({"user": u, "code": a["code"], "label": a["label"], "note": a["note"], "since": a["since"], "on_duty": a["code"] == "ON_DUTY", "wfh": a["wfh"],
                     "duty_note": a["attendance"].duty_note if a["attendance"] else ""})
    order = {"AVAILABLE": 0, "WFH": 1, "ON_DUTY": 2, "IN_MEETING": 3, "BUSY": 4, "DND": 5, "AWAY": 6, "ON_LEAVE": 7, "OFFLINE": 8}
    rows.sort(key=lambda r: (order.get(r["code"], 9), str(r["user"])))
    return render(request, "hr/team_status.html", {"title": "Team availability", "rows": rows, "counts": counts, "statuses": services.Presence.STATUSES, "mine": services.get_presence(request.user),
                                                  "labels": services.AVAILABILITY_LABELS, "q": q, "want": want, "org_wide": request.user.role in R.HR_VIEWERS})


# ============================================================ team performance report
report_viewers = role_required(*R.REPORT_VIEWERS)


def _team_tasks_csv(request, members, kind, start, end):
    """Task-level download for the same teammates and period as the on-screen report (tasks due in the period, or completed in it)."""
    from django.db.models import Q

    from taskboard.models import Task

    qs = (Task.objects.filter(assigned_to__in=members).filter(Q(due_date__gte=start, due_date__lte=end) | Q(completed_at__date__gte=start, completed_at__date__lte=end))
          .select_related("assigned_to", "assigned_by").order_by("assigned_to__first_name", "assigned_to__username", "due_date", "pk"))
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="team_tasks_{kind}_{start}.csv"'
    w = csv.writer(resp)
    w.writerow(["Employee ID", "Teammate", "Role", "Task", "Assigned by", "Priority", "Status", "Progress %", "Start date", "Due date", "Completed on", "On time?", "Days overdue", "Created on"])
    t = today()
    for tk in qs:
        done_day = timezone.localtime(tk.completed_at).date() if tk.completed_at else None
        if tk.status == Task.DONE and done_day and tk.due_date:
            on_time, late_days = ("Yes" if done_day <= tk.due_date else "No"), max((done_day - tk.due_date).days, 0)
        elif tk.status in Task.OPEN and tk.due_date and tk.due_date < t:
            on_time, late_days = "Overdue", (t - tk.due_date).days
        else:
            on_time, late_days = "", 0
        u = tk.assigned_to
        w.writerow([u.employee_code, str(u), u.get_role_display(), tk.title, str(tk.assigned_by), tk.get_priority_display(), tk.get_status_display(), tk.progress,
                    tk.start_date.strftime("%d %b %Y") if tk.start_date else "", tk.due_date.strftime("%d %b %Y") if tk.due_date else "",
                    f"{timezone.localtime(tk.completed_at):%d %b %Y, %I:%M %p}" if tk.completed_at else "", on_time, late_days, f"{timezone.localtime(tk.created_at):%d %b %Y}"])
    log_audit("TEAM_TASKS_EXPORTED", request=request, comment=f"{kind} {start}")
    return resp


@report_viewers
def team_report(request):
    kind = "month" if request.GET.get("period") == "month" else "week"
    try:
        anchor = date.fromisoformat(request.GET.get("date") or "")
    except ValueError:
        anchor = today()
    start, end, label = teamreport.period_bounds(kind, anchor)
    members = scope.report_members(request.user).exclude(pk=request.user.pk).select_related("reports_to", "team").order_by("first_name", "username")
    lead = request.GET.get("lead") or ""
    if request.user.role in R.HR_VIEWERS and lead.isdigit():
        members = members.filter(pk__in=scope.subordinate_ids(get_object_or_404(User, pk=int(lead))))
    if request.GET.get("export") == "tasks":
        return _team_tasks_csv(request, members, kind, start, end)
    rows = teamreport.build(list(members), start, end)
    if request.GET.get("export") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="team_report_{kind}_{start}.csv"'
        w = csv.writer(resp)
        w.writerow(["Employee ID", "Name", "Role", "Working days", "Present", "Leave", "Sick leave", "Absent", "Late", "Hours", "WFH days", "On-duty days", "Lunch overruns", "Attendance %",
                    "Tasks due", "Done on time", "Overdue", "Task on-time %", "Admissions", "Lead conversations", "Recordings", "Tests conducted", "Projects reviewed"])
        for r in rows:
            e, tk = r["extra"], r["tasks"]
            w.writerow([r["user"].employee_code, str(r["user"]), r["user"].get_role_display(), r["working_days"], f"{r['present']:g}", f"{r['leave']:g}", f"{r['sick']:g}", f"{r['absent']:g}", r["late"], r["hours"], r["wfh"],
                        r["onduty"], r["lunch_over"], r["attendance_pct"] if r["attendance_pct"] is not None else "", tk["due"], tk["on_time"], tk["overdue"], r["task_pct"] if r["task_pct"] is not None else "",
                        e.get("admissions", ""), e.get("conversations", ""), e.get("recordings", ""), e.get("tests", ""), e.get("projects_reviewed", "")])
        log_audit("TEAM_REPORT_EXPORTED", request=request, comment=f"{kind} {start}")
        return resp
    leads = None
    if request.user.role in R.HR_VIEWERS:
        leads = User.objects.filter(is_active=True, role__in=R.TEAM_LEAD_ROLES + (R.MANAGER,)).order_by("first_name")
    avgs = [r["attendance_pct"] for r in rows if r["attendance_pct"] is not None]
    cards = [{"label": "Teammates", "value": len(rows), "icon": "people", "tone": "primary", "hint": label},
             {"label": "Average attendance", "value": f"{sum(avgs) / len(avgs):.0f}%" if avgs else "-", "icon": "calendar-check", "tone": "success", "hint": "present days / working days (leave excluded)"},
             {"label": "Late arrivals", "value": sum(r["late"] for r in rows), "icon": "alarm", "tone": "warning"},
             {"label": "Overdue tasks", "value": sum(r["tasks"]["overdue"] for r in rows), "icon": "exclamation-triangle", "tone": "danger"}]
    return render(request, "hr/team_report.html", {"title": "Team performance report", "rows": rows, "cards": cards, "kind": kind, "label": label, "start": start, "end": end, "leads": leads, "lead": lead,
                                                  "prev": teamreport.shift_period(kind, anchor, -1), "next": teamreport.shift_period(kind, anchor, 1), "is_current": start <= today() <= end})