from datetime import date

from django import forms
from django.http import Http404, HttpResponse
from django.shortcuts import render

from admissions.models import Course
from core import roles as R
from core.audit import log_audit
from core.forms import BootstrapFormMixin
from core.permissions import role_required
from core.utils import fy_bounds, fy_label, month_bounds, today

from . import archive, builders, exports

ROLES = (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD)
FIN = (R.FOUNDER, R.FINANCE)
DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731


class ReportFilterForm(BootstrapFormMixin, forms.Form):
    start = forms.DateField(required=False, widget=DATE())
    end = forms.DateField(required=False, widget=DATE())
    course = forms.ModelChoiceField(Course.objects.all(), required=False, empty_label="All courses")
    status = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *a, statuses=(), **kw):
        super().__init__(*a, **kw)
        if statuses:
            self.fields["status"] = forms.ChoiceField(required=False, choices=[("", "Any status")] + [(s, s.replace("_", " ").title()) for s in statuses])
            self.fields["status"].widget.attrs["class"] = "form-select"


@role_required(*ROLES)
def index(request):
    groups = {}
    for r in builders.allowed_reports(request.user):
        name = "IT Services" if r.slug.startswith("client_") else ("Finance & cash" if set(r.roles) == set(builders.FIN) else "IT Training")
        groups.setdefault(name, []).append(r)
    from core import business as B

    show = ("IT Services", "Finance & cash") if B.current(request) == B.SERVICES else ("IT Training", "Finance & cash")
    groups = {k: groups[k] for k in show if k in groups}
    return render(request, "reports/index.html", {"title": "Reports & Download Center", "groups": groups,
                                                  "can_monthly": request.user.role in FIN, "month_default": today().strftime("%Y-%m")})


@role_required(*ROLES)
def report_view(request, slug):
    rep = builders.REPORTS.get(slug)
    if rep is None or request.user.role not in rep.roles:
        if rep is None:
            raise Http404
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied
    data = request.GET if request.GET else None
    form = ReportFilterForm(data, statuses=rep.statuses)
    ds, de = builders.default_dates(rep.default_range)
    start, end, course, status = ds, de, None, ""
    if data and form.is_valid():
        cd = form.cleaned_data
        start, end = cd["start"], cd["end"]
        if "start" not in request.GET and "end" not in request.GET:
            start, end = ds, de
        course, status = cd["course"], cd.get("status", "")
    if not data:
        form = ReportFilterForm(initial={"start": ds, "end": de}, statuses=rep.statuses)
    result = builders.run_report(slug, request.user, start, end, course, status)
    fmt = request.GET.get("format")
    if fmt in ("csv", "xlsx", "pdf"):
        log_audit("REPORT_EXPORT", request=request, object_type="Report", object_id=slug, comment=f"{fmt} {start}..{end} rows={len(result.rows)}")
        body = {"csv": exports.to_csv, "xlsx": exports.to_xlsx, "pdf": exports.to_pdf}[fmt](result)
        ctype = {"csv": "text/csv; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "pdf": "application/pdf"}[fmt]
        resp = HttpResponse(body, content_type=ctype)
        resp["Content-Disposition"] = f'attachment; filename="{slug}_{today():%Y%m%d}.{fmt}"'
        return resp
    q = request.GET.copy()
    q.pop("format", None)
    return render(request, "reports/report.html", {"title": result.title, "rep": rep, "result": result, "form": form, "qs": q.urlencode(),
                                                   "truncated": len(result.rows) > 500, "rows": result.rows[:500], "money": result.money_cols})


@role_required(*FIN)
def monthly_financial(request):
    raw = request.GET.get("month") or today().strftime("%Y-%m")
    try:
        y, m = [int(x) for x in raw.split("-")]
        s, e = month_bounds(date(y, m, 1))
    except Exception:
        y, m = today().year, today().month
        s, e = month_bounds(today())
    summary = archive.summary_rows(s, e)
    income = builders.run_report("monthly_income", request.user, s, e)
    expense = builders.run_report("monthly_expense", request.user, s, e)
    from .models import MonthlyArchive

    return render(request, "reports/monthly.html", {"title": f"Monthly Financial Report - {s:%B %Y}", "summary": summary, "income": income, "expense": expense,
                                                    "month": f"{y}-{m:02d}", "start": s, "end": e, "archives": MonthlyArchive.objects.filter(year=y, month=m),
                                                    "can_generate": request.user.role == R.FOUNDER})


@role_required(*FIN)
def yearly_financial(request):
    try:
        yr = int(request.GET.get("fy") or fy_bounds(today())[0].year)
        s, e = fy_bounds(date(yr, 6, 1))
    except Exception:
        s, e = fy_bounds(today())
    result = builders.run_report("annual_summary", request.user, s, e)
    years = [fy_bounds(date(today().year - i, 6, 1))[0].year for i in range(0, 6)]
    chart = {"labels": [r[0] for r in result.rows], "income": [float(r[1]) for r in result.rows], "expenses": [float(r[4]) for r in result.rows], "net": [float(r[5]) for r in result.rows]}
    return render(request, "reports/yearly.html", {"title": f"Yearly Financial Report - FY {fy_label(s)}", "result": result, "years": years, "fy": s.year, "chart": chart, "money": result.money_cols})