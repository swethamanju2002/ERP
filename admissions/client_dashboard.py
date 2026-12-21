"""IT Services dashboard (clients, instalments, client money). Entirely separate from the IT Training (admissions) dashboards."""
from datetime import timedelta
from decimal import Decimal

from accounts.models import User
from core import roles as R
from core.utils import D, add_months, inr_format, month_bounds, today

from .client_metrics import collection_entries, scope_clients
from .models import Client, ClientInstallment, ClientPayment

SERVICES_ROLES = (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)
ZERO = Decimal("0.00")


def _rs(v):
    return f"Rs. {inr_format(v)}"


def _card(label, value, icon, tone="primary", hint=""):
    return {"label": label, "value": value, "icon": icon, "tone": tone, "hint": hint}


def services_context(request):
    from targets import services as ts
    from targets.models import Target

    user = request.user
    t = today()
    s, e = month_bounds(t)
    mine = scope_clients(user, Client.objects.select_related("created_by"))
    approved = mine.filter(status=Client.APPROVED).prefetch_related("installments")
    approver = user.role in (R.FOUNDER, R.MANAGER)
    if user.role == R.FOUNDER:
        waiting = mine.filter(status=Client.PENDING)
    elif user.role == R.MANAGER:
        waiting = mine.filter(status=Client.PENDING, approver_role=R.MANAGER).exclude(created_by=user)
    else:
        waiting = mine.filter(status=Client.PENDING, created_by=user)
    entries = collection_entries(clients=mine)
    received_month = sum((r[3] for r in entries if s <= r[0] <= e), ZERO)
    value = sum((D(c.project_value) for c in approved), ZERO)
    outstanding = sum((c.outstanding() for c in approved), ZERO)
    insts = ClientInstallment.objects.filter(client__in=approved, paid_on__isnull=True).select_related("client", "client__created_by")
    overdue = insts.filter(due_date__lt=t).order_by("due_date")
    upcoming = insts.filter(due_date__gte=t, due_date__lte=t + timedelta(days=14)).order_by("due_date")
    can_verify = user.role in (R.FOUNDER, R.FINANCE)
    to_verify = list(ClientPayment.objects.filter(client__in=approved, status=ClientPayment.REPORTED).select_related("client", "installment").order_by("reported_at"))
    cards = [
        _card("Active clients", approved.count(), "briefcase", "primary", "Approved IT-services clients"),
        _card("New clients this month", approved.filter(approved_at__date__gte=s, approved_at__date__lte=e).count(), "building-add", "success"),
        _card("Waiting for my approval" if approver else "My clients awaiting approval", waiting.count(), "hourglass-split", "warning"),
        _card("Project value (approved)", _rs(value), "currency-rupee", "primary"),
        _card("Verified received this month", _rs(received_month), "cash-coin", "success", "Advances and instalments confirmed"),
        _card("Outstanding (verified)", _rs(outstanding), "journal-text", "warning", "Project value minus verified money"),
        _card("Overdue instalments", _rs(sum((i.outstanding for i in overdue), ZERO)), "exclamation-triangle", "danger", f"{overdue.count()} instalment(s)"),
        _card("Payments to verify", len(to_verify), "shield-check", "warning", _rs(sum((D(p.amount) for p in to_verify), ZERO)) + " reported") if can_verify else
        _card("Due in next 14 days", upcoming.count(), "calendar-event", "info"),
    ]
    if user.role in (R.FOUNDER, R.MANAGER, R.FINANCE):  # expenses booked to IT Services reduce the services money
        from finance.metrics import services_expenses

        spent = services_expenses(s, e)
        cards += [_card("Paid expenses (IT Services)", _rs(spent), "receipt", "danger", "Expenses booked to IT Services, paid this month"),
                  _card("Net cash movement (IT Services)", _rs(received_month - spent), "arrow-left-right", "primary", "Verified received - paid expenses. Not profit")]
    months = [add_months(t.replace(day=1), -i) for i in range(11, -1, -1)]
    series = []
    for m in months:
        ms, me = month_bounds(m)
        series.append(float(sum((r[3] for r in entries if ms <= r[0] <= me), ZERO)))
    targets = [ts.progress(x) for x in ts.visible_targets(user).filter(metric=Target.CLIENT_REVENUE, period_start__lte=t, period_end__gte=t)]
    rows = []
    if user.role in (R.FOUNDER, R.MANAGER, R.BDE_HEAD):
        creators = User.objects.filter(pk__in=mine.values("created_by"))
        for u in creators:
            cs = [c for c in approved if c.created_by_id == u.pk]
            rows.append({"user": u, "clients": len(cs), "value": sum((D(c.project_value) for c in cs), ZERO), "received": sum((c.verified_received() for c in cs), ZERO),
                         "outstanding": sum((c.outstanding() for c in cs), ZERO)})
    return {"template": "core/dashboard_services.html", "cards": cards, "waiting": waiting.order_by("submitted_at")[:10], "approver": approver, "overdue": overdue[:10],
            "upcoming": upcoming[:10], "to_verify": to_verify[:10] if can_verify else [], "recent": mine.exclude(status=Client.CANCELLED).order_by("-created_at")[:10],
            "targets": targets, "creator_rows": rows, "charts": {"months": [m.strftime("%b %Y") for m in months], "received": series}}