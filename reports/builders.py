"""Report definitions. Every report is a function returning a ReportResult built from verified data only.

Money columns hold Decimal values (never floats); totals are computed with Decimal arithmetic.
"""
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce

from admissions.models import Admission
from core import roles as R
from core.models import ApprovalRecord
from core.permissions import scope_admissions
from core.utils import D, add_months, fy_bounds, month_bounds, today
from emi.models import EMIInstallment
from finance import metrics
from finance.models import Expense, ExpenseCategory, LedgerEntry, Refund
from invoices.models import Invoice

ZERO = Decimal("0.00")
FIN = (R.FOUNDER, R.FINANCE)
MGR = (R.FOUNDER, R.FINANCE, R.MANAGER)
ALL_SALES = (R.FOUNDER, R.FINANCE, R.MANAGER, R.BDE_HEAD)


@dataclass
class Ctx:
    user: object
    start: object = None
    end: object = None
    course: object = None
    status: str = ""


@dataclass
class ReportResult:
    title: str
    headers: list
    rows: list
    totals: list = None  # same width as headers; None for no totals row
    money_cols: set = field(default_factory=set)
    notes: list = field(default_factory=list)
    subtitle: str = ""


@dataclass
class Report:
    slug: str
    title: str
    description: str
    roles: tuple
    default_range: str  # day | month | year | none
    func: object
    statuses: tuple = ()  # allowed values for the Status filter


REPORTS = {}


def register(slug, title, description, roles, default_range="month", statuses=()):
    def deco(fn):
        REPORTS[slug] = Report(slug, title, description, roles, default_range, fn, tuple(statuses))
        return fn
    return deco


def allowed_reports(user):
    return [r for r in REPORTS.values() if user.role in r.roles]


def default_dates(kind, on=None):
    on = on or today()
    if kind == "day":
        return on, on
    if kind == "year":
        return fy_bounds(on)
    if kind == "month":
        return month_bounds(on)
    return None, None


def _rng(qs, field_name, ctx):
    if ctx.start:
        qs = qs.filter(**{f"{field_name}__gte": ctx.start})
    if ctx.end:
        qs = qs.filter(**{f"{field_name}__lte": ctx.end})
    return qs


def _sumcol(rows, idx):
    return sum((D(r[idx]) for r in rows), ZERO)


def _label(ctx):
    a = f"{ctx.start:%d %b %Y}" if ctx.start else "start"
    b = f"{ctx.end:%d %b %Y}" if ctx.end else "today"
    return f"Period: {a} to {b}" + (f" | Course: {ctx.course}" if ctx.course else "")


def _scoped_adm(ctx):
    return scope_admissions(ctx.user, Admission.objects.select_related("student", "course", "bde", "bde__team"))


# ------------------------------------------------------------------ income
def _income(ctx):
    qs = _rng(LedgerEntry.objects.filter(direction="IN", entry_type__in=LedgerEntry.INCOME_TYPES).select_related("admission__student", "admission__course"),
              "txn_date", ctx)
    if ctx.course:
        qs = qs.filter(admission__course=ctx.course)
    rows = [[e.txn_id, e.txn_date, e.get_entry_type_display(), e.admission.student.student_id if e.admission else "",
             e.admission.student.full_name if e.admission else "", e.admission.course_name if e.admission else "",
             e.method, e.reference, e.amount] for e in qs.order_by("txn_date", "id")]
    deductions = metrics.collections(ctx.start, ctx.end, course=ctx.course)
    gross = _sumcol(rows, 8)
    return ReportResult(
        "Income Report", ["Txn ID", "Date", "Type", "Student ID", "Student", "Course", "Method", "Reference", "Amount (Rs.)"], rows,
        ["", "", "", "", "", "", "", "Verified income", gross], {8},
        [f"Income counts only payments verified by authorised staff (ledger date = verification date).",
         f"Net collections after reversals and refunds in this period: Rs. {deductions}"], _label(ctx))


for _slug, _title, _rng_kind in (("daily_income", "Daily Income Report", "day"), ("monthly_income", "Monthly Income Report", "month")):
    register(_slug, _title, "Verified cash received from fees, EMI and other income.", FIN, _rng_kind)(_income)


# ---------------------------------------------------------------- expenses
def _expenses(ctx):
    qs = _rng(Expense.objects.select_related("category", "submitted_by"), "expense_date", ctx)
    if ctx.status:
        qs = qs.filter(status=ctx.status)
    rows = [[e.expense_id, e.expense_date, e.category.name, e.description, e.vendor, str(e.submitted_by), e.get_status_display(),
             e.get_payment_status_display(), e.paid_on, e.amount] for e in qs.order_by("expense_date", "id")]
    paid = sum((r[9] for r in rows if r[7] == "Paid"), ZERO)
    approved_unpaid = sum((r[9] for r in rows if r[6] == "Approved" and r[7] == "Unpaid"), ZERO)
    pending = sum((r[9] for r in rows if r[6].startswith(("Submitted", "Manager approved"))), ZERO)
    return ReportResult(
        "Expense Report", ["Expense ID", "Date", "Category", "Description", "Vendor", "Submitted by", "Approval", "Payment", "Paid on", "Amount (Rs.)"],
        rows, ["", "", "", "", "", "", "", "", "Paid total (cash outflow)", paid], {9},
        [f"Approved but unpaid (not yet cash outflow): Rs. {approved_unpaid}", f"Submitted / awaiting approval (not counted): Rs. {pending}",
         "Rejected expenses are listed for audit but never counted."], _label(ctx))


for _slug, _title, _rng_kind in (("daily_expense", "Daily Expense Report", "day"), ("monthly_expense", "Monthly Expense Report", "month")):
    register(_slug, _title, "All expenses with approval and payment status; only PAID counts as outflow.", FIN, _rng_kind,
             [s for s, _ in Expense.STATUSES])(_expenses)


@register("cash_movement", "Monthly Cash Movement Report", "Day-by-day verified inflow, actual outflow and net cash movement (not accounting profit).", FIN)
def cash_movement(ctx):
    qs = _rng(LedgerEntry.objects.all(), "txn_date", ctx)
    days = {}
    for row in qs.values("txn_date", "direction").annotate(t=Sum("amount")):
        d = days.setdefault(row["txn_date"], {"IN": ZERO, "OUT": ZERO})
        d[row["direction"]] += row["t"]
    rows = [[d, v["IN"], v["OUT"], v["IN"] - v["OUT"]] for d, v in sorted(days.items())]
    return ReportResult("Cash Movement Report", ["Date", "Inflow (Rs.)", "Outflow (Rs.)", "Net (Rs.)"], rows,
                        ["Total", _sumcol(rows, 1), _sumcol(rows, 2), _sumcol(rows, 3)], {1, 2, 3},
                        ["Net Cash Movement = verified cash inflows - actual cash outflows. It is NOT accounting profit."], _label(ctx))


@register("annual_summary", "Annual Financial Summary", "Financial-year (Apr-Mar) month-by-month summary.", FIN, "year")
def annual_summary(ctx):
    anchor = ctx.start or today()
    fy_start, _ = fy_bounds(anchor)
    rows = []
    for i in range(12):
        s = add_months(fy_start, i)
        s, e = month_bounds(s)
        inc, ref, rev, exp = metrics.verified_income(s, e), metrics.refunds_paid(s, e), metrics.reversals(s, e), metrics.paid_expenses(s, e)
        rows.append([s.strftime("%b %Y"), inc, ref, rev, exp, metrics.net_cash_movement(s, e)])
    return ReportResult("Annual Financial Summary", ["Month", "Verified income", "Refunds", "Reversals", "Paid expenses", "Net cash movement"], rows,
                        ["Total"] + [_sumcol(rows, i) for i in range(1, 6)], {1, 2, 3, 4, 5},
                        ["Cash-basis summary from the immutable ledger. Not an audited financial statement."], f"Financial year starting {fy_start:%d %b %Y}")


# --------------------------------------------------------------- admissions
@register("admissions", "Student Admission Report", "Admissions with approval and payment status.", ALL_SALES, "month",
          [s for s, _ in Admission.STATUSES])
def admissions(ctx):
    qs = _rng(_scoped_adm(ctx), "admission_date", ctx)
    if ctx.course:
        qs = qs.filter(course=ctx.course)
    if ctx.status:
        qs = qs.filter(status=ctx.status)
    qs = qs.annotate(rec=Coalesce(Sum("payments__amount", filter=Q(payments__status="VERIFIED")), ZERO))
    rows = [[a.student.student_id, a.student.full_name, a.course_name, a.batch_name, a.admission_date, str(a.bde), a.get_status_display(),
             a.get_payment_status_display(), a.original_fee, a.discount_amount, a.final_fee, a.rec, max(a.final_fee - a.rec, ZERO)]
            for a in qs.order_by("admission_date", "id")]
    return ReportResult("Student Admission Report",
                        ["Student ID", "Student", "Course", "Batch", "Admitted", "BDE", "Status", "Payment", "Fee", "Discount", "Final fee", "Received", "Balance"],
                        rows, ["", "", "", "", "", "", "", "Total", _sumcol(rows, 8), _sumcol(rows, 9), _sumcol(rows, 10), _sumcol(rows, 11), _sumcol(rows, 12)],
                        {8, 9, 10, 11, 12}, ["'Received' counts verified payments only."], _label(ctx))


@register("course_revenue", "Course Revenue Report", "Billed, collected and outstanding amounts per course.", FIN)
def course_revenue(ctx):
    coll = metrics.collections_by("admission__course__name", ctx.start, ctx.end)
    appr = Admission.objects.filter(status=Admission.APPROVED)
    appr = appr.filter(approved_at__date__gte=ctx.start) if ctx.start else appr
    appr = appr.filter(approved_at__date__lte=ctx.end) if ctx.end else appr
    billed = {r["course_name"]: (r["n"], r["b"]) for r in appr.values("course_name").annotate(n=Count("id"), b=Sum("final_fee"))}
    names = sorted(set(coll) | set(billed))
    rows = []
    for n in names:
        cnt, b = billed.get(n, (0, ZERO))
        rows.append([n, cnt, b, coll.get(n, ZERO)])
    return ReportResult("Course Revenue Report", ["Course", "Admissions approved", "Billed (Rs.)", "Collected in period (Rs.)"], rows,
                        ["Total", sum(r[1] for r in rows), _sumcol(rows, 2), _sumcol(rows, 3)], {2, 3},
                        ["Collected = verified payments net of reversals and refunds (all students, may include earlier admissions)."], _label(ctx))


@register("bde_performance", "BDE Performance Report", "Per-BDE admissions, collections and revenue-target achievement.", ALL_SALES)
def bde_performance(ctx):
    from accounts.models import User
    from core.permissions import scope_users_bde
    from targets.models import Target

    users = scope_users_bde(ctx.user, User.objects.filter(role__in=[R.BDE, R.BDE_HEAD], is_active=True)).select_related("team")
    rows = []
    for u in users:
        adm = Admission.objects.filter(bde=u)
        submitted = adm.filter(submitted_at__isnull=False, **({"submitted_at__date__gte": ctx.start} if ctx.start else {}),
                               **({"submitted_at__date__lte": ctx.end} if ctx.end else {})).count()
        approved_qs = adm.filter(status=Admission.APPROVED, **({"approved_at__date__gte": ctx.start} if ctx.start else {}),
                                 **({"approved_at__date__lte": ctx.end} if ctx.end else {}))
        approved = approved_qs.count()
        billed = approved_qs.aggregate(t=Sum("final_fee"))["t"] or ZERO
        rejected = adm.filter(status=Admission.REJECTED, **({"updated_at__date__gte": ctx.start} if ctx.start else {}),
                              **({"updated_at__date__lte": ctx.end} if ctx.end else {})).count()
        collected = metrics.collections(ctx.start, ctx.end, bde=u)
        tgt = Target.objects.filter(scope=Target.BDE, bde=u, metric=Target.REVENUE, period_type=Target.MONTH,
                                    period_start__lte=ctx.end or today(), period_end__gte=ctx.start or today()).aggregate(t=Sum("target_value"))["t"] or ZERO
        pct = (collected / tgt * 100).quantize(Decimal("0.1")) if tgt else ZERO
        rows.append([str(u), u.team.name if u.team else "-", submitted, approved, rejected, billed, collected, tgt, pct])
    return ReportResult("BDE Performance Report",
                        ["BDE", "Team", "Submitted", "Approved", "Rejected", "Billed (Rs.)", "Collected (Rs.)", "Revenue target (Rs.)", "Achievement %"],
                        rows, ["Total", "", sum(r[2] for r in rows), sum(r[3] for r in rows), sum(r[4] for r in rows), _sumcol(rows, 5), _sumcol(rows, 6),
                               _sumcol(rows, 7), ""], {5, 6, 7}, ["Collections = verified payments net of reversals/refunds."], _label(ctx))


@register("pending_payments", "Pending Payments Report", "Approved admissions with an outstanding verified balance.", MGR, "none")
def pending_payments(ctx):
    qs = _scoped_adm(ctx).filter(status=Admission.APPROVED).annotate(rec=Coalesce(Sum("payments__amount", filter=Q(payments__status="VERIFIED")), ZERO))
    if ctx.course:
        qs = qs.filter(course=ctx.course)
    rows = []
    for a in qs.order_by("admission_date"):
        bal = a.final_fee - a.rec
        if bal <= 0:
            continue
        nxt = EMIInstallment.objects.filter(plan__admission=a).exclude(status="PAID").order_by("due_date").first()
        rows.append([a.student.student_id, a.student.full_name, a.course_name, str(a.bde), a.final_fee, a.rec, bal,
                     a.get_payment_status_display(), nxt.due_date if nxt else None])
    return ReportResult("Pending Payments Report", ["Student ID", "Student", "Course", "BDE", "Final fee", "Received", "Balance", "Payment status", "Next EMI due"],
                        rows, ["", "", "", "Total", _sumcol(rows, 4), _sumcol(rows, 5), _sumcol(rows, 6), "", ""], {4, 5, 6}, [], _label(ctx))


# ---------------------------------------------------------------------- EMI
def _inst_rows(qs):
    return [[i.plan.admission.student.student_id, i.plan.admission.student.full_name, i.plan.admission.course_name, f"#{i.number}/{i.plan.installments_count}",
             i.due_date, i.amount_due, i.amount_paid, i.outstanding, i.get_status_display(), str(i.plan.admission.bde)] for i in qs]


_EMI_HEAD = ["Student ID", "Student", "Course", "Installment", "Due date", "Amount due", "Paid (verified)", "Outstanding", "Status", "BDE"]


def _inst_qs(ctx):
    scoped = _scoped_adm(ctx)
    return EMIInstallment.objects.filter(plan__admission__in=scoped, plan__status="ACTIVE").select_related("plan__admission__student", "plan__admission__bde")


@register("emi_due", "EMI Due Report", "Unpaid installments falling due in the selected period.", ALL_SALES)
def emi_due(ctx):
    qs = _rng(_inst_qs(ctx).exclude(status="PAID"), "due_date", ctx)
    if ctx.course:
        qs = qs.filter(plan__admission__course=ctx.course)
    rows = _inst_rows(qs.order_by("due_date"))
    return ReportResult("EMI Due Report", _EMI_HEAD, rows, ["", "", "", "", "Total", _sumcol(rows, 5), _sumcol(rows, 6), _sumcol(rows, 7), "", ""], {5, 6, 7}, [], _label(ctx))


@register("emi_overdue", "EMI Overdue Report", "Installments past their due date with a balance remaining.", ALL_SALES, "none")
def emi_overdue(ctx):
    qs = _inst_qs(ctx).filter(due_date__lt=today()).exclude(status="PAID")
    if ctx.course:
        qs = qs.filter(plan__admission__course=ctx.course)
    rows = _inst_rows(qs.order_by("due_date"))
    return ReportResult("EMI Overdue Report", _EMI_HEAD, rows, ["", "", "", "", "Total", _sumcol(rows, 5), _sumcol(rows, 6), _sumcol(rows, 7), "", ""], {5, 6, 7},
                        [f"As of {today():%d %b %Y}."], "")


@register("emi_collection", "EMI Collection History", "Verified EMI payments received.", MGR)
def emi_collection(ctx):
    qs = _rng(LedgerEntry.objects.filter(entry_type="EMI", direction="IN").select_related("admission__student", "payment__installment"), "txn_date", ctx)
    rows = [[e.txn_id, e.txn_date, e.admission.student.student_id, e.admission.student.full_name, e.admission.course_name,
             f"#{e.payment.installment.number}" if e.payment and e.payment.installment else "", e.reference, e.amount] for e in qs.order_by("txn_date", "id")]
    return ReportResult("EMI Collection History", ["Txn ID", "Date", "Student ID", "Student", "Course", "Installment", "Reference", "Amount (Rs.)"], rows,
                        ["", "", "", "", "", "", "Total", _sumcol(rows, 7)], {7}, [], _label(ctx))


# ------------------------------------------------------------------ clients
def _clients(ctx):
    from admissions.client_metrics import scope_clients
    from admissions.models import Client

    return scope_clients(ctx.user, Client.objects.select_related("created_by"))


@register("client_register", "Client Register", "IT-services clients with project value, verified received and outstanding.", ALL_SALES, "none", ["DRAFT", "PENDING", "APPROVED", "REJECTED", "CORRECTION", "CANCELLED"])
def client_register(ctx):
    qs = _clients(ctx).prefetch_related("installments")
    if ctx.status:
        qs = qs.filter(status=ctx.status)
    if ctx.start:
        qs = qs.filter(created_at__date__gte=ctx.start)
    if ctx.end:
        qs = qs.filter(created_at__date__lte=ctx.end)
    rows = [[c.client_code, c.name, c.get_service_type_display(), c.project_title, c.project_value, c.advance_amount, c.verified_received(), c.outstanding(), c.get_status_display(), str(c.created_by)] for c in qs.order_by("client_code")]
    return ReportResult("Client Register", ["Code", "Client", "Service", "Project", "Project value", "Advance claimed", "Verified received", "Outstanding", "Status", "Created by"], rows,
                        ["", "", "", "Total", _sumcol(rows, 4), _sumcol(rows, 5), _sumcol(rows, 6), _sumcol(rows, 7), "", ""], {4, 5, 6, 7}, ["Outstanding counts only verified money."], _label(ctx))


def _client_inst_rows(ctx, overdue):
    from admissions.models import Client, ClientInstallment

    qs = ClientInstallment.objects.filter(client__in=_clients(ctx).filter(status=Client.APPROVED), paid_on__isnull=True).select_related("client", "client__created_by")
    qs = qs.filter(due_date__lt=today()) if overdue else _rng(qs, "due_date", ctx)
    return [[i.client.client_code, i.client.name, i.client.project_title, f"#{i.number}", i.due_date, i.outstanding, i.get_status_display(), str(i.client.created_by)]
            for i in qs.order_by("due_date")]


_CI_HEAD = ["Code", "Client", "Project", "Instalment", "Due date", "Outstanding", "Status", "Created by"]


@register("client_emi_due", "Client Instalments Due", "Unpaid client instalments falling due in the selected period.", ALL_SALES)
def client_emi_due(ctx):
    rows = _client_inst_rows(ctx, False)
    return ReportResult("Client Instalments Due", _CI_HEAD, rows, ["", "", "", "", "Total", _sumcol(rows, 5), "", ""], {5}, [], _label(ctx))


@register("client_emi_overdue", "Client Instalments Overdue", "Client instalments past their due date and still unpaid.", ALL_SALES, "none")
def client_emi_overdue(ctx):
    rows = _client_inst_rows(ctx, True)
    return ReportResult("Client Instalments Overdue", _CI_HEAD, rows, ["", "", "", "", "Total", _sumcol(rows, 5), "", ""], {5}, [f"As of {today():%d %b %Y}."], "")


@register("client_collection", "Client Collections", "Verified client money received (advances and instalments).", MGR)
def client_collection(ctx):
    from admissions.client_metrics import collection_entries

    rows = [[d, c.client_code, c.name, kind, method, ref, amt] for d, c, kind, amt, method, ref in collection_entries(ctx.start, ctx.end)]
    return ReportResult("Client Collections", ["Date", "Code", "Client", "Type", "Method", "Reference", "Amount (Rs.)"], rows, ["", "", "", "", "", "Total", _sumcol(rows, 6)], {6}, [], _label(ctx))


# ---------------------------------------------------- invoices / refunds etc.
@register("invoice_register", "Invoice Register", "All issued fee invoices, receipts and credit notes.", FIN, "month", [s for s, _ in Invoice.STATUSES])
def invoice_register(ctx):
    qs = Invoice.objects.exclude(status=Invoice.DRAFT).select_related("admission__student")
    qs = qs.filter(issue_date__gte=ctx.start) if ctx.start else qs
    qs = qs.filter(issue_date__lte=ctx.end) if ctx.end else qs
    if ctx.course:
        qs = qs.filter(admission__course=ctx.course)
    if ctx.status:
        qs = qs.filter(status=ctx.status)
    rows = [[i.number, i.get_doc_type_display(), i.issue_date, i.admission.student.student_id, i.bill_to_name, i.admission.course_name, i.total,
             i.amount_received, i.balance, i.get_status_display()] for i in qs.order_by("issue_date", "id")]
    return ReportResult("Invoice Register", ["Number", "Type", "Issued", "Student ID", "Billed to", "Course", "Total", "Received", "Balance", "Status"], rows,
                        ["", "", "", "", "", "Total", _sumcol(rows, 6), _sumcol(rows, 7), _sumcol(rows, 8), ""], {6, 7, 8},
                        ["Cancelled documents stay listed (never deleted)."], _label(ctx))


@register("refunds", "Refund Report", "Refund requests and their outcome.", FIN, "month", [s for s, _ in Refund.STATUSES])
def refunds(ctx):
    qs = Refund.objects.select_related("admission__student", "requested_by", "decided_by")
    qs = qs.filter(requested_at__date__gte=ctx.start) if ctx.start else qs
    qs = qs.filter(requested_at__date__lte=ctx.end) if ctx.end else qs
    if ctx.status:
        qs = qs.filter(status=ctx.status)
    rows = [[r.requested_at.date(), r.admission.student.student_id, r.admission.student.full_name, r.admission.course_name, r.reason[:80],
             r.get_status_display(), str(r.requested_by), str(r.decided_by or ""), r.amount] for r in qs.order_by("requested_at")]
    paid = sum((r[8] for r in rows if r[5].startswith("Approved")), ZERO)
    return ReportResult("Refund Report", ["Requested", "Student ID", "Student", "Course", "Reason", "Status", "Requested by", "Decided by", "Amount (Rs.)"], rows,
                        ["", "", "", "", "", "", "", "Refunded (approved)", paid], {8}, [], _label(ctx))


@register("approval_audit", "Approval Audit Report", "Immutable log of every approval, rejection and verification.", MGR)
def approval_audit(ctx):
    qs = ApprovalRecord.objects.all()
    qs = qs.filter(created_at__date__gte=ctx.start) if ctx.start else qs
    qs = qs.filter(created_at__date__lte=ctx.end) if ctx.end else qs
    rows = [[a.created_at.strftime("%Y-%m-%d %I:%M %p"), a.object_type, a.object_label, a.stage, a.action, f"{a.from_status} -> {a.to_status}", a.actor_label, a.comment[:120]]
            for a in qs.order_by("created_at", "id")]
    return ReportResult("Approval Audit Report", ["When", "Object", "Reference", "Stage", "Action", "Status change", "By", "Comment"], rows, None, set(), [], _label(ctx))


@register("expense_category", "Expense Category Report", "Submitted, approved and paid totals per category vs budget.", FIN)
def expense_category(ctx):
    qs = _rng(Expense.objects.all(), "expense_date", ctx)
    rows = []
    for c in ExpenseCategory.objects.all():
        sub = qs.filter(category=c)
        submitted = sub.aggregate(t=Sum("amount"))["t"] or ZERO
        approved = sub.filter(status=Expense.APPROVED).aggregate(t=Sum("amount"))["t"] or ZERO
        paid = sub.filter(payment_status=Expense.PAID).aggregate(t=Sum("amount"))["t"] or ZERO
        rows.append([c.name, submitted, approved, paid, c.monthly_budget or ZERO])
    return ReportResult("Expense Category Report", ["Category", "Submitted", "Approved", "Paid (outflow)", "Monthly budget"], rows,
                        ["Total", _sumcol(rows, 1), _sumcol(rows, 2), _sumcol(rows, 3), _sumcol(rows, 4)], {1, 2, 3, 4}, [], _label(ctx))


@register("target_achievement", "Target Achievement Report", "Targets with verified actuals and achievement %.", (R.FOUNDER, R.MANAGER, R.BDE_HEAD))
def target_achievement(ctx):
    from targets import services as ts

    qs = ts.visible_targets(ctx.user)
    qs = qs.filter(period_end__gte=ctx.start) if ctx.start else qs
    qs = qs.filter(period_start__lte=ctx.end) if ctx.end else qs
    rows = []
    for t in qs.order_by("period_start"):
        p = ts.progress(t)
        rows.append([t.scope_label, t.get_metric_display(), f"{t.period_start:%b %Y}", t.target_value, p["actual"], p["pct"], p["remaining"], p["status"].replace("_", " ").title()])
    return ReportResult("Target Achievement Report", ["Scope", "Metric", "Period", "Target", "Actual (verified)", "Achievement %", "Remaining", "Status"], rows, None,
                        {3, 4, 6}, ["Admission targets are counts, not rupees."], _label(ctx))


def run_report(slug, user, start=None, end=None, course=None, status=""):
    rep = REPORTS[slug]
    return rep.func(Ctx(user=user, start=start, end=end, course=course, status=status))