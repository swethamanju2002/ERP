from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from admissions.models import Admission
from core import roles as R
from core.audit import log_audit
from core.documents import save_document
from core.models import ApprovalRecord, OrganizationSettings, UploadedDocument
from core.permissions import role_required, scope_admissions
from core.utils import D, month_bounds, today
from core.viewkit import FilterForm, action, cell, form_page, money_cell, render_table

from . import services
from .forms import CategoryForm, ExpenseForm, ManualEntryForm, PaymentReportForm, RefundForm
from .models import Expense, ExpenseCategory, LedgerEntry, Payment, Refund
from .services import FinanceError

EXP_VIEW = (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD)
EXP_SUBMIT = (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD)


def _dt(v):
    return f"{timezone.localtime(v):%d %b %Y %I:%M %p}" if v else ""


# --------------------------------------------------------------- payments
@role_required(R.FOUNDER, R.FINANCE)
def payment_queue(request):
    qs = Payment.objects.filter(status=Payment.REPORTED).select_related("admission__student", "reported_by", "installment").order_by("reported_at")
    items = []
    for p in qs:
        dup = Payment.objects.filter(reference=p.reference).exclude(pk=p.pk).exclude(status="REJECTED").exists() if p.reference else False
        items.append({"p": p, "dup": dup, "blocked": p.admission.status != Admission.APPROVED, "own": p.reported_by_id == request.user.id and request.user.role != R.FOUNDER})
    return render(request, "finance/payment_queue.html", {"title": "Payment Verification", "items": items})


@role_required(R.FOUNDER, R.FINANCE)
@require_POST
def payment_decide(request, pk):
    note = request.POST.get("note", "")
    try:
        if request.POST.get("decision") == "verify":
            services.verify_payment(pk, request.user, note)
            messages.success(request, "Payment verified: ledger entry posted and receipt emailed to the student.")
        else:
            services.reject_payment(pk, request.user, note)
            messages.success(request, "Payment rejected.")
    except FinanceError as exc:
        messages.error(request, str(exc))
    return redirect("finance:payment_queue")


@role_required(R.FOUNDER)
def payment_reverse(request, pk):
    payment = get_object_or_404(Payment, pk=pk)

    class F(forms.Form):
        reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}))

    form = F(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            services.reverse_payment(pk, request.user, form.cleaned_data["reason"])
            messages.success(request, "Payment reversed with an opposite ledger entry.")
            return redirect("admissions:detail", pk=payment.admission_id)
        except FinanceError as exc:
            messages.error(request, str(exc))
    return form_page(request, form, title=f"Reverse payment of Rs. {payment.amount}", submit="Reverse payment", cancel_url=f"/admissions/{payment.admission_id}/",
                     help_text="This posts an opposite ledger entry, cancels the receipt and re-opens the balance. The original entry is kept for audit.")


def _report(request, adm, installment=None):
    user = request.user
    form = PaymentReportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            proof = save_document(d["proof"], UploadedDocument.PAYMENT_PROOF, user) if d.get("proof") else None
            services.report_payment(admission=adm, amount=d["amount"], method=d["method"], reference=d["reference"], paid_on=d["paid_on"], proof=proof,
                                    user=user, installment=installment)
            messages.success(request, "Payment reported. It will count as received only after Founder/Finance verification.")
            return redirect(f"/emi/installments/{installment.pk}/" if installment else f"/admissions/{adm.pk}/")
        except FinanceError as exc:
            form.add_error(None, str(exc))
    return form_page(request, form, title=("Report payment - installment #%s" % installment.number) if installment else f"Report payment - {adm.student.full_name}",
                     submit="Report payment", multipart=True, cancel_url=f"/admissions/{adm.pk}/",
                     help_text="A reported payment is NOT income until it has been verified against the actual receipt.")


@role_required(R.FOUNDER, R.FINANCE, R.MANAGER, R.BDE_HEAD, R.BDE)
def payment_report(request, admission_pk):
    adm = get_object_or_404(scope_admissions(request.user, Admission.objects.all()), pk=admission_pk)
    if adm.status != Admission.APPROVED:
        raise PermissionDenied
    return _report(request, adm)


# ------------------------------------------------------------------ ledger
@role_required(R.FOUNDER, R.FINANCE)
def ledger(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Txn ID, reference or notes"})),
        "type": forms.ChoiceField(required=False, choices=[("", "All types")] + LedgerEntry.TYPES),
        "direction": forms.ChoiceField(required=False, choices=[("", "In & out"), ("IN", "Inflow"), ("OUT", "Outflow")]),
        "start": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
        "end": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
    })
    s, e = month_bounds(today())
    qs = LedgerEntry.objects.select_related("admission__student", "expense")
    if f.is_valid():
        cd = f.cleaned_data
        s, e = cd["start"] or None, cd["end"] or None
        if cd["q"]:
            qs = qs.filter(Q(txn_id__icontains=cd["q"]) | Q(reference__icontains=cd["q"]) | Q(notes__icontains=cd["q"]))
        qs = qs.filter(entry_type=cd["type"]) if cd["type"] else qs
        qs = qs.filter(direction=cd["direction"]) if cd["direction"] else qs
        qs = qs.filter(txn_date__gte=cd["start"]) if cd["start"] else qs
        qs = qs.filter(txn_date__lte=cd["end"]) if cd["end"] else qs
    inflow = qs.filter(direction="IN").aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    outflow = qs.filter(direction="OUT").aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    can_reverse = request.user.role == R.FOUNDER

    def row(x):
        who = x.admission.student.full_name if x.admission else (x.expense.expense_id if x.expense else "-")
        link = f"/admissions/{x.admission_id}/" if x.admission_id else (f"/finance/expenses/{x.expense_id}/" if x.expense_id else None)
        rev = ""
        if can_reverse and x.payment_id and x.direction == "IN" and not hasattr(x, "reversed_by"):
            rev = cell("Reverse", f"/finance/payments/{x.payment_id}/reverse/")
        return [cell(x.txn_id), cell(f"{x.txn_date:%d %b %Y}"), cell(x.get_entry_type_display() + (f" ({x.expense.get_business_display()})" if x.expense_id and x.expense.business == "SERVICES" else "")), cell(who, link), cell(x.reference), money_cell(x.amount),
                cell("In" if x.direction == "IN" else "Out", badge="VERIFIED" if x.direction == "IN" else "OVERDUE"), cell(x.notes[:60]), rev or cell("")]

    acts = [action("Other income / adjustment", "/finance/ledger/manual/", "btn-outline-primary", "plus-slash-minus")] if can_reverse else []
    return render_table(request, title="Financial Ledger", subtitle="Append-only: corrections are made with reversal entries, never edits.", filter_form=f, qs=qs, per_page=30,
                        columns=["Txn ID", "Date", "Type", "Student / expense", "Reference", "Amount", "Dir.", "Notes", ""], row=row, actions=acts,
                        totals=[("Inflow", f"Rs. {inflow}"), ("Outflow", f"Rs. {outflow}"), ("Net cash movement (not profit)", f"Rs. {inflow - outflow}")])


@role_required(R.FOUNDER)
def ledger_manual(request):
    form = ManualEntryForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            doc = save_document(d["evidence"], UploadedDocument.OTHER, request.user) if d.get("evidence") else None
            services.post_manual_entry(user=request.user, entry_type=d["entry_type"], direction=d["direction"], amount=d["amount"], method=d.get("method", ""),
                                       reference=d.get("reference", ""), notes=d["notes"], document=doc, txn_date=d["txn_date"])
            messages.success(request, "Ledger entry posted.")
            return redirect("finance:ledger")
        except FinanceError as exc:
            form.add_error(None, str(exc))
    return form_page(request, form, title="Other income / documented adjustment", multipart=True, breadcrumbs=[("Ledger", "/finance/ledger/")], cancel_url="/finance/ledger/",
                     help_text="Course-fee and EMI income is posted automatically on verification - do not enter it here (that would double count).")


# ---------------------------------------------------------------- expenses
@role_required(*EXP_VIEW)
def expense_list(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "ID, description or vendor"})),
        "category": forms.ModelChoiceField(ExpenseCategory.objects.all(), required=False, empty_label="All categories"),
        "status": forms.ChoiceField(required=False, choices=[("", "Any status")] + Expense.STATUSES),
        "business": forms.ChoiceField(required=False, choices=[("", "IT Training & IT Services")] + Expense.BUSINESSES),
        "start": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
        "end": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
    })
    qs = Expense.objects.select_related("category", "submitted_by")
    if request.user.role == R.BDE_HEAD:
        qs = qs.filter(submitted_by=request.user)
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(expense_id__icontains=cd["q"]) | Q(description__icontains=cd["q"]) | Q(vendor__icontains=cd["q"]))
        qs = qs.filter(category=cd["category"]) if cd["category"] else qs
        qs = qs.filter(status=cd["status"]) if cd["status"] else qs
        qs = qs.filter(business=cd["business"]) if cd["business"] else qs
        qs = qs.filter(expense_date__gte=cd["start"]) if cd["start"] else qs
        qs = qs.filter(expense_date__lte=cd["end"]) if cd["end"] else qs
    sub = qs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    appr = qs.filter(status=Expense.APPROVED).aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    paid = qs.filter(payment_status=Expense.PAID).aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    acts = [action("Add expense", "/finance/expenses/new/", "btn-primary", "plus-circle")]
    if request.user.role in (R.FOUNDER, R.FINANCE):
        acts.append(action("Categories", "/finance/expenses/categories/", icon="tags"))
    return render_table(
        request, title="Expenses", filter_form=f, qs=qs, actions=acts, columns=["ID", "Date", "For", "Category", "Description", "Amount", "Approval", "Payment", "By"],
        row=lambda e: [cell(e.expense_id, f"/finance/expenses/{e.pk}/"), cell(f"{e.expense_date:%d %b %Y}"), cell(e.get_business_display()), cell(e.category.name), cell(e.description[:50]), money_cell(e.amount),
                       cell(e.get_status_display(), badge=e.status), cell(e.get_payment_status_display(), badge="PAID" if e.payment_status == "PAID" else "UNPAID"), cell(str(e.submitted_by))],
        totals=[("Submitted (all statuses)", f"Rs. {sub}"), ("Approved (incl. paid)", f"Rs. {appr + paid}"), ("Paid = cash outflow", f"Rs. {paid}")])


@role_required(*EXP_SUBMIT)
def expense_create(request):
    form = ExpenseForm(request.POST or None, request.FILES or None, initial={"paid_by": str(request.user)})
    if request.method == "POST" and form.is_valid():
        exp = form.save(commit=False)
        exp.submitted_by = request.user
        f = form.cleaned_data.get("receipt_file")
        if f:
            exp.receipt = save_document(f, UploadedDocument.EXPENSE_RECEIPT, request.user)
        services.submit_expense(exp, request.user)
        messages.success(request, f"Expense {exp.expense_id} submitted ({exp.get_status_display()}).")
        return redirect("finance:expense_detail", pk=exp.pk)
    return form_page(request, form, title="Add expense", submit="Submit expense", multipart=True, breadcrumbs=[("Expenses", "/finance/expenses/")], cancel_url="/finance/expenses/")


def _can_edit_expense(user, e):
    if e.payment_status != Expense.UNPAID or e.status == Expense.REJECTED:
        return False
    return user.role == R.FOUNDER or (e.submitted_by_id == user.id and e.status == Expense.SUBMITTED)


@role_required(*EXP_VIEW)
def expense_edit(request, pk):
    e = get_object_or_404(Expense, pk=pk)
    if not _can_edit_expense(request.user, e):
        raise PermissionDenied
    before = {"amount": str(e.amount), "category": str(e.category), "date": str(e.expense_date), "description": e.description}
    form = ExpenseForm(request.POST or None, request.FILES or None, instance=e)
    if request.method == "POST" and form.is_valid():
        exp = form.save(commit=False)
        f = form.cleaned_data.get("receipt_file")
        if f:
            exp.receipt = save_document(f, UploadedDocument.EXPENSE_RECEIPT, request.user)
        exp.save()
        log_audit("EXPENSE_EDITED", request=request, obj=exp, previous=before, new={"amount": str(exp.amount), "category": str(exp.category), "date": str(exp.expense_date), "description": exp.description})
        messages.success(request, f"Expense {exp.expense_id} updated.")
        return redirect("finance:expense_detail", pk=exp.pk)
    return form_page(request, form, title=f"Edit expense {e.expense_id}", submit="Save changes", multipart=True, breadcrumbs=[("Expenses", "/finance/expenses/")], cancel_url=f"/finance/expenses/{e.pk}/")


def _can_decide(user, e, org):
    if e.submitted_by_id == user.id:
        return False
    if user.role == R.MANAGER and e.status == Expense.SUBMITTED:
        return True
    return user.role == R.FOUNDER and (e.status == Expense.MANAGER_APPROVED or (e.status == Expense.SUBMITTED and not org.expense_manager_required))


@role_required(*EXP_VIEW)
def expense_detail(request, pk):
    e = get_object_or_404(Expense.objects.select_related("category", "submitted_by", "approved_by", "manager_reviewer", "receipt"), pk=pk)
    if request.user.role == R.BDE_HEAD and e.submitted_by_id != request.user.id:
        raise PermissionDenied
    org = OrganizationSettings.load()
    ctx = {"e": e, "title": e.expense_id, "history": ApprovalRecord.objects.filter(object_type="expense", object_id=e.pk), "can_decide": _can_decide(request.user, e, org), "can_edit": _can_edit_expense(request.user, e),
           "can_pay": request.user.role in (R.FOUNDER, R.FINANCE) and e.status == Expense.APPROVED and e.payment_status == Expense.UNPAID
           and (e.submitted_by_id != request.user.id or request.user.role == R.FOUNDER)}
    return render(request, "finance/expense_detail.html", ctx)


@role_required(R.MANAGER, R.FOUNDER, R.FINANCE)
@require_POST
def expense_action(request, pk):
    what, comment = request.POST.get("decision"), request.POST.get("comment", "")
    try:
        if what in ("approve", "reject"):
            if request.user.role == R.FINANCE:
                raise FinanceError("Finance cannot approve expenses.")
            services.decide_expense(pk, request.user, what == "approve", comment)
            messages.success(request, f"Expense {what}d.")
        elif what == "pay":
            services.mark_expense_paid(pk, request.user)
            messages.success(request, "Payment recorded: cash outflow posted to the ledger.")
    except FinanceError as exc:
        messages.error(request, str(exc))
    return redirect("finance:expense_detail", pk=pk)


@role_required(R.MANAGER, R.FOUNDER)
def expense_queue(request):
    org = OrganizationSettings.load()
    if request.user.role == R.MANAGER:
        qs = Expense.objects.filter(status=Expense.SUBMITTED)
    else:
        qs = Expense.objects.filter(status__in=[Expense.MANAGER_APPROVED] + ([] if org.expense_manager_required else [Expense.SUBMITTED]))
    return render_table(request, title="Expense Approval Queue", qs=qs.select_related("category", "submitted_by"),
                        columns=["ID", "Date", "Category", "Description", "Amount", "Submitted by", ""],
                        row=lambda e: [cell(e.expense_id), cell(f"{e.expense_date:%d %b %Y}"), cell(e.category.name), cell(e.description[:60]), money_cell(e.amount),
                                       cell(str(e.submitted_by)), cell("Review", f"/finance/expenses/{e.pk}/")], empty="No expenses are waiting for you.")


@role_required(R.FOUNDER, R.FINANCE)
def category_list(request):
    return render_table(request, title="Expense Categories", qs=ExpenseCategory.objects.all(), actions=[action("New category", "/finance/expenses/categories/new/", "btn-primary", "plus-circle")],
                        columns=["Category", "Monthly budget", "Status", ""],
                        row=lambda c: [cell(c.name), money_cell(c.monthly_budget) if c.monthly_budget else cell("-"),
                                       cell("Active" if c.is_active else "Inactive", badge="ACTIVE" if c.is_active else "CANCELLED"),
                                       cell("Edit", f"/finance/expenses/categories/{c.pk}/") if request.user.role == R.FOUNDER else cell("")],
                        subtitle="Only the Founder can add or change categories and budgets.")


@role_required(R.FOUNDER)
def category_form(request, pk=None):
    obj = get_object_or_404(ExpenseCategory, pk=pk) if pk else None
    form = CategoryForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        c = form.save()
        log_audit("EXPENSE_CATEGORY_SAVED", request=request, obj=c, new={"name": c.name, "budget": str(c.monthly_budget)})
        messages.success(request, "Category saved.")
        return redirect("finance:category_list")
    return form_page(request, form, title="Expense category", breadcrumbs=[("Categories", "/finance/expenses/categories/")], cancel_url="/finance/expenses/categories/")


# ----------------------------------------------------------------- refunds
@role_required(R.FOUNDER, R.FINANCE, R.MANAGER)
def refund_list(request):
    can_decide = request.user.role == R.FOUNDER
    return render(request, "finance/refund_list.html", {"title": "Refunds", "refunds": Refund.objects.select_related("admission__student", "requested_by", "decided_by"), "can_decide": can_decide})


@role_required(R.FOUNDER, R.FINANCE, R.MANAGER)
def refund_create(request, admission_pk):
    adm = get_object_or_404(Admission, pk=admission_pk)
    form = RefundForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            ev = save_document(d["evidence"], UploadedDocument.REFUND_EVIDENCE, request.user) if d.get("evidence") else None
            services.request_refund(admission=adm, amount=d["amount"], reason=d["reason"], method=d["method"], reference=d["reference"], evidence=ev, user=request.user)
            messages.success(request, "Refund requested - the Founder must approve it.")
            return redirect("finance:refund_list")
        except FinanceError as exc:
            form.add_error(None, str(exc))
    return form_page(request, form, title=f"Request refund - {adm.student.full_name}", submit="Request refund", multipart=True, cancel_url=f"/admissions/{adm.pk}/",
                     help_text=f"Refundable balance: Rs. {adm.verified_received() - adm.refunded_total()}. A different person (the Founder) must approve.")


@role_required(R.FOUNDER)
@require_POST
def refund_decide(request, pk):
    try:
        services.decide_refund(pk, request.user, request.POST.get("decision") == "approve", request.POST.get("note", ""))
        messages.success(request, "Refund decision recorded.")
    except FinanceError as exc:
        messages.error(request, str(exc))
    return redirect("finance:refund_list")