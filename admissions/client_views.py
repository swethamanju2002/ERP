from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from core import roles as R
from core.documents import save_document
from core.models import ApprovalRecord, UploadedDocument
from core.permissions import role_required
from core.utils import today
from core.viewkit import FilterForm, action, cell, form_page, money_cell, render_table

from . import client_payments as cp
from . import client_services as cs
from .client_forms import ClientForm, ClientPaymentForm
from .client_metrics import scope_clients
from .models import Client, ClientBill, ClientDocument, ClientInstallment, ClientPayment
from .services import WorkflowError

CLIENT_ROLES = (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)
CREATORS = cs.CREATOR_ROLES


def _scoped(user):
    return scope_clients(user, Client.objects.select_related("created_by", "approved_by", "lead"))


def _get(request, pk):
    return get_object_or_404(_scoped(request.user), pk=pk)


def _waiting_for(user, qs):
    if user.role == R.FOUNDER:
        return qs.filter(status=Client.PENDING)
    if user.role == R.MANAGER:
        return qs.filter(status=Client.PENDING, approver_role=R.MANAGER).exclude(created_by=user)
    return qs.none()


@role_required(*CLIENT_ROLES)
def client_list(request):
    user = request.user
    fields = {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Name, code, email or mobile"})),
        "status": forms.ChoiceField(required=False, choices=[("", "Any status")] + Client.STATUSES),
        "service": forms.ChoiceField(required=False, choices=[("", "Any service")] + Client.SERVICES),
    }
    f = FilterForm.build(request.GET, fields)
    qs = _scoped(user)
    can_approve = user.role in (R.FOUNDER, R.MANAGER)
    waiting = request.GET.get("tab") == "waiting" and can_approve
    if waiting:
        qs = _waiting_for(user, qs)
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(name__icontains=cd["q"]) | Q(client_code__icontains=cd["q"]) | Q(email__icontains=cd["q"]) | Q(mobile__icontains=cd["q"]) | Q(contact_person__icontains=cd["q"]))
        if cd["status"]:
            qs = qs.filter(status=cd["status"])
        if cd["service"]:
            qs = qs.filter(service_type=cd["service"])
    acts = []
    if can_approve:
        n = _waiting_for(user, _scoped(user)).count()
        acts.append(action(f"Waiting for me ({n})" if not waiting else "Show all", "/admissions/clients/" if waiting else "/admissions/clients/?tab=waiting", "btn-outline-warning", "hourglass-split"))
    if user.role in CREATORS:
        acts.append(action("New client", "/admissions/clients/new/", "btn-primary", "plus-circle"))
    return render_table(
        request, title="Clients", subtitle="Waiting for my approval" if waiting else "", filter_form=f, qs=qs.order_by("-created_at"), actions=acts,
        columns=["Code", "Client", "Service", "Project", "Value", "Advance claimed", "Created by", "Status"],
        row=lambda c: [cell(c.client_code, f"/admissions/clients/{c.pk}/"), cell(c.name), cell(c.get_service_type_display()), cell(c.project_title),
                       money_cell(c.project_value), money_cell(c.advance_amount), cell(str(c.created_by)), cell(c.get_status_display(), badge=c.status)],
        empty="No clients yet.")


@role_required(*CREATORS)
def client_create(request):
    from leads.models import Lead

    lead = None
    lead_pk = request.GET.get("lead") or request.POST.get("lead")
    if lead_pk and str(lead_pk).isdigit():
        from leads.views import _lead_or_403
        lead = _lead_or_403(request, lead_pk)
        if lead.status != Lead.WON or lead.line != Lead.SERVICES:
            messages.error(request, "Only a Won services lead can be converted to a client.")
            return redirect("leads:detail", pk=lead.pk)
        if hasattr(lead, "client"):
            messages.info(request, "This lead is already converted to a client.")
            return redirect("admissions:client_detail", pk=lead.client.pk)
    initial = {}
    if lead:
        initial = {"name": lead.company or lead.name, "contact_person": lead.name, "email": lead.email, "mobile": lead.phone, "city": lead.city,
                   "kind": Client.COMPANY if lead.company else Client.INDIVIDUAL, "project_description": lead.notes}
    form = ClientForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        c = form.save(commit=False)
        c.created_by, c.lead = request.user, lead
        c.save()
        messages.success(request, f"Client {c.client_code} saved as draft. Add documents, then submit for approval.")
        return redirect("admissions:client_detail", pk=c.pk)
    return form_page(request, form, title="New client", submit="Save draft", cancel_url="/admissions/clients/", breadcrumbs=[("Clients", "/admissions/clients/")],
                     help_text="Fill the client and project details. After saving you can upload documents and submit for approval." + (f" Prefilled from lead {lead.name}." if lead else ""),
)


@role_required(*CREATORS)
def client_edit(request, pk):
    c = _get(request, pk)
    if c.created_by_id != request.user.id or c.status not in Client.EDITABLE:
        messages.error(request, "Only the creator can edit a draft or a client returned for correction.")
        return redirect("admissions:client_detail", pk=c.pk)
    form = ClientForm(request.POST or None, instance=c)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Client updated.")
        return redirect("admissions:client_detail", pk=c.pk)
    return form_page(request, form, title=f"Edit {c.client_code}", cancel_url=f"/admissions/clients/{c.pk}/", breadcrumbs=[("Clients", "/admissions/clients/")])


@role_required(*CLIENT_ROLES)
def client_detail(request, pk):
    user = request.user
    c = _get(request, pk)
    mine = c.created_by_id == user.id
    hist = ApprovalRecord.objects.filter(object_type="client", object_id=c.pk)
    ctx = {
        "c": c, "title": c.name, "history": hist, "docs": c.documents.select_related("document", "uploaded_by"),
        "last_comment": hist.exclude(action="SUBMIT").order_by("-created_at").first(),
        "can_edit": mine and c.status in Client.EDITABLE and user.role in CREATORS,
        "can_submit": mine and c.status in Client.EDITABLE and user.role in CREATORS,
        "can_decide": cs.can_decide(user, c),
        "can_cancel": c.status not in (Client.CANCELLED, Client.APPROVED) and (user.role == R.FOUNDER or mine),
        "can_upload": c.status in Client.EDITABLE + (Client.PENDING,) and (mine or user.role in (R.FOUNDER, R.MANAGER)),
        "bills": c.bills.select_related("issued_by"), "received": c.verified_received(), "outstanding": c.outstanding(), "reported_pending": c.reported_pending(),
        "payments": c.payments.select_related("reported_by", "verified_by", "installment"), "can_report": c.status == Client.APPROVED and c.outstanding() - c.reported_pending() > 0,
        "can_reverse": user.role == R.FOUNDER, "installments": c.installments.all(),
        "approve_label": "Final approve" if c.approver_role == R.FOUNDER else "Approve",
    }
    return render(request, "admissions/client_detail.html", ctx)


def _back(c):
    return redirect("admissions:client_detail", pk=c.pk)


@role_required(*CREATORS)
@require_POST
def client_submit(request, pk):
    c = _get(request, pk)
    try:
        c = cs.submit_client(c.pk, request.user)
        messages.success(request, "Client approved." if c.status == Client.APPROVED else f"Submitted - waiting for the {c.approver_role.title()}.")
    except WorkflowError as e:
        messages.error(request, str(e))
    return _back(c)


@role_required(R.MANAGER, R.FOUNDER)
@require_POST
def client_decide(request, pk):
    c = _get(request, pk)
    try:
        cs.decide_client(c.pk, request.user, request.POST.get("decision", "").upper(), request.POST.get("comment", ""))
        messages.success(request, "Decision recorded.")
    except WorkflowError as e:
        messages.error(request, str(e))
    return _back(c)


@role_required(*CLIENT_ROLES)
@require_POST
def client_cancel(request, pk):
    c = _get(request, pk)
    try:
        cs.cancel_client(c.pk, request.user, request.POST.get("reason", ""))
        messages.success(request, "Client cancelled.")
    except WorkflowError as e:
        messages.error(request, str(e))
    return _back(c)


@role_required(*CLIENT_ROLES)
@require_POST
def client_upload(request, pk):
    c = _get(request, pk)
    user = request.user
    f = request.FILES.get("file")
    if not (c.created_by_id == user.id or user.role in (R.FOUNDER, R.MANAGER)) or c.status in (Client.CANCELLED, Client.REJECTED, Client.APPROVED):
        messages.error(request, "You cannot add documents now.")
        return _back(c)
    if not f:
        messages.error(request, "Choose a file to upload.")
        return _back(c)
    try:
        doc = save_document(f, UploadedDocument.OTHER, user)
    except Exception as e:  # validation message from the upload checker
        messages.error(request, " ".join(getattr(e, "messages", [str(e)])))
        return _back(c)
    ClientDocument.objects.create(client=c, document=doc, label=(request.POST.get("label") or "").strip()[:80], uploaded_by=user)
    messages.success(request, "Document added.")
    return _back(c)




@role_required(*CLIENT_ROLES)
def client_bill_pdf(request, pk, bill_pk):
    c = _get(request, pk)
    bill = get_object_or_404(ClientBill, pk=bill_pk, client=c)
    if not bill.pdf:
        raise Http404
    resp = FileResponse(bill.pdf.open("rb"), content_type="application/pdf", as_attachment=bool(request.GET.get("download")), filename=f"{bill.number}.pdf")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp



@role_required(*CLIENT_ROLES)
def client_bills(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Document no, client name or code"})),
        "type": forms.ChoiceField(required=False, choices=[("", "Invoices & receipts")] + ClientBill.DOC_TYPES),
    })
    qs = ClientBill.objects.filter(client__in=_scoped(request.user)).select_related("client")
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(number__icontains=cd["q"]) | Q(client__name__icontains=cd["q"]) | Q(client__client_code__icontains=cd["q"]))
        if cd["type"]:
            qs = qs.filter(doc_type=cd["type"])
    return render_table(
        request, title="Client Invoices & Receipts", subtitle="IT Services - project invoices and payment receipts", filter_form=f, qs=qs,
        columns=["Document", "Type", "Client", "Description", "Amount", "Date", "PDF"],
        row=lambda b: [cell(b.number, f"/admissions/clients/{b.client_id}/"), cell(b.get_doc_type_display()), cell(f"{b.client.client_code} {b.client.name}"), cell(b.description),
                       money_cell(b.total), cell(f"{b.issue_date:%d %b %Y}"), cell("Open", f"/admissions/clients/{b.client_id}/bills/{b.pk}/pdf/")],
        empty="Nothing issued yet.")


# ------------------------------------------------------------ approval queues (same pages the training side has)
def _queue(request, qs, title, subtitle):
    return render_table(
        request, title=title, subtitle=subtitle, filter_form=None, qs=qs.order_by("submitted_at"),
        columns=["Code", "Client", "Service", "Project", "Value", "Advance claimed", "Created by", "Submitted", ""],
        row=lambda c: [cell(c.client_code), cell(c.name), cell(c.get_service_type_display()), cell(c.project_title), money_cell(c.project_value), money_cell(c.advance_amount),
                       cell(str(c.created_by)), cell(f"{c.submitted_at:%d %b %Y}" if c.submitted_at else "-"), cell("Review", f"/admissions/clients/{c.pk}/")],
        empty="Nothing is waiting for you.")


@role_required(R.MANAGER)
def client_manager_queue(request):
    qs = Client.objects.select_related("created_by").filter(status=Client.PENDING, approver_role=R.MANAGER).exclude(created_by=request.user)
    return _queue(request, qs, "Manager Queue - Clients", "Clients created by the sales team, waiting for your approval.")


@role_required(R.FOUNDER)
def client_founder_center(request):
    qs = Client.objects.select_related("created_by").filter(status=Client.PENDING)
    return _queue(request, qs, "Founder Approval Center - Clients", "Clients created by Managers, plus anything still waiting at the Manager step. You can approve any of them.")


# ------------------------------------------------------------------------- payments
@role_required(R.FOUNDER, R.FINANCE)
def client_payment_queue(request):
    qs = ClientPayment.objects.filter(status=ClientPayment.REPORTED).select_related("client", "reported_by", "installment").order_by("reported_at")
    items = []
    for p in qs:
        dup = ClientPayment.objects.filter(reference=p.reference).exclude(pk=p.pk).exclude(status="REJECTED").exists() if p.reference else False
        items.append({"p": p, "dup": dup, "own": p.reported_by_id == request.user.id and request.user.role != R.FOUNDER})
    return render(request, "admissions/client_payment_queue.html", {"title": "Payment Verification - Clients", "items": items})


@role_required(R.FOUNDER, R.FINANCE)
@require_POST
def client_payment_decide(request, pk):
    note = request.POST.get("note", "")
    try:
        if request.POST.get("decision") == "verify":
            cp.verify_payment(pk, request.user, note)
            messages.success(request, "Payment verified: it now counts as received and the receipt was emailed to the client.")
        else:
            cp.reject_payment(pk, request.user, note)
            messages.success(request, "Payment rejected.")
    except WorkflowError as e:
        messages.error(request, str(e))
    return redirect("admissions:client_payment_queue")


@role_required(R.FOUNDER)
def client_payment_reverse(request, pk):
    p = get_object_or_404(ClientPayment, pk=pk)

    class F(forms.Form):
        reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}))

    form = F(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            cp.reverse_payment(pk, request.user, form.cleaned_data["reason"])
            messages.success(request, "Payment reversed and the receipt marked cancelled.")
            return redirect("admissions:client_detail", pk=p.client_id)
        except WorkflowError as e:
            messages.error(request, str(e))
    return form_page(request, form, title=f"Reverse payment of Rs. {p.amount}", submit="Reverse payment", cancel_url=f"/admissions/clients/{p.client_id}/",
                     help_text="The payment stops counting as received, the instalment balance re-opens and its receipt is marked cancelled. The record is kept for audit.")


@role_required(*CLIENT_ROLES)
def client_payment_report(request, pk, inst_pk=None):
    c = _get(request, pk)
    inst = get_object_or_404(ClientInstallment, pk=inst_pk, client=c) if inst_pk else None
    if c.status != Client.APPROVED:
        messages.error(request, "Payments can be reported only for approved clients.")
        return _back(c)
    form = ClientPaymentForm(request.POST or None, request.FILES or None, initial={"amount": inst.outstanding - inst.pending_reported if inst else None})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            proof = save_document(d["proof"], UploadedDocument.PAYMENT_PROOF, request.user) if d.get("proof") else None
            cp.report_payment(client=c, user=request.user, amount=d["amount"], method=d["method"], reference=d["reference"], paid_on=d["paid_on"], proof=proof, installment=inst)
            messages.success(request, "Payment reported. It counts as received only after Founder / Finance verification.")
            return _back(c)
        except WorkflowError as e:
            form.add_error(None, str(e))
    title = f"Report payment - instalment #{inst.number}" if inst else f"Report payment - {c.name}"
    return form_page(request, form, title=title, submit="Report payment", multipart=True, cancel_url=f"/admissions/clients/{c.pk}/", breadcrumbs=[("Clients", "/admissions/clients/")],
                     help_text="A reported payment is NOT income until it has been verified against the real bank / UPI / cash record.")


@role_required(R.FOUNDER, R.FINANCE)
def client_ledger(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Client, code or reference"})),
        "start": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
        "end": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
    })
    qs = ClientPayment.objects.filter(status__in=[ClientPayment.VERIFIED, ClientPayment.REVERSED]).select_related("client", "installment", "verified_by")
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(client__name__icontains=cd["q"]) | Q(client__client_code__icontains=cd["q"]) | Q(reference__icontains=cd["q"]))
        if cd["start"]:
            qs = qs.filter(paid_on__gte=cd["start"])
        if cd["end"]:
            qs = qs.filter(paid_on__lte=cd["end"])
    total = sum((p.amount for p in qs if p.status == ClientPayment.VERIFIED), Decimal("0.00"))
    can_rev = request.user.role == R.FOUNDER
    return render_table(
        request, title="Client Ledger", subtitle="Verified client money only. Reversals stay visible; nothing is edited.", filter_form=f, qs=qs.order_by("-paid_on", "-id"), per_page=30,
        columns=["Date", "Client", "Type", "Method", "Reference", "Amount", "Status", "Verified by", ""],
        row=lambda p: [cell(f"{p.paid_on:%d %b %Y}"), cell(f"{p.client.client_code} {p.client.name}", f"/admissions/clients/{p.client_id}/"),
                       cell("Advance" if p.is_advance else (f"Instalment #{p.installment.number}" if p.installment_id else "Payment")), cell(p.get_method_display()), cell(p.reference),
                       money_cell(p.amount), cell(p.get_status_display(), badge=p.status), cell(str(p.verified_by or "-")),
                       cell("Reverse", f"/admissions/clients/payments/{p.pk}/reverse/") if can_rev and p.status == ClientPayment.VERIFIED else cell("")],
        totals=[("Verified inflow in this list", f"Rs. {total}")])


# --------------------------------------------------------------------- EMI pages
def _inst_qs(user):
    return ClientInstallment.objects.filter(client__in=_scoped(user).filter(status=Client.APPROVED)).select_related("client", "client__created_by")


def _inst_table(request, qs, title, subtitle, empty):
    f = FilterForm.build(request.GET, {"q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Client name or code"}))})
    if f.is_valid() and f.cleaned_data["q"]:
        q = f.cleaned_data["q"]
        qs = qs.filter(Q(client__name__icontains=q) | Q(client__client_code__icontains=q))
    qs = qs.order_by("due_date")
    t = today()
    total = sum((i.outstanding for i in qs), Decimal("0.00"))
    return render_table(
        request, title=title, subtitle=subtitle, filter_form=f, qs=qs, empty=empty,
        columns=["Client", "Project", "Created by", "Instalment", "Due date", "Days", "Amount due", "Paid", "Outstanding", "Status", ""],
        row=lambda i: [cell(f"{i.client.client_code} {i.client.name}"), cell(i.client.project_title), cell(str(i.client.created_by)), cell(f"#{i.number} of {i.client.installments.count()}"),
                       cell(f"{i.due_date:%d %b %Y}"), cell(f"{(i.due_date - t).days:+d}d"), money_cell(i.amount_due), money_cell(i.amount_paid), money_cell(i.outstanding),
                       cell(i.get_status_display(), badge=i.status), cell("Open", f"/admissions/clients/{i.client_id}/")],
        totals=[("Outstanding in this list", f"Rs. {total}")])


@role_required(*CLIENT_ROLES)
def client_plans(request):
    f = FilterForm.build(request.GET, {"q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Client name or code"}))})
    qs = _scoped(request.user).filter(status=Client.APPROVED, installments__isnull=False).distinct().prefetch_related("installments")
    if f.is_valid() and f.cleaned_data["q"]:
        q = f.cleaned_data["q"]
        qs = qs.filter(Q(name__icontains=q) | Q(client_code__icontains=q))

    def row(c):
        rows = list(c.installments.all())
        paid = sum(1 for i in rows if i.status == "PAID")
        od = sum(1 for i in rows if i.status == "OVERDUE")
        return [cell(f"{c.client_code} {c.name}", f"/admissions/clients/{c.pk}/"), cell(c.project_title), cell(f"{len(rows)} x {c.get_emi_frequency_display().lower()}"), money_cell(c.balance_after_advance),
                cell(f"{paid} / {len(rows)} paid"), cell(f"{od} overdue" if od else "-", badge="OVERDUE" if od else None), money_cell(c.outstanding()), cell(str(c.created_by))]
    return render_table(request, title="EMI Plans - Clients", subtitle="Instalment plans of approved IT-services clients.", filter_form=f, qs=qs.order_by("-created_at"),
                        columns=["Client", "Project", "Plan", "EMI balance", "Progress", "Overdue", "Outstanding (verified)", "Created by"], row=row, empty="No client has an instalment plan yet.")


@role_required(*CLIENT_ROLES)
def client_upcoming(request):
    t = today()
    qs = _inst_qs(request.user).filter(due_date__gte=t, due_date__lte=t + timedelta(days=30), paid_on__isnull=True)
    return _inst_table(request, qs, "Upcoming EMI - Clients (next 30 days)", "Includes instalments due today. Reminders go out automatically at the configured timings.", "Nothing falls due in the next 30 days.")


@role_required(*CLIENT_ROLES)
def client_overdue(request):
    qs = _inst_qs(request.user).filter(due_date__lt=today(), paid_on__isnull=True)
    return _inst_table(request, qs, "Overdue EMI - Clients", "Past the due date with a verified balance still unpaid.", "No overdue instalments.")


@role_required(R.FOUNDER, R.MANAGER, R.FINANCE)
def client_reminders(request):
    from .models import ClientReminderLog

    qs = ClientReminderLog.objects.select_related("installment__client").order_by("-sent_at")
    return render_table(
        request, title="EMI Reminder History - Clients", subtitle="Every reminder sent for a client instalment. One reminder per instalment per timing - never duplicated.", filter_form=None, qs=qs, per_page=40,
        columns=["When", "Client", "Instalment", "Timing"],
        row=lambda r: [cell(f"{timezone.localtime(r.sent_at):%d %b %Y %I:%M %p}"), cell(f"{r.installment.client.client_code} {r.installment.client.name}", f"/admissions/clients/{r.installment.client_id}/"),
                       cell(f"#{r.installment.number}"), cell(r.reminder_key)], empty="No reminders sent yet.")