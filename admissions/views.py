from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.models import ApprovalRecord, AuditLog
from core.permissions import role_required, scope_admissions
from core.utils import D
from core.viewkit import FilterForm, action, cell, form_page, money_cell, render_table

from . import services
from .forms import AdmissionForm, CourseForm
from .models import Admission, Course
from .services import WorkflowError

LIST_ROLES = (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)
CANCELLABLE = (Admission.DRAFT, Admission.CORRECTION, Admission.MANAGER_REVIEW, Admission.FOUNDER_PENDING)


def _scoped(user):
    return scope_admissions(user, Admission.objects.select_related("student", "course", "bde", "bde__team"))


def _own_admission_or_404(request, pk):
    return get_object_or_404(_scoped(request.user), pk=pk)


# ------------------------------------------------------------------- list
def _filtered(request):
    user = request.user
    fields = {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Name, ID, email or mobile"})),
        "status": forms.ChoiceField(required=False, choices=[("", "Any approval status")] + Admission.STATUSES),
        "payment_status": forms.ChoiceField(required=False, choices=[("", "Any payment status")] + Admission.PAYMENT_STATUSES),
        "course": forms.ModelChoiceField(Course.objects.all(), required=False, empty_label="All courses"),
        "start": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
        "end": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
        "sort": forms.ChoiceField(required=False, choices=[("", "Newest first"), ("oldest", "Oldest first"), ("name", "Name A-Z"), ("fee", "Highest fee")]),
    }
    if user.role != R.BDE:
        scoped_users = User.objects.filter(role__in=[R.BDE, R.BDE_HEAD])
        if user.role == R.BDE_HEAD:
            scoped_users = scoped_users.filter(Q(team__head=user) | Q(pk=user.pk))
        fields["bde"] = forms.ModelChoiceField(scoped_users, required=False, empty_label="All BDEs")
    f = FilterForm.build(request.GET, fields)
    qs = _scoped(user).annotate(rec=Coalesce(Sum("payments__amount", filter=Q(payments__status="VERIFIED")), Decimal("0.00")))
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(student__full_name__icontains=cd["q"]) | Q(student__student_id__icontains=cd["q"]) | Q(student__email__icontains=cd["q"]) | Q(student__mobile__icontains=cd["q"]))
        for key in ("status", "payment_status", "course"):
            if cd.get(key):
                qs = qs.filter(**{key: cd[key]})
        if cd.get("bde"):
            qs = qs.filter(bde=cd["bde"])
        qs = qs.filter(admission_date__gte=cd["start"]) if cd["start"] else qs
        qs = qs.filter(admission_date__lte=cd["end"]) if cd["end"] else qs
        qs = qs.order_by({"oldest": "created_at", "name": "student__full_name", "fee": "-final_fee"}.get(cd["sort"], "-created_at"))
    return f, qs


@role_required(*LIST_ROLES)
def admission_list(request):
    f, qs = _filtered(request)
    can_export = request.user.role in (R.FOUNDER, R.MANAGER, R.FINANCE)
    acts = []
    if request.user.role in R.ADMISSION_CREATORS:
        acts.append(action("New admission", "/admissions/new/", "btn-primary", "plus-circle"))
    if can_export:
        q = request.GET.urlencode()
        acts += [action("CSV", f"/admissions/export/csv/?{q}", icon="filetype-csv"), action("Excel", f"/admissions/export/xlsx/?{q}", icon="file-earmark-excel")]
    return render_table(
        request, title="Students & Admissions", filter_form=f, qs=qs, actions=acts,
        columns=["Student ID", "Student", "Course", "BDE", "Final fee", "Verified received", "Approval", "Payment", "Admitted"],
        row=lambda a: [cell(a.student.student_id, f"/admissions/{a.pk}/"), cell(a.student.full_name), cell(a.course_name), cell(str(a.bde)), money_cell(a.final_fee),
                       money_cell(a.rec), cell(a.get_status_display(), badge=a.status), cell(a.get_payment_status_display(), badge=a.payment_status),
                       cell(f"{a.admission_date:%d %b %Y}")],
        empty="No admissions match.")


@role_required(R.FOUNDER, R.MANAGER, R.FINANCE)
def admission_export(request, fmt):
    from reports import exports
    from reports.builders import ReportResult

    _, qs = _filtered(request)
    rows = [[a.student.student_id, a.student.full_name, a.student.email, a.student.mobile, a.course_name, a.batch_name, a.admission_date, str(a.bde),
             a.get_status_display(), a.get_payment_status_display(), a.original_fee, a.discount_amount, a.final_fee, a.rec] for a in qs]
    rep = ReportResult("Admissions Export", ["Student ID", "Name", "Email", "Mobile", "Course", "Batch", "Admitted", "BDE", "Approval", "Payment", "Fee", "Discount",
                                             "Final fee", "Verified received"], rows, None, {10, 11, 12, 13}, [], "Filtered admission list")
    log_audit("REPORT_EXPORT", request=request, object_type="Admissions", comment=f"{fmt}, {len(rows)} rows")
    if fmt == "csv":
        resp = HttpResponse(exports.to_csv(rep), content_type="text/csv; charset=utf-8")
    elif fmt == "xlsx":
        resp = HttpResponse(exports.to_xlsx(rep), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    else:
        raise PermissionDenied
    resp["Content-Disposition"] = f'attachment; filename="admissions.{fmt}"'
    return resp


# ------------------------------------------------------------ create / edit
def _handle_form(request, adm=None):
    form = AdmissionForm(request.POST or None, request.FILES or None, user=request.user, instance=adm)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        if request.POST.get("action") == "submit":
            try:
                services.submit_admission(saved.pk, request.user)
            except WorkflowError as exc:
                messages.error(request, str(exc))
                return redirect("admissions:edit", pk=saved.pk)
            messages.success(request, "Admission submitted. A draft invoice was generated and the manager has been notified.")
        else:
            messages.success(request, "Draft saved. You can continue editing and submit later.")
        return redirect("admissions:detail", pk=saved.pk)
    fees = {str(c.pk): str(c.standard_fee) for c in form.fields["course"].queryset}
    return render(request, "admissions/form.html", {"form": form, "title": "Edit admission" if adm else "New admission", "course_fees": fees, "adm": adm,
                                                    "max_discount": form.org.max_discount_percent})


@role_required(*R.ADMISSION_CREATORS)
def admission_create(request):
    return _handle_form(request)


@role_required(*R.ADMISSION_CREATORS)
def admission_edit(request, pk):
    adm = get_object_or_404(Admission, pk=pk) if request.user.role == R.FOUNDER else get_object_or_404(Admission, pk=pk, bde=request.user)  # Founder = super admin
    if not adm.is_editable:
        messages.error(request, "This admission is already submitted and can no longer be edited.")
        return redirect("admissions:detail", pk=pk)
    return _handle_form(request, adm)


# ------------------------------------------------------------------ detail
@role_required(*LIST_ROLES)
def admission_detail(request, pk):
    from emi.models import EMIPlan
    from finance.models import Payment

    user = request.user
    adm = _own_admission_or_404(request, pk)
    privileged = user.role in (R.FOUNDER, R.MANAGER, R.FINANCE)
    invoices = adm.invoices.all() if privileged else adm.invoices.filter(status="ISSUED")
    org = adm_org = __import__("core.models", fromlist=["OrganizationSettings"]).OrganizationSettings.load()
    payments = adm.payments.select_related("reported_by", "verified_by", "installment")
    dup_refs = []
    for p in payments.exclude(reference=""):
        for o in Payment.objects.filter(reference=p.reference).exclude(admission=adm).exclude(status="REJECTED").select_related("admission__student"):
            dup_refs.append((p, o))
    same_student = Admission.objects.filter(student=adm.student, course=adm.course, status__in=Admission.OPEN_STATUSES).exclude(pk=adm.pk) if privileged else Admission.objects.none()
    ctx = {
        "adm": adm, "title": f"{adm.student.student_id} - {adm.student.full_name}", "payments": payments, "invoices": invoices,
        "history": ApprovalRecord.objects.filter(object_type="admission", object_id=adm.pk), "plan": getattr(adm, "emi_plan", None) if hasattr(adm, "emi_plan") else None,
        "changes": AuditLog.objects.filter(object_type="Admission", object_id=str(adm.pk))[:30] if privileged else [],
        "received": adm.verified_received(), "refunded": adm.refunded_total(), "balance": adm.balance(), "claimed_balance": D(adm.final_fee) - D(adm.initial_amount),
        "discount_over": adm.discount_exceeds_limit(org), "max_discount": org.max_discount_percent, "dup_refs": dup_refs, "same_student": same_student,
        "can_edit": user.role in R.ADMISSION_CREATORS and adm.bde_id == user.id and adm.is_editable,
        "can_manager": user.role == R.MANAGER and adm.status == Admission.MANAGER_REVIEW,
        "can_founder": user.role == R.FOUNDER and adm.status in (Admission.FOUNDER_PENDING, Admission.MANAGER_REVIEW),
        "can_cancel": adm.status in CANCELLABLE and (user.role == R.FOUNDER or (user.role in R.ADMISSION_CREATORS and adm.bde_id == user.id)),
        "can_refund": user.role in (R.FOUNDER, R.FINANCE, R.MANAGER) and adm.verified_received() > adm.refunded_total(),
        "can_report_payment": adm.status == Admission.APPROVED and adm.balance() > 0 and (user.role in (R.FOUNDER, R.FINANCE, R.MANAGER, R.BDE_HEAD) or (user.role == R.BDE and adm.bde_id == user.id)),
        "can_edit_invoice": user.role in (R.FOUNDER, R.MANAGER, R.FINANCE), "privileged": privileged,
        "reported_initial": adm.payments.filter(is_initial=True, status="REPORTED").exists(),
        "last_comment": ApprovalRecord.objects.filter(object_type="admission", object_id=adm.pk).exclude(action="SUBMIT").order_by("-created_at").first(),
    }
    return render(request, "admissions/detail.html", ctx)


@role_required(R.MANAGER, R.FOUNDER)
@require_POST
def admission_decide(request, pk):
    adm = _own_admission_or_404(request, pk)
    decision = request.POST.get("decision", "").upper()
    comment = request.POST.get("comment", "")
    try:
        if request.user.role == R.MANAGER:
            services.manager_decision(adm.pk, request.user, decision, comment)
        else:
            services.founder_decision(adm.pk, request.user, decision, comment, discount_ok=bool(request.POST.get("discount_ok")),
                                      confirm_received=bool(request.POST.get("confirm_received")))
        messages.success(request, {"APPROVE": "Approved.", "REJECT": "Rejected.", "CORRECTION": "Returned to the BDE for correction."}.get(decision, "Done."))
    except WorkflowError as exc:
        messages.error(request, str(exc))
        return redirect("admissions:detail", pk=pk)
    return redirect("admissions:manager_queue" if request.user.role == R.MANAGER else "admissions:founder_center")


@role_required(*R.ADMISSION_CREATORS)
@require_POST
def admission_cancel(request, pk):
    adm = _own_admission_or_404(request, pk)
    try:
        services.cancel_admission(adm.pk, request.user, request.POST.get("reason", ""))
        messages.success(request, "Admission cancelled.")
    except WorkflowError as exc:
        messages.error(request, str(exc))
    return redirect("admissions:detail", pk=pk)


# ----------------------------------------------------------------- queues
@role_required(R.MANAGER)
def manager_queue(request):
    qs = Admission.objects.filter(status=Admission.MANAGER_REVIEW).select_related("student", "bde").order_by("submitted_at")
    return render_table(
        request, title="Manager Approval Queue", subtitle="Review the evidence, then approve, reject (reason required) or request correction.",
        columns=["Student", "Course", "BDE", "Final fee", "Claimed received", "Method / reference", "Submitted", ""], qs=qs,
        row=lambda a: [cell(f"{a.student.student_id} {a.student.full_name}"), cell(a.course_name), cell(str(a.bde)), money_cell(a.final_fee), money_cell(a.initial_amount),
                       cell(f"{a.get_payment_method_display() or '-'} {a.payment_reference}"), cell(f"{timezone.localtime(a.submitted_at):%d %b %I:%M %p}" if a.submitted_at else ""),
                       cell("Review", f"/admissions/{a.pk}/")], empty="No admissions are waiting for your review.")


@role_required(R.FOUNDER)
def founder_center(request):
    from finance.models import Expense, Payment, Refund
    from invoices.models import Invoice

    org = __import__("core.models", fromlist=["OrganizationSettings"]).OrganizationSettings.load()
    exp = Expense.objects.filter(status=Expense.MANAGER_APPROVED)
    if not org.expense_manager_required:
        exp = Expense.objects.filter(status__in=[Expense.MANAGER_APPROVED, Expense.SUBMITTED])
    ctx = {
        "title": "Founder Approval Center",
        "admissions": Admission.objects.filter(status=Admission.FOUNDER_PENDING).select_related("student", "bde", "manager_reviewer").order_by("submitted_at"),
        "payments": Payment.objects.filter(status=Payment.REPORTED).select_related("admission__student", "reported_by").order_by("reported_at"),
        "expenses": exp.select_related("category", "submitted_by"),
        "refunds": Refund.objects.filter(status=Refund.REQUESTED).select_related("admission__student", "requested_by"),
        "corrections": Invoice.objects.filter(correction_requested=True, status=Invoice.ISSUED).select_related("admission__student"),
    }
    return render(request, "admissions/founder_center.html", ctx)


# ----------------------------------------------------------------- courses
@role_required(*R.COURSE_VIEWERS)
def course_list(request):
    can = request.user.role in (R.FOUNDER, R.MANAGER)  # everyone else who can open this page (Finance, BDE Lead, HR) is view-only
    return render_table(
        request, title="Courses & Fees", qs=Course.objects.all(), actions=[action("New course", "/admissions/courses/new/", "btn-primary", "plus-circle")] if can else [],
        columns=["Course ID", "Name", "Category", "Standard fee", "Duration (days)", "Status", ""],
        row=lambda c: [cell(c.code), cell(c.name), cell(c.category), money_cell(c.standard_fee), cell(c.duration_days),
                       cell("Active" if c.is_active else "Inactive", badge="ACTIVE" if c.is_active else "CANCELLED"),
                       cell("Edit", f"/admissions/courses/{c.pk}/") if can else cell("")],
        subtitle="Fee changes never alter existing admissions - each admission stores its own agreed fee.")


@role_required(R.FOUNDER, R.MANAGER)
def course_form(request, pk=None):
    course = get_object_or_404(Course, pk=pk) if pk else None
    before = {"fee": str(course.standard_fee), "active": course.is_active, "name": course.name} if course else None
    form = CourseForm(request.POST or None, instance=course)
    if request.method == "POST" and form.is_valid():
        c = form.save()
        log_audit("COURSE_SAVED" if course else "COURSE_CREATED", request=request, obj=c, previous=before, new={"fee": str(c.standard_fee), "active": c.is_active, "name": c.name})
        messages.success(request, "Course saved.")
        return redirect("admissions:course_list")
    return form_page(request, form, title="Edit course" if course else "New course", breadcrumbs=[("Courses", "/admissions/courses/")], cancel_url="/admissions/courses/")