"""Role dashboards. Every figure is computed from verified/ledger data with per-table aggregation (no join inflation)."""
from decimal import Decimal

from django import forms
from django.conf import settings
from django.db.models import Count, Q, Sum

from accounts.models import User
from admissions.models import Admission, Course
from core import roles as R
from core.forms import BootstrapFormMixin
from core.models import ApprovalRecord, AuditLog, EmailLog
from core.permissions import scope_admissions
from core.utils import D, add_months, fy_bounds, inr_format, month_bounds, pct, today
from emi.models import EMIInstallment
from finance import metrics
from finance.models import Expense, Payment, Refund
from invoices.models import Invoice
from targets import services as target_services
from targets.models import Target

ZERO = Decimal("0.00")


def rs(v):
    return f"Rs. {inr_format(v)}"


def f(v):
    return float(D(v))


class DashFilterForm(BootstrapFormMixin, forms.Form):
    start = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    end = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    course = forms.ModelChoiceField(Course.objects.all(), required=False, empty_label="All courses")
    bde = forms.ModelChoiceField(User.objects.filter(role__in=[R.BDE, R.BDE_HEAD]), required=False, empty_label="All BDEs")


def _card(label, value, icon, tone="primary", hint=""):
    return {"label": label, "value": value, "icon": icon, "tone": tone, "hint": hint}


def founder_context(request):
    form = DashFilterForm(request.GET or None)
    t = today()
    s, e = month_bounds(t)
    course = bde = None
    if form.is_valid():
        s, e = form.cleaned_data["start"] or s, form.cleaned_data["end"] or e
        course, bde = form.cleaned_data["course"], form.cleaned_data["bde"]
    ps, pe = month_bounds(add_months(s, -1))
    fs, fe = fy_bounds(t)
    income = metrics.collections(s, e, course=course, bde=bde)
    exp = metrics.paid_expenses(s, e)
    prev_income = metrics.collections(ps, pe, course=course, bde=bde)
    emi = metrics.collections(s, e, course=course, bde=bde, emi_only=True)
    adm_scope = Admission.objects.filter(status=Admission.APPROVED)
    new_adm = adm_scope.filter(approved_at__date__gte=s, approved_at__date__lte=e)
    active = adm_scope.values("student").distinct().count()
    if course:
        new_adm = new_adm.filter(course=course)
    if bde:
        new_adm = new_adm.filter(bde=bde)
    org_target = Target.objects.filter(scope=Target.ORG, metric=Target.REVENUE, period_type=Target.MONTH, period_start=e.replace(day=1), course__isnull=True).first()
    tprog = target_services.progress(org_target) if org_target else None
    delta = (income - prev_income)
    cards = [
        _card("Verified income", rs(income), "cash-coin", "success", f"Net of reversals/refunds. Prev. month: {rs(prev_income)} ({'+' if delta >= 0 else '-'}{rs(abs(delta))})"),
        _card("Paid expenses", rs(exp), "receipt", "danger", "Only expenses actually paid"),
        _card("Net cash movement", rs(metrics.net_cash_movement(s, e)), "arrow-left-right", "primary", "Inflow - outflow. Not accounting profit"),
        _card("Outstanding receivables", rs(metrics.outstanding_receivables()), "hourglass-split", "warning", "Approved fees not yet verified as received"),
        _card("EMI collections", rs(emi), "calendar2-check", "success", "Verified EMI payments"),
        _card("Overdue EMI amount", rs(metrics.overdue_emi_amount()), "exclamation-triangle", "danger", "Past due, balance remaining"),
        _card("Active students", active, "people", "primary", "Distinct students with approved admissions"),
        _card("New admissions", new_adm.count(), "mortarboard", "primary", "Founder-approved in period"),
        _card("Pending manager approvals", Admission.objects.filter(status=Admission.MANAGER_REVIEW).count(), "inbox", "warning", ""),
        _card("Pending founder approvals", Admission.objects.filter(status=Admission.FOUNDER_PENDING).count(), "patch-check", "warning", "Open the Approval Center"),
        _card("Monthly revenue target", rs(org_target.target_value) if org_target else "Not set", "bullseye", "primary", "Organisation revenue target for the period's month"),
        _card("Target achievement", f"{tprog['pct']}%" if tprog else "-", "graph-up-arrow", "success" if tprog and tprog["pct"] >= 100 else "primary",
              f"Actual {rs(tprog['actual'])}; {tprog['days_left']} day(s) left" if tprog else "Set a target to track achievement"),
    ]
    series = metrics.monthly_series(12)
    by_course = metrics.collections_by("admission__course__name", s, e, course=course, bde=bde)
    bdes = User.objects.filter(role__in=[R.BDE, R.BDE_HEAD], is_active=True)
    bde_labels, bde_adm, bde_coll = [], [], []
    for u in bdes:
        bde_labels.append(str(u))
        bde_adm.append(new_adm.filter(bde=u).count() if not bde else (new_adm.count() if u == bde else 0))
        bde_coll.append(f(metrics.collections(s, e, bde=u, course=course)))
    cat = {}
    for row in Expense.objects.filter(payment_status="PAID", business=Expense.TRAINING, paid_on__gte=s, paid_on__lte=e).values("category__name").annotate(t=Sum("amount")):
        cat[row["category__name"]] = f(row["t"])
    paid_emi, out_emi = metrics.emi_paid_vs_outstanding()
    targets_now = Target.objects.filter(metric=Target.REVENUE, scope=Target.ORG, period_start__lte=t, period_end__gte=t)
    t_labels, t_target, t_actual = [], [], []
    for tg in targets_now:
        p = target_services.progress(tg)
        t_labels.append(f"{tg.get_period_type_display()} {tg.period_start:%b %Y}")
        t_target.append(f(tg.target_value))
        t_actual.append(f(p["actual"]))
    charts = {
        "months": [r["label"] for r in series], "income": [f(r["income"]) for r in series], "expenses": [f(r["expenses"]) for r in series],
        "net": [f(r["net"]) for r in series], "emi": [f(r["emi"]) for r in series],
        "course_labels": list(by_course.keys()), "course_values": [f(v) for v in by_course.values()],
        "bde_labels": bde_labels, "bde_adm": bde_adm, "bde_coll": bde_coll,
        "cat_labels": list(cat.keys()), "cat_values": list(cat.values()), "emi_split": [f(paid_emi), f(out_emi)],
        "t_labels": t_labels, "t_target": t_target, "t_actual": t_actual,
    }
    fy = {"income": metrics.net_collections(fs, fe), "expenses": metrics.paid_expenses(fs, fe), "net": metrics.net_cash_movement(fs, fe), "label": f"{fs:%b %Y} - {fe:%b %Y}"}
    return {"template": "core/dashboard_founder.html", "cards": cards, "charts": charts, "filter_form": form, "fy": fy, "period": (s, e),
            "pending_extra": {"payments": Payment.objects.filter(status=Payment.REPORTED).count(),
                              "expenses": Expense.objects.filter(status=Expense.MANAGER_APPROVED).count(),
                              "refunds": Refund.objects.filter(status=Refund.REQUESTED).count(),
                              "corrections": Invoice.objects.filter(correction_requested=True, status=Invoice.ISSUED).count()}}


def _bde_table(users, s, e):
    rows = []
    for u in users:
        adm = Admission.objects.filter(bde=u)
        rows.append({"user": u, "submitted": adm.exclude(status__in=[Admission.DRAFT, Admission.CORRECTION]).count(),
                     "pending_mgr": adm.filter(status=Admission.MANAGER_REVIEW).count(), "pending_founder": adm.filter(status=Admission.FOUNDER_PENDING).count(),
                     "approved": adm.filter(status=Admission.APPROVED).count(), "rejected": adm.filter(status=Admission.REJECTED).count(),
                     "claimed": adm.exclude(status__in=[Admission.REJECTED, Admission.CANCELLED, Admission.DRAFT]).aggregate(t=Sum("initial_amount"))["t"] or ZERO,
                     "collected": metrics.collections(s, e, bde=u)})
    return rows


def manager_context(request):
    s, e = month_bounds(today())
    pending = Admission.objects.filter(status=Admission.MANAGER_REVIEW).select_related("student", "bde").order_by("submitted_at")
    income = metrics.collections(s, e)
    cards = [
        _card("Verified income", rs(income), "cash-coin", "success", "Net of reversals/refunds, this month"),
        _card("Paid expenses", rs(metrics.paid_expenses(s, e)), "receipt", "danger", "IT Training expenses actually paid"),
        _card("Net cash movement", rs(metrics.net_cash_movement(s, e)), "arrow-left-right", "primary", "Inflow - outflow. Not accounting profit"),
        _card("Outstanding receivables", rs(metrics.outstanding_receivables()), "hourglass-split", "warning", "Approved fees not yet verified as received"),
        _card("Pending my review", pending.count(), "inbox", "warning"),
        _card("Awaiting Founder", Admission.objects.filter(status=Admission.FOUNDER_PENDING).count(), "patch-check", "info"),
        _card("Approved this month", Admission.objects.filter(status=Admission.APPROVED, approved_at__date__gte=s, approved_at__date__lte=e).count(), "check-circle", "success"),
        _card("Overdue EMI amount", rs(metrics.overdue_emi_amount()), "exclamation-triangle", "danger", "Monitor collection follow-ups"),
        _card("Expenses to review", Expense.objects.filter(status=Expense.SUBMITTED).count(), "receipt", "warning"),
    ]
    targets = [target_services.progress(t) for t in target_services.visible_targets(request.user).exclude(metric=Target.CLIENT_REVENUE).filter(period_start__lte=today(), period_end__gte=today())]
    return {"template": "core/dashboard_manager.html", "cards": cards, "pending": pending[:10],
            "recent": Admission.objects.exclude(status=Admission.DRAFT).select_related("student", "bde").order_by("-updated_at")[:8],
            "bde_rows": _bde_table(User.objects.filter(role__in=[R.BDE, R.BDE_HEAD], is_active=True), s, e), "targets": targets}


class HeadFilterForm(BootstrapFormMixin, forms.Form):
    bde = forms.ModelChoiceField(User.objects.none(), required=False, empty_label="All BDEs")
    start = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    end = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    course = forms.ModelChoiceField(Course.objects.all(), required=False, empty_label="All courses")
    status = forms.ChoiceField(choices=[("", "All statuses")] + Admission.STATUSES, required=False)


def head_context(request):
    user = request.user
    team_users = User.objects.filter(Q(team__head=user) | Q(pk=user.pk), is_active=True).distinct()
    form = HeadFilterForm(request.GET or None)
    form.fields["bde"].queryset = team_users
    s, e = month_bounds(today())
    qs = scope_admissions(user, Admission.objects.all())
    if form.is_valid():
        cd = form.cleaned_data
        qs = qs.filter(bde=cd["bde"]) if cd["bde"] else qs
        qs = qs.filter(admission_date__gte=cd["start"]) if cd["start"] else qs
        qs = qs.filter(admission_date__lte=cd["end"]) if cd["end"] else qs
        qs = qs.filter(course=cd["course"]) if cd["course"] else qs
        qs = qs.filter(status=cd["status"]) if cd["status"] else qs
    cnt = {r["status"]: r["n"] for r in qs.values("status").annotate(n=Count("id"))}
    claimed = qs.exclude(status__in=[Admission.REJECTED, Admission.CANCELLED, Admission.DRAFT]).aggregate(t=Sum("initial_amount"))["t"] or ZERO
    verified = Payment.objects.filter(admission__in=qs, status=Payment.VERIFIED).aggregate(t=Sum("amount"))["t"] or ZERO
    targets = [target_services.progress(t) for t in target_services.visible_targets(user).exclude(metric=Target.CLIENT_REVENUE).filter(period_start__lte=today(), period_end__gte=today())]
    cards = [
        _card("Team admissions", qs.count(), "mortarboard", "primary"),
        _card("Pending manager review", cnt.get(Admission.MANAGER_REVIEW, 0), "inbox", "warning"),
        _card("Founder approval pending", cnt.get(Admission.FOUNDER_PENDING, 0), "patch-check", "warning"),
        _card("Approved", cnt.get(Admission.APPROVED, 0), "check-circle", "success"),
        _card("Rejected", cnt.get(Admission.REJECTED, 0), "x-circle", "danger"),
        _card("Submitted (claimed) collections", rs(claimed), "cash", "info", "Reported by BDEs - NOT yet income"),
        _card("Verified collections", rs(verified), "cash-coin", "success", "Confirmed by Founder/Finance"),
    ]
    follow = EMIInstallment.objects.filter(plan__admission__in=scope_admissions(user, Admission.objects.all()), plan__status="ACTIVE").exclude(status="PAID") \
        .filter(due_date__lte=today() + __import__("datetime").timedelta(days=14)).select_related("plan__admission__student", "plan__admission__bde").order_by("due_date")[:15]
    return {"template": "core/dashboard_head.html", "cards": cards, "filter_form": form, "bde_rows": _bde_table(team_users, s, e), "targets": targets,
            "admissions": qs.select_related("student", "bde").order_by("-created_at")[:15], "follow": follow}


def bde_context(request):
    user = request.user
    qs = Admission.objects.filter(bde=user)
    s, e = month_bounds(today())
    cards = [
        _card("My admissions", qs.count(), "mortarboard", "primary"),
        _card("My submitted amounts", rs(qs.exclude(status__in=[Admission.REJECTED, Admission.CANCELLED, Admission.DRAFT]).aggregate(t=Sum("initial_amount"))["t"] or ZERO), "cash", "info",
              "Claimed - becomes income only after verification"),
        _card("Pending manager review", qs.filter(status=Admission.MANAGER_REVIEW).count(), "inbox", "warning"),
        _card("Pending founder approval", qs.filter(status=Admission.FOUNDER_PENDING).count(), "patch-check", "warning"),
        _card("Approved", qs.filter(status=Admission.APPROVED).count(), "check-circle", "success"),
        _card("Rejected / correction", qs.filter(status__in=[Admission.REJECTED, Admission.CORRECTION]).count(), "x-circle", "danger"),
    ]
    targets = [target_services.progress(t) for t in target_services.visible_targets(user).exclude(metric=Target.CLIENT_REVENUE).filter(period_start__lte=today(), period_end__gte=today())]
    attention = []
    for a in qs.filter(status__in=[Admission.CORRECTION, Admission.REJECTED]).select_related("student")[:10]:
        last = ApprovalRecord.objects.filter(object_type="admission", object_id=a.pk).exclude(action="SUBMIT").order_by("-created_at").first()
        attention.append({"adm": a, "comment": last.comment if last else "", "by": last.actor_label if last else ""})
    follow = EMIInstallment.objects.filter(plan__admission__bde=user, plan__status="ACTIVE").exclude(status="PAID").select_related("plan__admission__student").order_by("due_date")[:15]
    return {"template": "core/dashboard_bde.html", "cards": cards, "targets": targets, "attention": attention, "follow": follow,
            "recent": qs.select_related("student").order_by("-created_at")[:10]}


def finance_context(request):
    s, e = month_bounds(today())
    cards = [
        _card("Payments to verify", Payment.objects.filter(status=Payment.REPORTED).count(), "shield-check", "warning"),
        _card("Income this month", rs(metrics.collections(s, e)), "cash-coin", "success", "Verified, net"),
        _card("Paid expenses this month", rs(metrics.paid_expenses(s, e)), "receipt", "danger"),
        _card("Approved, unpaid expenses", rs(metrics.approved_unpaid_expenses()), "hourglass-split", "warning", "Not cash outflow until paid"),
        _card("Overdue EMI", rs(metrics.overdue_emi_amount()), "exclamation-triangle", "danger"),
        _card("Receivables", rs(metrics.outstanding_receivables()), "journal-text", "primary"),
    ]
    return {"template": "core/dashboard_finance.html", "cards": cards,
            "to_verify": Payment.objects.filter(status=Payment.REPORTED).select_related("admission__student", "reported_by")[:10],
            "to_pay": Expense.objects.filter(status=Expense.APPROVED, payment_status=Expense.UNPAID).select_related("category")[:10],
            "overdue": EMIInstallment.objects.filter(plan__status="ACTIVE", due_date__lt=today()).exclude(status="PAID").select_related("plan__admission__student").order_by("due_date")[:10]}


def tech_context(request):
    cards = [
        _card("Failed emails", EmailLog.objects.filter(status=EmailLog.FAILED).count(), "envelope-x", "danger", "See Email Logs; retried automatically"),
        _card("Queued emails", EmailLog.objects.filter(status=EmailLog.QUEUED).count(), "envelope", "warning"),
        _card("Audit entries (24h)", AuditLog.objects.filter(timestamp__gte=__import__("django").utils.timezone.now() - __import__("datetime").timedelta(hours=24)).count(), "clipboard-data", "primary"),
        _card("Debug mode", "ON" if settings.DEBUG else "off", "bug", "danger" if settings.DEBUG else "success", "Must be off in production"),
        _card("Celery mode", "eager (no Redis)" if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False) else "worker", "cpu", "info"),
        _card("Email backend", settings.EMAIL_BACKEND.rsplit(".", 2)[-2], "envelope-at", "info"),
    ]
    return {"template": "core/dashboard_tech.html", "cards": cards, "recent_failures": EmailLog.objects.filter(status=EmailLog.FAILED)[:10],
            "note": "Technical administrators manage configuration and logs. They have no financial approval powers."}


from hr.dashboards import employee_context, hr_context  # noqa: E402
from learning.dashboards import student_context, trainer_context  # noqa: E402

DISPATCH = {R.FOUNDER: founder_context, R.MANAGER: manager_context, R.BDE_HEAD: head_context, R.BDE: bde_context, R.FINANCE: finance_context, R.TECH_ADMIN: tech_context,
            R.HR: hr_context, R.STUDENT: student_context,
            **{role: employee_context for role in (R.TECH_LEAD, R.TECH_TEAM_LEAD, R.TEAM_LEAD, R.DEVELOPER, R.INTERN, R.TECH_INTERN, R.EMPLOYEE, R.TEST_LEAD, R.TESTER, R.OFFICE_ADMIN, R.MARKETING_LEAD, R.DME, R.MKT_INTERN)},
            R.TRAINER: trainer_context, R.TRAINER_LEAD: trainer_context}