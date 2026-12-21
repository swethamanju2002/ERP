"""Shared bits of the Marketing and Sales daily-report pages: the filter bar (dates + person) and the Excel / CSV download."""
import csv

from django import forms
from django.http import HttpResponse

from core.audit import log_audit
from core.viewkit import FilterForm, action

DATE_INPUT = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731


def filter_form(request, people):
    return FilterForm.build(request.GET, {
        "date_from": forms.DateField(required=False, label="From", widget=DATE_INPUT()),
        "date_to": forms.DateField(required=False, label="To", widget=DATE_INPUT()),
        "person": forms.ModelChoiceField(queryset=people, required=False, label="Person", empty_label="Everyone"),
    })


def apply_filters(qs, form):
    if form.is_valid():
        d = form.cleaned_data
        if d.get("date_from"):
            qs = qs.filter(date__gte=d["date_from"])
        if d.get("date_to"):
            qs = qs.filter(date__lte=d["date_to"])
        if d.get("person"):
            qs = qs.filter(user=d["person"])
    return qs


def download_actions(request):
    q = request.GET.copy()
    q.pop("export", None)
    q.pop("page", None)
    base = (q.urlencode() + "&") if q else ""
    return [action("Excel", f"?{base}export=xlsx", "btn-outline-success", "file-earmark-excel"), action("CSV", f"?{base}export=csv", "btn-outline-secondary", "filetype-csv")]


def export(request, fmt, *, title, headers, rows, filename):
    log_audit("DAILY_REPORT_EXPORTED", request=request, comment=f"{title} ({fmt}, {len(rows)} rows)")
    if fmt == "xlsx":
        from marketing.exports import to_xlsx

        return to_xlsx(title, [{"title": title, "headers": headers, "rows": rows}], filename)
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
    w = csv.writer(resp)
    w.writerow(headers)
    w.writerows(rows)
    return resp


def notify_submission(reporter, report, *, url, kind, rows):
    """Tell the reporting person (or, when there is none, the Founder and Manager) by in-app notification, push and e-mail."""
    from accounts.models import User
    from core import roles as R
    from core.notifications import notify

    to = [reporter.reports_to] if reporter.reports_to_id else list(User.objects.filter(is_active=True, role__in=(R.FOUNDER, R.MANAGER)).exclude(pk=reporter.pk))
    notify(to, f"Daily report from {reporter} - {report.date:%d %b}", report.summary[:200], url=url, kind=kind, email=True, email_type="DAILY_REPORT", rows=rows)