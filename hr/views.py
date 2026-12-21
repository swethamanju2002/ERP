import calendar
import csv
from datetime import datetime
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.models import User
from core import roles as R
from core import changes
from core.audit import log_audit
from core.permissions import role_required
from core.utils import get_client_ip, inr_format, today
from core.viewkit import FilterForm, action, cell, form_page, render_table
from django import forms

from . import payroll, services, workflow
from .forms import (AttendanceEditForm, DecisionForm, EmployeeProfileForm, HolidayForm, HRSettingsForm, RequestForm, SalaryForm)
from .models import Attendance, AttendanceSession, Holiday, HRSettings, Payslip, Request, RequestStep, SalaryStructure

staff_only = role_required(*R.STAFF)
hr_viewers = role_required(*R.HR_VIEWERS)
hr_editors = role_required(*R.HR_EDITORS)
payroll_viewers = role_required(*R.PAYROLL_VIEWERS)
config_editors = role_required(*R.HR_EDITORS, R.MANAGER)  # a Manager may propose; the Founder approves (core.changes)


def _month_ctx(year, month):
    py, pm = services.shift_month(year, month, -1)
    ny, nm = services.shift_month(year, month, 1)
    return {"year": year, "month": month, "month_label": f"{calendar.month_name[month]} {year}", "month_value": f"{year}-{month:02d}",
            "prev_month": f"{py}-{pm:02d}", "next_month": f"{ny}-{nm:02d}", "is_current_month": (year, month) == (today().year, today().month)}


def _back(request, default="hr:me"):
    nxt = request.POST.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect(default)


def _month_page(request, target, *, own):
    year, month = services.parse_month(request.GET.get("month"))
    data = services.month_grid(target, year, month)
    s = data["summary"]
    cards = [
        {"label": "Present days", "value": f"{s['present']:g}", "icon": "check2-circle", "tone": "success", "hint": f"of {int(s['working_days_total'])} working days this month"},
        {"label": "Leave taken", "value": f"{s['leave']:g}", "icon": "calendar2-x", "tone": "info", "hint": f"{s['sick_leave']:g} sick · {s['leave'] - s['comp_leave'] - s['sick_leave']:g} casual · {s['comp_leave']:g} compensatory"},
        {"label": "Absent", "value": f"{s['absent']:g}", "icon": "x-circle", "tone": "danger", "hint": "unexplained, counted as loss of pay"},
        {"label": "Late arrivals", "value": f"{s['late']:g}", "icon": "alarm", "tone": "warning", "hint": f"grace {HRSettings.load().grace_minutes} min"},
        {"label": "Hours worked", "value": services.fmt_seconds(s["seconds"]), "icon": "stopwatch", "tone": "primary", "hint": f"permissions: {services.fmt_hm(s['permission_hours'])}"},
    ]
    first_weekday = data["days"][0]["weekday"]
    ctx = {"days": data["days"], "summary": s, "cards": cards, "blank_cells": range(first_weekday), "target": target, "own": own, "title": "My attendance" if own else f"Attendance - {target}",
           "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], **_month_ctx(year, month)}
    return ctx


# ================================================================== employee: attendance
@staff_only
def me(request):
    from .dashboards import employee_ctx

    return render(request, "hr/me.html", employee_ctx(request))


def _geo(request):
    """Location the browser sent with the form (lat, lng, accuracy), or None."""
    try:
        lat, lng = float(request.POST.get("lat", "")), float(request.POST.get("lng", ""))
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return None
        acc = request.POST.get("acc", "")
        return {"lat": lat, "lng": lng, "accuracy": float(acc) if acc not in ("", None) else None}
    except (TypeError, ValueError):
        return None


@staff_only
@require_POST
def check_in(request):
    try:
        att = services.check_in(request.user, ip=get_client_ip(request), geo=_geo(request), on_duty=request.POST.get("mode") == "duty", duty_note=request.POST.get("duty_note", ""))
        log_audit("CHECK_IN", request=request, obj=att)
        try:
            services.notify_overdue_tasks_on_checkin(request.user)
        except Exception:  # a reminder must never block a check-in
            pass
        messages.success(request, f"Checked in at {timezone.localtime():%I:%M %p}." + (" You are marked late today." if att.is_late and att.sessions.count() == 1 else ""))
    except services.AttendanceError as e:
        messages.error(request, str(e))
    return _back(request)


@staff_only
@require_POST
def presence_set(request):
    if request.POST.get("status") not in dict(services.Presence.STATUSES):
        messages.error(request, "Unknown status.")
        return _back(request)
    try:
        services.set_presence(request.user, request.POST.get("status", ""), request.POST.get("note", ""))
        messages.success(request, f"Your status is now {services.PRESENCE_LABELS[request.POST['status']]}.")
    except services.AttendanceError as e:
        messages.error(request, str(e))
    return _back(request)


@staff_only
@require_POST
def lunch_start(request):
    try:
        services.start_lunch(request.user)
        lim = HRSettings.load().lunch_minutes
        messages.success(request, f"Lunch break started at {timezone.localtime():%I:%M %p} - your work clock is paused. Please be back within {lim} minutes.")
    except services.AttendanceError as e:
        messages.error(request, str(e))
    return _back(request)


@staff_only
@require_POST
def lunch_end(request):
    try:
        att = services.end_lunch(request.user)
        over = max(att.lunch_seconds // 60 - HRSettings.load().lunch_minutes, 0)
        messages.success(request, "Welcome back - work clock resumed." + (f" Your break ran {over} minute(s) over the allowed time." if over else ""))
    except services.AttendanceError as e:
        messages.error(request, str(e))
    return _back(request)


@staff_only
@require_POST
def check_out(request):
    try:
        att = services.check_out(request.user, geo=_geo(request))
        log_audit("CHECK_OUT", request=request, obj=att)
        messages.success(request, f"Checked out at {timezone.localtime():%I:%M %p}. Worked today so far: {services.fmt_seconds(att.worked_seconds)}.")
    except services.AttendanceError as e:
        messages.error(request, str(e))
    return _back(request)


@staff_only
@require_POST
def geo_ping(request):
    """Silent position report from an open page: leaving the office radius checks a WFO employee out automatically."""
    from django.http import JsonResponse

    try:
        strikes = int(request.POST.get("strikes", "1"))
    except ValueError:
        strikes = 1
    result = services.geo_ping(request.user, _geo(request), strikes, mobile=request.POST.get("mobile") == "1")
    if result == "OUT":
        log_audit("CHECK_OUT_AUTO_GEOFENCE", request=request, comment="Left the office radius")
    return JsonResponse({"result": result})


# ================================================================== employee: requests
STATUS_BADGE = {Request.PENDING: "SUBMITTED", Request.APPROVED: "APPROVED", Request.REJECTED: "REJECTED", Request.CANCELLED: "CANCELLED"}


@staff_only
def request_list(request):
    qs = Request.objects.filter(user=request.user)
    f = FilterForm.build(request.GET, {"status": forms.ChoiceField(required=False, choices=[("", "All statuses")] + Request.STATUSES),
                                       "kind": forms.ChoiceField(required=False, choices=[("", "All types")] + Request.KINDS),
                                       "leave_type": forms.ChoiceField(required=False, label="Leave type", choices=[("", "Sick & casual")] + Request.LEAVE_TYPES)})
    if f.is_valid():
        if f.cleaned_data["status"]:
            qs = qs.filter(status=f.cleaned_data["status"])
        if f.cleaned_data["kind"]:
            qs = qs.filter(kind=f.cleaned_data["kind"])
        if f.cleaned_data["leave_type"]:
            qs = qs.filter(kind=Request.LEAVE, leave_type=f.cleaned_data["leave_type"])

    def row(r):
        return [cell(r.type_label, f"/hr/requests/{r.pk}/"), cell(r.summary()), cell(r.reason[:60]), cell(r.get_status_display(), badge=STATUS_BADGE[r.status]),
                cell(f"{timezone.localtime(r.created_at):%d %b %Y}")]

    acts = [action("Leave", "/hr/requests/new/LEAVE/", "btn-primary", "calendar2-x"), action("Work from home", "/hr/requests/new/WFH/", "btn-outline-primary", "house-door"),
            action("On duty", "/hr/onduty/new/", "btn-outline-primary", "briefcase"), action("Permission", "/hr/requests/new/PERMISSION/", "btn-outline-primary", "clock"),
            action("Comp. leave", "/hr/requests/new/COMP_LEAVE/", "btn-outline-primary", "arrow-repeat"), action("Comp. permission", "/hr/requests/new/COMP_PERMISSION/", "btn-outline-primary", "arrow-repeat"),
            action("Missed check-in/out", "/hr/requests/new/REGULARIZE/", "btn-outline-dark", "pencil-square")]
    boss = request.user.reports_to
    sub = f"Approval order: {boss} (reporting person) → HR and Manager → Founder." if boss else "You have no reporting person set; requests go to HR and Manager, then the Founder."
    return render_table(request, title="My requests", subtitle=sub, columns=["Type", "Details", "Reason", "Status", "Raised on"], qs=qs, row=row, filter_form=f, actions=acts,
                        empty="You have not raised any request yet.")


@staff_only
def request_new(request, kind):
    if kind not in dict(Request.KINDS):
        raise PermissionDenied
    form = RequestForm(request.POST or None, user=request.user, kind=kind)
    if request.method == "POST" and form.is_valid():
        req = form.save()
        workflow.submit(req, request.user)
        messages.success(request, "Request submitted." if req.status == Request.PENDING else "Request recorded and approved (no approver above you).")
        if getattr(form, "over_limit_note", ""):
            messages.warning(request, form.over_limit_note)
        return redirect("hr:request_detail", pk=req.pk)
    name = dict(Request.KINDS)[kind]
    return form_page(request, form, title=f"New {name.lower()} request", submit="Submit request", breadcrumbs=[("My requests", "/hr/requests/")], cancel_url="/hr/requests/",
                     extra={"lop_warning": form.lop_warning()},
                     help_text=("HR decides this one. When approved, the times you enter become your attendance for that day." if kind == Request.REGULARIZE
                                else "Work from home needs approval from ALL of: your reporting person, then HR and the Manager, and finally the Founder." if kind == Request.WFH
                                else (form.permission_note() + " " if kind == Request.PERMISSION else "") + "It goes to your reporting person first, then HR and the Manager, and finally the Founder."))


@staff_only
def request_detail(request, pk):
    req = get_object_or_404(Request.objects.select_related("user", "user__reports_to"), pk=pk)
    if not workflow.can_view(request.user, req):
        raise PermissionDenied
    steps = list(req.steps.select_related("approver", "acted_by"))
    mine = [s for s in workflow.actionable_steps(request.user) if s.request_id == req.pk]
    low = min((s.order for s in steps if s.status == RequestStep.WAITING), default=None)
    for s in steps:
        s.is_current = req.status == Request.PENDING and s.status == RequestStep.WAITING and s.order == low
    return render(request, "hr/request_detail.html", {"req": req, "steps": steps, "my_step": mine[0] if mine else None, "decision_form": DecisionForm(),
                                                     "can_cancel": req.user_id == request.user.pk and req.status == Request.PENDING, "title": f"{req.type_label} request",
                                                     "breadcrumbs": [("My requests", "/hr/requests/")]})


@staff_only
@require_POST
def request_decide(request, step_pk):
    decision = "APPROVE" if request.POST.get("decision") == "APPROVE" else "REJECT" if request.POST.get("decision") == "REJECT" else None
    step = get_object_or_404(RequestStep, pk=step_pk)
    if decision is None:
        raise PermissionDenied
    try:
        workflow.decide(step.pk, request.user, decision, request.POST.get("comment", ""))
        messages.success(request, "Approved." if decision == "APPROVE" else "Rejected.")
    except workflow.WorkflowError as e:
        messages.error(request, str(e))
    return redirect("hr:request_detail", pk=step.request_id)


@staff_only
@require_POST
def request_cancel(request, pk):
    try:
        workflow.cancel(pk, request.user)
        messages.success(request, "Request cancelled.")
    except workflow.WorkflowError as e:
        messages.error(request, str(e))
    return redirect("hr:request_detail", pk=pk)


def _chain(req):
    """One-line approval trail, e.g. 'Reporting person: Approved > HR: Approved > Manager: Pending'."""
    return " > ".join(f"{s.get_stage_display()}: {s.get_status_display()}" for s in req.steps.all() if s.status != RequestStep.SKIPPED)


def _tabs(request, history):
    return [{"label": "Waiting for me", "url": "?", "active": not history}, {"label": "My approval history", "url": "?tab=history", "active": history}]


@staff_only
def approvals(request):
    history = request.GET.get("tab") == "history"
    if history:
        qs = (RequestStep.objects.filter(acted_by=request.user, status__in=(RequestStep.APPROVED, RequestStep.REJECTED))
              .select_related("request", "request__user").prefetch_related("request__steps").order_by("-acted_at", "-pk"))

        def hrow(s):
            r = s.request
            return [cell(str(r.user), f"/hr/requests/{r.pk}/"), cell(r.type_label), cell(r.summary()), cell(s.get_stage_display()),
                    cell(s.get_status_display(), badge=s.status), cell(f"{timezone.localtime(s.acted_at):%d %b %Y, %I:%M %p}" if s.acted_at else "-"),
                    cell(s.comment[:60]), cell(_chain(r)), cell(r.get_status_display(), badge=r.status), cell("View", f"/hr/requests/{r.pk}/")]

        return render_table(request, title="Approvals", subtitle="Every request you have approved or rejected, with the full approval trail.",
                            columns=["Employee", "Type", "Details", "My stage", "My decision", "Decided on", "My comment", "Approval trail", "Request status", ""],
                            qs=qs, row=hrow, empty="You have not decided any request yet.", extra={"tabs": _tabs(request, True)})
    steps = workflow.actionable_steps(request.user, strict=True)

    def row(s):
        r = s.request
        return [cell(str(r.user), f"/hr/requests/{r.pk}/"), cell(r.type_label), cell(r.summary()), cell(r.reason[:60]), cell(s.get_stage_display()),
                cell(f"{timezone.localtime(r.created_at):%d %b %Y}"), cell("Review", f"/hr/requests/{r.pk}/")]

    return render_table(request, title="Approvals", subtitle="Requests where an earlier stage is already complete and the decision is yours.",
                        columns=["Employee", "Type", "Details", "Reason", "My stage", "Raised", ""], qs=steps, row=row, empty="Nothing is waiting for your approval.",
                        extra={"tabs": _tabs(request, False)})


# ================================================================== employee: payslips
@staff_only
def my_payslips(request):
    qs = Payslip.objects.filter(user=request.user, status=Payslip.FINAL)
    return render_table(request, title="My payslips", columns=["Month", "Paid days", "LOP days", "Gross", "Net pay", ""], qs=qs,
                        row=lambda p: [cell(f"{calendar.month_name[p.month]} {p.year}", f"/hr/payslips/{p.pk}/"), cell(f"{p.paid_days:g} / {p.days_in_month}"), cell(f"{p.lop_days:g}"),
                                       cell(f"Rs. {inr_format(p.gross)}", cls="text-end"), cell(f"Rs. {inr_format(p.net)}", cls="text-end"), cell("View", f"/hr/payslips/{p.pk}/")],
                        empty="No finalised payslip yet.")


@staff_only
def payslip_detail(request, pk):
    p = get_object_or_404(Payslip.objects.select_related("user"), pk=pk)
    own = p.user_id == request.user.pk and p.status == Payslip.FINAL
    if not (own or request.user.role in R.PAYROLL_VIEWERS):
        raise PermissionDenied
    return render(request, "hr/payslip.html", {"p": p, "month_name": calendar.month_name[p.month], "title": f"Payslip {calendar.month_name[p.month]} {p.year}"})


# ================================================================== HR: dashboard / monitoring
def _tracked_users():
    return User.objects.filter(is_active=True, track_attendance=True, role__in=R.STAFF).select_related("reports_to").order_by("first_name", "username")


@hr_viewers
def dashboard(request):
    from .dashboards import hr_context

    ctx = hr_context(request)
    template = ctx.pop("template")
    ctx["title"] = "HR dashboard"
    return render(request, template, ctx)


@hr_viewers
def attendance_monitor(request):
    year, month = services.parse_month(request.GET.get("month"))
    users = _tracked_users()
    q = (request.GET.get("q") or "").strip()
    if q:
        from django.db.models import Q
        users = users.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(username__icontains=q) | Q(employee_code__icontains=q))
    role = request.GET.get("role")
    if role in dict(R.CHOICES):
        users = users.filter(role=role)
    users = list(users)
    data = services.bulk_month(users, year, month)
    rows = [{"user": u, "days": data[u.pk]["days"], "s": data[u.pk]["summary"]} for u in users]
    if request.GET.get("export") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="attendance_{year}-{month:02d}.csv"'
        w = csv.writer(resp)
        w.writerow(["Employee code", "Name", "Role", "Present", "Leave (all)", "Sick leave", "Casual leave", "Comp leave", "Absent", "Late", "Hours worked", "Permission hours"] + [str(i) for i in range(1, calendar.monthrange(year, month)[1] + 1)])
        for r in rows:
            s = r["s"]
            w.writerow([r["user"].employee_code, str(r["user"]), r["user"].get_role_display(), f"{s['present']:g}", f"{s['leave']:g}", f"{s['sick_leave']:g}", f"{s['leave'] - s['comp_leave'] - s['sick_leave']:g}", f"{s['comp_leave']:g}", f"{s['absent']:g}", f"{s['late']:g}",
                        f"{s['seconds'] / 3600:.2f}", f"{s['permission_hours']:.2f}"] + [d["code"] for d in r["days"]])
        log_audit("ATTENDANCE_EXPORTED", request=request, comment=f"{year}-{month:02d}")
        return resp
    return render(request, "hr/attendance_monitor.html", {"rows": rows, "day_numbers": range(1, calendar.monthrange(year, month)[1] + 1), "q": q, "role": role or "", "roles": R.CHOICES,
                                                         "title": "Attendance monitor", "legend": services.CODE_LABELS, **_month_ctx(year, month)})


@staff_only
def employee_attendance(request, pk):
    target = get_object_or_404(User, pk=pk, role__in=R.STAFF)
    if not (request.user.role in R.HR_VIEWERS or target.reports_to_id == request.user.pk or target.pk == request.user.pk):
        raise PermissionDenied
    ctx = _month_page(request, target, own=False)
    ctx["can_edit"] = request.user.role in R.HR_EDITORS
    ctx["edit_form"] = AttendanceEditForm(initial={"date": today()}) if ctx["can_edit"] else None
    ctx["breadcrumbs"] = [("Attendance monitor", "/hr/attendance/")] if request.user.role in R.HR_VIEWERS else []
    return render(request, "hr/employee_attendance.html", ctx)


@hr_editors
@require_POST
def attendance_edit(request, pk):
    target = get_object_or_404(User, pk=pk, role__in=R.STAFF)
    form = AttendanceEditForm(request.POST)
    if not form.is_valid():
        messages.error(request, "; ".join(f"{k}: {v[0]}" for k, v in form.errors.items()))
        return redirect("hr:employee_attendance", pk=pk)
    d = form.cleaned_data
    if d["date"] == today():  # today can be corrected only after the person has checked out for the day
        sess = list(AttendanceSession.objects.filter(attendance__user=target, attendance__date=d["date"]))
        if not sess or any(x.check_out is None for x in sess):
            messages.error(request, f"{target} has not checked out today yet. Today's attendance can be corrected only after they check out.")
            return redirect("hr:employee_attendance", pk=pk)
    att, _ = Attendance.objects.get_or_create(user=target, date=d["date"])
    before = {"status": att.status, "manual": att.is_manual, "worked": att.worked_seconds}
    if d["check_in"] and d["check_out"]:
        att.sessions.all().delete()
        AttendanceSession.objects.create(attendance=att, check_in=timezone.make_aware(datetime.combine(d["date"], d["check_in"])),
                                         check_out=timezone.make_aware(datetime.combine(d["date"], d["check_out"])))
    att.is_manual = d["status"] != "AUTO"
    if att.is_manual:
        att.status = d["status"]
    att.edited_by, att.edit_reason = request.user, d["reason"]
    att.save()
    services.recompute(att)
    log_audit("ATTENDANCE_EDITED", request=request, obj=att, previous=before, new={"status": att.status, "manual": att.is_manual, "worked": att.worked_seconds}, comment=d["reason"])
    messages.success(request, f"Attendance for {d['date']:%d %b} updated.")
    return redirect(f"/hr/employees/{pk}/attendance/?month={d['date']:%Y-%m}")


@hr_viewers
def employees(request):
    qs = User.objects.filter(role__in=R.STAFF).select_related("reports_to").order_by("first_name", "username")
    f = FilterForm.build(request.GET, {"q": forms.CharField(required=False, label="Search"), "active": forms.ChoiceField(required=False, label="Status", choices=[("", "All"), ("1", "Active"), ("0", "Disabled")])})
    if f.is_valid():
        q = f.cleaned_data["q"]
        if q:
            from django.db.models import Q
            qs = qs.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(username__icontains=q) | Q(employee_code__icontains=q))
        if f.cleaned_data["active"]:
            qs = qs.filter(is_active=f.cleaned_data["active"] == "1")
    editor = request.user.role in R.HR_EDITORS

    def row(u):
        r = [cell(u.employee_code or "-"), cell(str(u), f"/hr/employees/{u.pk}/attendance/"), cell(u.get_role_display()), cell(u.designation or "-"),
             cell(str(u.reports_to) if u.reports_to else "-"), cell(f"{u.joining_date:%d %b %Y}" if u.joining_date else "-"),
             cell(f"{u.shift_start:%I:%M %p}-{u.shift_end:%I:%M %p}" if u.shift_start and u.shift_end else "company hours"),
             cell("Active" if u.is_active else "Disabled", badge="ACTIVE" if u.is_active else "CANCELLED")]
        r.append(cell("Edit", f"/hr/employees/{u.pk}/edit/") if editor else cell(""))
        return r

    return render_table(request, title="Employees", columns=["Code", "Name", "Role", "Designation", "Reports to", "Joined", "Login-Logout", "Status", ""], qs=qs, row=row, filter_form=f,
                        subtitle="Click a name to see that person's monthly attendance. New logins are created under Users.")


@hr_editors
def employee_edit(request, pk):
    target = get_object_or_404(User, pk=pk, role__in=R.STAFF)
    form = EmployeeProfileForm(request.POST or None, instance=target)
    if request.method == "POST" and form.is_valid():
        before = {"reports_to": target.reports_to_id, "designation": target.designation}
        form.save()
        log_audit("EMPLOYEE_PROFILE_UPDATED", request=request, obj=target, previous=before, new={"reports_to": target.reports_to_id, "designation": target.designation})
        messages.success(request, "Employee profile saved.")
        return redirect("hr:employees")
    return form_page(request, form, title=f"Edit {target}", breadcrumbs=[("Employees", "/hr/employees/")], cancel_url="/hr/employees/")


# ================================================================== HR: salary / payroll
@payroll_viewers
def salary_list(request):
    users = User.objects.filter(role__in=R.STAFF, is_active=True).select_related("salary").order_by("first_name", "username")
    editor = request.user.role in R.HR_EDITORS

    def row(u):
        s = getattr(u, "salary", None)
        r = [cell(u.employee_code or "-"), cell(str(u)), cell(u.get_role_display()), cell(f"Rs. {inr_format(s.gross)}", cls="text-end") if s else cell("Not set"),
             cell(f"Rs. {inr_format(s.fixed_deductions)}", cls="text-end") if s else cell("-")]
        r.append(cell("Set / edit", f"/hr/salary/{u.pk}/") if editor else cell(""))
        return r

    return render_table(request, title="Salary structures", subtitle="Monthly figures. Pay is calculated from attendance in Payroll.", columns=["Code", "Name", "Role", "Monthly gross", "Fixed deductions", ""],
                        qs=users, row=row)


@hr_editors
def salary_edit(request, pk):
    target = get_object_or_404(User, pk=pk, role__in=R.STAFF)
    sal = SalaryStructure.objects.filter(user=target).first()
    form = SalaryForm(request.POST or None, instance=sal)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        before = {"gross": str(sal.gross)} if sal else None
        obj.user, obj.updated_by = target, request.user
        obj.save()
        log_audit("SALARY_UPDATED", request=request, obj=obj, previous=before, new={"gross": str(obj.gross), "user": target.username})
        messages.success(request, "Salary structure saved.")
        return redirect("hr:salary_list")
    return form_page(request, form, title=f"Salary - {target}", breadcrumbs=[("Salary structures", "/hr/salary/")], cancel_url="/hr/salary/",
                     help_text="Changes apply to payslips generated afterwards; finalised payslips never change.")


@payroll_viewers
def payroll_page(request):
    year, month = services.parse_month(request.GET.get("month"))
    slips = Payslip.objects.filter(year=year, month=month).select_related("user")
    if request.GET.get("export") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="payroll_{year}-{month:02d}.csv"'
        w = csv.writer(resp)
        w.writerow(["Employee code", "Name", "Days in month", "Paid days", "LOP days", "Basic", "HRA", "Allowances", "Earned gross", "Incentive", "PF", "Tax", "Other deductions", "Net pay", "Status"])
        for p in slips:
            w.writerow([p.user.employee_code, str(p.user), p.days_in_month, p.paid_days, p.lop_days, p.basic, p.hra, p.allowances, p.gross, p.incentive, p.pf_deduction, p.tax_deduction, p.other_deduction, p.net, p.status])
        log_audit("PAYROLL_EXPORTED", request=request, comment=f"{year}-{month:02d}")
        return resp
    total_gross = sum((p.gross for p in slips), Decimal("0"))
    total_net = sum((p.net for p in slips), Decimal("0"))
    ctx = {"slips": slips, "title": "Payroll", "total_gross": total_gross, "total_net": total_net, "drafts": sum(1 for p in slips if p.status == Payslip.DRAFT),
           "missing": User.objects.filter(is_active=True, role__in=R.STAFF, salary__isnull=True).count(), "can_run": request.user.role in R.HR_EDITORS,
           "future": (year, month) > (today().year, today().month), **_month_ctx(year, month)}
    return render(request, "hr/payroll.html", ctx)


@hr_editors
@require_POST
def payroll_generate(request):
    year, month = services.parse_month(request.POST.get("month"))
    try:
        made, skipped = payroll.generate(year, month, request.user)
    except ValueError as e:
        messages.error(request, str(e))
        return redirect(f"/hr/payroll/?month={year}-{month:02d}")
    log_audit("PAYROLL_GENERATED", request=request, comment=f"{year}-{month:02d}: {made} drafts, {skipped} finalised kept")
    messages.success(request, f"{made} draft payslip(s) calculated" + (f"; {skipped} finalised one(s) left unchanged." if skipped else "."))
    return redirect(f"/hr/payroll/?month={year}-{month:02d}")


@hr_editors
@require_POST
def payroll_finalize(request):
    year, month = services.parse_month(request.POST.get("month"))
    n = payroll.finalize(year, month, request.user)
    log_audit("PAYROLL_FINALIZED", request=request, comment=f"{year}-{month:02d}: {n} payslips")
    messages.success(request, f"{n} payslip(s) finalised and employees notified.")
    return redirect(f"/hr/payroll/?month={year}-{month:02d}")


# ================================================================== HR: holidays & settings
@hr_viewers
def holidays(request):
    editor = request.user.role in R.HR_EDITORS or request.user.role == R.MANAGER
    ytxt = request.GET.get("year") or ""
    qs = Holiday.objects.filter(date__year=int(ytxt) if ytxt.isdigit() else today().year)
    return render_table(request, title="Holidays", columns=["Date", "Day", "Holiday", "", ""], qs=qs, row=lambda h: [cell(f"{h.date:%d %b %Y}"), cell(f"{h.date:%A}"), cell(h.name),
                        cell("Edit", f"/hr/holidays/{h.pk}/edit/") if editor else cell(""), cell("Delete", f"/hr/holidays/{h.pk}/delete/", cls="post") if editor else cell("")],
                        actions=[action("Add holiday", "/hr/holidays/new/", "btn-primary", "plus-circle")] if editor else [], empty="No holidays added for this year.")


@config_editors
def holiday_new(request):
    form = HolidayForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if changes.needs_approval(request.user):
            changes.propose_form(request, "holiday", form, title=f"Add holiday: {form.cleaned_data['name']} ({form.cleaned_data['date']:%d %b %Y})")
            messages.info(request, "Sent to the Founder for approval.")
            return redirect("hr:holidays")
        h = form.save()
        log_audit("HOLIDAY_ADDED", request=request, obj=h, new={"date": str(h.date), "name": h.name})
        messages.success(request, "Holiday added.")
        return redirect("hr:holidays")
    return form_page(request, form, title="Add holiday", breadcrumbs=[("Holidays", "/hr/holidays/")], cancel_url="/hr/holidays/")


@config_editors
def holiday_edit(request, pk):
    h = get_object_or_404(Holiday, pk=pk)
    form = HolidayForm(request.POST or None, instance=h)
    if request.method == "POST" and form.is_valid():
        if changes.needs_approval(request.user):
            changes.propose_form(request, "holiday", form, instance=h, title=f"Change holiday: {h.name} ({h.date:%d %b %Y})")
            messages.info(request, "Sent to the Founder for approval.")
            return redirect("hr:holidays")
        before = {"date": str(h.date), "name": h.name}
        h = form.save()
        log_audit("HOLIDAY_EDITED", request=request, obj=h, previous=before, new={"date": str(h.date), "name": h.name})
        messages.success(request, "Holiday updated.")
        return redirect("hr:holidays")
    return form_page(request, form, title="Edit holiday", breadcrumbs=[("Holidays", "/hr/holidays/")], cancel_url="/hr/holidays/")


@config_editors
@require_POST
def holiday_delete(request, pk):
    h = get_object_or_404(Holiday, pk=pk)
    if changes.needs_approval(request.user):
        changes.propose_delete(request, "holiday_delete", h, title=f"Remove holiday: {h.name}")
        messages.info(request, "Sent to the Founder for approval.")
        return redirect("hr:holidays")
    log_audit("HOLIDAY_DELETED", request=request, obj=h, previous={"date": str(h.date), "name": h.name})
    h.delete()
    messages.success(request, "Holiday removed.")
    return redirect("hr:holidays")


@config_editors
def hr_settings(request):
    form = HRSettingsForm(request.POST or None, instance=HRSettings.load())
    if request.method == "POST" and form.is_valid():
        if changes.needs_approval(request.user):
            changes.propose_form(request, "hr_settings", form, instance=HRSettings.load(), title="Change HR settings")
            messages.info(request, "Sent to the Founder for approval.")
            return redirect("hr:settings")
        form.save()
        log_audit("HR_SETTINGS_UPDATED", request=request, new={k: str(v) for k, v in form.cleaned_data.items()})
        messages.success(request, "HR settings saved.")
        return redirect("hr:settings")
    return form_page(request, form, title="HR settings", cancel_url="/hr/", help_text="Working hours, week-offs, leave policy, lunch and the office location used by attendance and payroll.",
                     template="hr/settings.html", extra={"cfg": HRSettings.load()})