"""Daily productivity sheet pages (My Work > Daily Report)."""
from django.contrib import messages
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from accounts.models import User
from core import dailyreport as D
from core import roles as R
from core.permissions import role_required
from core.utils import today
from core.viewkit import action, cell, form_page, render_table
from . import productivity, scope
from .forms import ProductivityReplyForm, ProductivityReportForm
from .models import ProductivityReply, ProductivityReport

viewers = role_required(*R.PRODUCTIVITY_VIEWERS)
reporters = role_required(*R.PRODUCTIVITY_REPORTERS)


def _scope(user):
    people = User.objects.filter(Q(role__in=R.PRODUCTIVITY_REPORTERS) | Q(productivity_reports__isnull=False), is_active=True).distinct().order_by("first_name", "username")
    if user.role not in (R.FOUNDER, R.MANAGER, R.HR):
        people = people.filter(pk__in=scope.subordinate_ids(user, include_self=True) | scope.department_ids(user))
    return ProductivityReport.objects.select_related("user").filter(user__in=people), people


@viewers
def daily_reports(request):
    qs, people = _scope(request.user)
    form = D.filter_form(request, people)
    qs = D.apply_filters(qs, form)
    fmt = request.GET.get("export")
    if fmt in ("xlsx", "csv"):
        headers = ["Date", "By", "Role", "Tasks planned", "Tasks completed", "Blockers", "Hours worked", "Tomorrow's plan"]
        rows = [[f"{r.date:%d %b %Y}", str(r.user), r.user.get_role_display(), r.tasks_planned, r.tasks_completed, r.blockers, float(r.hours_worked), r.tomorrow_plan] for r in qs]
        return D.export(request, fmt, title="Daily productivity sheets", headers=headers, rows=rows, filename=f"daily_productivity_{today():%Y%m%d}")
    me = request.user.pk
    names = {u.pk: (u.get_full_name() or u.username) for u in User.objects.all()}

    def who(r):
        to = ", ".join(names.get(i, "?") for i in r.to_ids) or "-"
        return cell(f"{to}" + (f" (+{len(r.cc_ids)} CC)" if r.cc_ids else ""))

    def reply_cell(r):
        if r.replies.exists():
            return cell(f"{r.replies.count()} repl{'y' if r.replies.count() == 1 else 'ies'}", f"/hr/daily/{r.pk}/", cls="text-success")
        if r.awaiting_reply():
            return cell("Reply needed" if me in r.to_ids else "Awaiting reply", f"/hr/daily/{r.pk}/", cls="text-danger fw-semibold" if me in r.to_ids else "text-warning")
        return cell("-")

    row = lambda r: [cell(f"{r.date:%d %b %Y}", f"/hr/daily/{r.pk}/"), cell(str(r.user)), cell(r.tasks_completed[:90]), cell(r.blockers[:40] or "-"), cell(f"{r.hours_worked:g}"), who(r.ensure_recipients()), reply_cell(r)]  # noqa: E731
    acts = D.download_actions(request)
    if request.user.role in R.PRODUCTIVITY_REPORTERS:
        acts.insert(0, action("Submit today's report", "/hr/daily/new/", "btn-primary", "journal-check"))
    sub = "Every report." if request.user.role in (R.FOUNDER, R.MANAGER, R.HR) else "Your reports and your team's."
    owed = [r for r in qs if r.ensure_recipients().awaiting_reply() and me in r.to_ids]
    if owed:
        sub += f" You still have {len(owed)} report{'s' if len(owed) != 1 else ''} to reply to (open the row marked 'Reply needed')."
    return render_table(request, title="Daily reports", subtitle=sub, qs=qs, row=row, filter_form=form, actions=acts,
                        columns=["Date", "By", "Tasks completed", "Blockers", "Hours", "To", "Reply"], empty="No reports match.")


@reporters
def daily_new(request):
    form = ProductivityReportForm(request.POST or None, user=request.user, initial={"date": today()})
    if request.method == "POST" and form.is_valid():
        r = form.save(commit=False)
        r.user = request.user
        r.save()
        productivity.send_report(r)
        messages.success(request, "Daily report submitted and e-mailed.")
        return redirect("hr:daily_reports")
    return form_page(request, form, title="Daily productivity sheet", submit="Submit & e-mail", breadcrumbs=[("Daily reports", "/hr/daily/")], cancel_url="/hr/daily/",
                     help_text="Write one task per line. This is e-mailed to your reporting person, with the Founder, Manager, HR and your department lead in CC.")


@viewers
def daily_detail(request, pk):
    qs, _ = _scope(request.user)
    report = qs.filter(pk=pk).first()
    if report is None:  # a recipient is allowed even if the usual scope would not show it (e.g. the reporting person changed later)
        report = get_object_or_404(ProductivityReport.objects.select_related("user"), pk=pk)
        if not productivity.can_reply(report, request.user):
            raise Http404
    report.ensure_recipients()
    allowed = productivity.can_reply(report, request.user)
    form = ProductivityReplyForm(request.POST or None)
    if request.method == "POST":
        if not allowed:
            from django.core.exceptions import PermissionDenied

            raise PermissionDenied
        if form.is_valid():
            reply = ProductivityReply.objects.create(report=report, user=request.user, message=form.cleaned_data["message"])
            productivity.send_reply(reply)
            messages.success(request, "Reply sent (also e-mailed).")
            return redirect("hr:daily_detail", pk=report.pk)
    names = lambda ids: list(User.objects.filter(pk__in=ids).order_by("first_name", "username"))  # noqa: E731
    return render(request, "hr/daily_detail.html", {
        "r": report, "lines": {"planned": productivity._lines(report.tasks_planned), "done": productivity._lines(report.tasks_completed),
                               "blockers": productivity._lines(report.blockers), "tomorrow": productivity._lines(report.tomorrow_plan)},
        "to": names(report.to_ids), "cc": names(report.cc_ids), "replies": report.replies.select_related("user"), "form": form, "can_reply": allowed,
        "must_reply": request.user.pk in report.to_ids and report.awaiting_reply(), "is_to": request.user.pk in report.to_ids, "is_cc": request.user.pk in report.cc_ids,
        "replied_ids": set(report.replies.values_list("user_id", flat=True))})