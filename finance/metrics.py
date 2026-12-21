"""Financial metric definitions. Each function documents exactly what it counts.

All figures come from the immutable LedgerEntry table (verified money only) or are explicitly derived from it,
so pending submissions can never inflate income. Aggregates are done per-table (no cross joins), avoiding
double counting.
"""
from decimal import Decimal

from django.db.models import Q, Sum

from admissions.models import Admission
from core.utils import D, today

from .models import Expense, LedgerEntry, Payment

ZERO = Decimal("0.00")


def _sum(qs):
    return qs.aggregate(t=Sum("amount"))["t"] or ZERO


def entries(start=None, end=None):
    """Ledger rows of the IT Training business. Expenses booked to IT Services are kept out (they reduce the services figures instead)."""
    qs = LedgerEntry.objects.exclude(expense__business=Expense.SERVICES)
    if start:
        qs = qs.filter(txn_date__gte=start)
    if end:
        qs = qs.filter(txn_date__lte=end)
    return qs


def verified_income(start=None, end=None):
    """Verified cash received: course fees + EMI + other income (gross, before refunds/reversals)."""
    return _sum(entries(start, end).filter(direction="IN", entry_type__in=LedgerEntry.INCOME_TYPES))


def emi_collections(start=None, end=None):
    return _sum(entries(start, end).filter(direction="IN", entry_type="EMI"))


def paid_expenses(start=None, end=None):
    """Expenses actually paid (approved-but-unpaid expenses are NOT cash outflow)."""
    return _sum(entries(start, end).filter(direction="OUT", entry_type="EXPENSE"))


def services_expenses(start=None, end=None):
    """Paid expenses booked to the IT Services business."""
    qs = LedgerEntry.objects.filter(direction="OUT", entry_type="EXPENSE", expense__business=Expense.SERVICES)
    if start:
        qs = qs.filter(txn_date__gte=start)
    if end:
        qs = qs.filter(txn_date__lte=end)
    return _sum(qs)


def refunds_paid(start=None, end=None):
    return _sum(entries(start, end).filter(direction="OUT", entry_type="REFUND"))


def reversals(start=None, end=None):
    return _sum(entries(start, end).filter(direction="OUT", entry_type="REVERSAL"))


def inflow(start=None, end=None):
    return _sum(entries(start, end).filter(direction="IN"))


def outflow(start=None, end=None):
    return _sum(entries(start, end).filter(direction="OUT"))


def net_cash_movement(start=None, end=None):
    """Net Cash Movement = verified cash inflows - actual cash outflows. NOT accounting profit."""
    return inflow(start, end) - outflow(start, end)


def net_collections(start=None, end=None):
    """Verified income net of payment reversals and refunds (used for revenue-target achievement)."""
    return verified_income(start, end) - refunds_paid(start, end) - reversals(start, end)


def outstanding_receivables():
    """Sum over approved (non-refunded) admissions of: final fee - verified payments received."""
    adm = Admission.objects.filter(status=Admission.APPROVED).exclude(payment_status=Admission.REFUNDED)
    billed = adm.aggregate(t=Sum("final_fee"))["t"] or ZERO
    received = _sum(Payment.objects.filter(status=Payment.VERIFIED, admission__in=adm))
    return max(billed - received, ZERO)


def approved_unpaid_expenses():
    return _sum(Expense.objects.filter(status=Expense.APPROVED, payment_status=Expense.UNPAID))


def overdue_emi_amount(on=None):
    from emi.models import EMIInstallment

    on = on or today()
    qs = EMIInstallment.objects.filter(plan__status="ACTIVE", due_date__lt=on).exclude(status="PAID")
    due = qs.aggregate(t=Sum("amount_due"))["t"] or ZERO
    paid = qs.aggregate(t=Sum("amount_paid"))["t"] or ZERO
    return due - paid


def money(value):
    return D(value)


# ------------------------------------------------------------ filtered helpers
def _adm_filter(qs, course=None, bde=None, team=None, prefix="admission__"):
    if course:
        qs = qs.filter(**{f"{prefix}course": course})
    if bde:
        qs = qs.filter(**{f"{prefix}bde": bde})
    if team:
        qs = qs.filter(**{f"{prefix}bde__team": team})
    return qs


def collections(start=None, end=None, *, course=None, bde=None, team=None, emi_only=False):
    """Net verified collections = verified income - payment reversals - refunds, optionally filtered.
    Each ledger table is aggregated on its own, so nothing is counted twice."""
    base = _adm_filter(entries(start, end), course, bde, team)
    types = ["EMI"] if emi_only else list(LedgerEntry.INCOME_TYPES)
    gained = _sum(base.filter(direction="IN", entry_type__in=types))
    if emi_only:
        lost = _sum(base.filter(direction="OUT", entry_type="REVERSAL", reverses__entry_type="EMI"))
        return gained - lost
    lost = _sum(base.filter(direction="OUT", entry_type__in=["REVERSAL", "REFUND"]))
    return gained - lost


def collections_by(field, start=None, end=None, *, course=None, bde=None):
    """{group value: net collections}, e.g. field='admission__course__name'."""
    base = _adm_filter(entries(start, end), course, bde).exclude(admission__isnull=True)
    out = {}
    for row in base.filter(direction="IN", entry_type__in=LedgerEntry.INCOME_TYPES).values(field).annotate(t=Sum("amount")):
        out[row[field]] = out.get(row[field], ZERO) + row["t"]
    for row in base.filter(direction="OUT", entry_type__in=["REVERSAL", "REFUND"]).values(field).annotate(t=Sum("amount")):
        out[row[field]] = out.get(row[field], ZERO) - row["t"]
    return out


def month_start_list(n, end=None):
    from core.utils import add_months

    end = (end or today()).replace(day=1)
    return [add_months(end, -i) for i in range(n - 1, -1, -1)]


def monthly_series(n=12, end=None):
    from core.utils import month_bounds

    rows = []
    for m in month_start_list(n, end):
        s, e = month_bounds(m)
        inc, exp = net_collections(s, e), paid_expenses(s, e)
        rows.append({"label": m.strftime("%b %Y"), "income": inc, "expenses": exp, "net": net_cash_movement(s, e), "emi": emi_collections(s, e)})
    return rows


def emi_paid_vs_outstanding(on=None):
    from emi.models import EMIInstallment

    qs = EMIInstallment.objects.filter(plan__status="ACTIVE")
    due = qs.aggregate(t=Sum("amount_due"))["t"] or ZERO
    paid = qs.aggregate(t=Sum("amount_paid"))["t"] or ZERO
    return paid, due - paid