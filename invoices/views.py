from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import roles as R
from core.audit import log_audit
from core.models import ApprovalRecord
from core.permissions import role_required
from core.viewkit import FilterForm, action, cell, form_page, money_cell, render_table

from . import services
from .forms import InvoiceEditForm, ItemFormSet
from .models import Invoice
from .services import InvoiceError

VIEW_ROLES = (R.FOUNDER, R.MANAGER, R.FINANCE)


@role_required(*VIEW_ROLES)
def invoice_list(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Number, student name or ID"})),
        "doc_type": forms.ChoiceField(required=False, choices=[("", "All document types")] + Invoice.DOC_TYPES),
        "status": forms.ChoiceField(required=False, choices=[("", "Any status")] + Invoice.STATUSES),
        "start": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
        "end": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
    })
    qs = Invoice.objects.select_related("admission__student")
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(number__icontains=cd["q"]) | Q(bill_to_name__icontains=cd["q"]) | Q(admission__student__student_id__icontains=cd["q"]))
        qs = qs.filter(doc_type=cd["doc_type"]) if cd["doc_type"] else qs
        qs = qs.filter(status=cd["status"]) if cd["status"] else qs
        qs = qs.filter(issue_date__gte=cd["start"]) if cd["start"] else qs
        qs = qs.filter(issue_date__lte=cd["end"]) if cd["end"] else qs
    return render_table(
        request, title="Invoices & Receipts", subtitle="Issued documents are never overwritten: corrections create a numbered revision.", filter_form=f, qs=qs,
        columns=["Number", "Type", "Student", "Course", "Total", "Received", "Balance", "Status", "Issued"],
        row=lambda i: [cell(i.number or f"Draft #{i.pk}", f"/invoices/{i.pk}/"), cell(i.get_doc_type_display()), cell(f"{i.admission.student.student_id} {i.bill_to_name}"),
                       cell(i.admission.course_name), money_cell(i.total), money_cell(i.amount_received), money_cell(i.balance),
                       cell(i.get_status_display(), badge=i.status), cell(f"{i.issue_date:%d %b %Y}" if i.issue_date else "-")],
        empty="No documents yet. A draft invoice is created automatically when a BDE submits an admission.")


@role_required(*VIEW_ROLES)
def invoice_detail(request, pk):
    inv = get_object_or_404(Invoice.objects.select_related("admission__student", "issued_by", "cancelled_by", "replaces"), pk=pk)
    user = request.user
    is_fee = inv.doc_type == Invoice.FEE_INVOICE
    revision = Invoice.objects.filter(replaces=inv).first()
    ctx = {
        "inv": inv, "title": inv.number or f"Draft invoice #{inv.pk}", "items": inv.items.all(), "revision": revision,
        "history": ApprovalRecord.objects.filter(object_type="invoice", object_id=inv.pk),
        "versions": Invoice.objects.filter(base_number=inv.base_number).exclude(base_number="").order_by("revision") if inv.base_number else [],
        "can_edit": is_fee and inv.status == Invoice.DRAFT,
        "can_issue": user.role == R.FOUNDER and is_fee and inv.status == Invoice.DRAFT and inv.admission.status == "APPROVED",
        "can_cancel": user.role == R.FOUNDER and inv.status == Invoice.ISSUED,
        "can_revise": user.role == R.FOUNDER and is_fee and inv.status == Invoice.ISSUED and revision is None,
        "can_request_correction": is_fee and inv.status == Invoice.ISSUED and not inv.correction_requested and user.role in (R.MANAGER, R.FINANCE),
        "can_reset": is_fee and inv.status == Invoice.DRAFT and inv.manually_edited and not inv.replaces_id,
    }
    return render(request, "invoices/detail.html", ctx)


@role_required(*VIEW_ROLES)
def invoice_pdf(request, pk):
    inv = get_object_or_404(Invoice, pk=pk)
    if inv.status == Invoice.DRAFT:
        # Drafts are rendered on the fly with a DRAFT watermark and are never stored.
        from django.http import HttpResponse

        from .pdf import render_pdf

        resp = HttpResponse(render_pdf(inv), content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="draft-{inv.pk}.pdf"'
        return resp
    if not inv.pdf:
        raise Http404
    log_audit("INVOICE_PDF_DOWNLOADED", request=request, obj=inv, comment=inv.number or "")
    disp = request.GET.get("download")
    resp = FileResponse(inv.pdf.open("rb"), content_type="application/pdf", as_attachment=bool(disp), filename=f"{inv.number}.pdf")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


@role_required(*VIEW_ROLES)
def invoice_edit(request, pk):
    """Manual editing of a DRAFT invoice (line items, discount, tax %, notes, terms, billing details)."""
    inv = get_object_or_404(Invoice, pk=pk)
    if inv.status != Invoice.DRAFT or inv.doc_type != Invoice.FEE_INVOICE:
        messages.error(request, "Only draft fee invoices can be edited. For an issued invoice, request a correction.")
        return redirect("invoices:detail", pk=pk)
    before = {"discount": inv.discount, "subtotal": inv.subtotal, "total": inv.total, "items": [(i.description, str(i.amount)) for i in inv.items.all()],
              "bill_to_name": inv.bill_to_name, "bill_to_email": inv.bill_to_email}
    form = InvoiceEditForm(request.POST or None, instance=inv)
    formset = ItemFormSet(request.POST or None, instance=inv)
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            obj = form.save(commit=False)
            formset.save()
            obj.manually_edited = True
            services.recalc(obj)
            obj.save()
            log_audit("INVOICE_DRAFT_EDITED", request=request, obj=obj, previous=before,
                      new={"discount": obj.discount, "subtotal": obj.subtotal, "total": obj.total, "items": [(i.description, str(i.amount)) for i in obj.items.all()]},
                      comment=form.cleaned_data["edit_reason"])
        messages.success(request, "Draft invoice updated. It is marked as manually edited and will not be overwritten automatically.")
        return redirect("invoices:detail", pk=pk)
    return render(request, "invoices/edit.html", {"form": form, "formset": formset, "inv": inv, "title": f"Edit draft invoice #{inv.pk}"})


@role_required(R.FOUNDER, R.MANAGER, R.FINANCE)
@require_POST
def invoice_action(request, pk):
    inv = get_object_or_404(Invoice, pk=pk)
    what, reason = request.POST.get("do"), request.POST.get("reason", "")
    try:
        if what == "issue":
            services.issue_invoice(inv, request.user)
            messages.success(request, "Invoice issued and emailed to the student (with a copy to the organisation).")
        elif what == "cancel":
            services.cancel_invoice(inv, request.user, reason)
            messages.success(request, "Document cancelled. The record is kept for audit.")
        elif what == "revise":
            new = services.start_revision(inv, request.user, reason)
            messages.success(request, "Revision created as a draft. Edit it, then issue it.")
            return redirect("invoices:edit", pk=new.pk)
        elif what == "correction":
            services.request_correction(inv, request.user, reason)
            messages.success(request, "Correction request sent to the Founder.")
        elif what == "reset":
            if request.user.role not in (R.FOUNDER, R.MANAGER, R.FINANCE):
                raise PermissionDenied
            services.reset_draft_from_admission(inv, request.user)
            messages.success(request, "Draft rebuilt from the admission data.")
        else:
            raise Http404
    except InvoiceError as exc:
        messages.error(request, str(exc))
    return redirect("invoices:detail", pk=pk)
