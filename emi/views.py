from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from admissions.models import Admission
from core import roles as R
from core.permissions import role_required, scope_admissions
from core.utils import D, today
from core.viewkit import FilterForm, action, cell, money_cell, render_table

from . import services
from .models import EMIInstallment, EMIPlan, ReminderLog

ROLES = (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD, R.BDE)
EDIT_ROLES = (R.FOUNDER, R.FINANCE)


def _plans(user):
    return EMIPlan.objects.filter(admission__in=scope_admissions(user, Admission.objects.all())).select_related("admission__student", "admission__bde")


def _insts(user):
    return EMIInstallment.objects.filter(plan__admission__in=scope_admissions(user, Admission.objects.all())).select_related("plan__admission__student", "plan__admission__bde")


@role_required(*ROLES)
def plan_list(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Student name, ID"})),
        "status": forms.ChoiceField(required=False, choices=[("", "Any plan status")] + EMIPlan.STATUSES),
    })
    qs = _plans(request.user)
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(admission__student__full_name__icontains=cd["q"]) | Q(admission__student__student_id__icontains=cd["q"]))
        qs = qs.filter(status=cd["status"]) if cd["status"] else qs
    return render_table(
        request, title="EMI Plans", filter_form=f, qs=qs,
        columns=["Plan", "Student", "Course", "Total fee", "Initial", "EMI total", "Installments", "Paid (verified)", "Outstanding", "Final due", "Status"],
        row=lambda p: [cell(p.plan_code, f"/emi/plans/{p.pk}/"), cell(f"{p.admission.student.student_id} {p.admission.student.full_name}"), cell(p.admission.course_name),
                       money_cell(p.total_fee), money_cell(p.initial_payment), money_cell(p.total_emi_amount), cell(p.installments_count), money_cell(p.total_paid()),
                       money_cell(p.total_outstanding()), cell(f"{p.final_due_date:%d %b %Y}"), cell(p.get_status_display(), badge=p.status)],
        empty="No EMI plans yet. A plan is created when the Founder approves an admission with EMI.")


@role_required(*ROLES)
def plan_detail(request, pk):
    plan = get_object_or_404(_plans(request.user), pk=pk)
    insts = list(plan.installments.all())
    for i in insts:
        i.refresh()
    ctx = {"plan": plan, "adm": plan.admission, "title": f"{plan.plan_code} - {plan.admission.student.full_name}", "installments": insts,
           "can_edit": request.user.role in EDIT_ROLES and plan.status == EMIPlan.ACTIVE, "paid": plan.total_paid(), "outstanding": plan.total_outstanding()}
    return render(request, "emi/plan_detail.html", ctx)


@role_required(*EDIT_ROLES)
def plan_edit(request, pk):
    plan = get_object_or_404(EMIPlan, pk=pk, status=EMIPlan.ACTIVE)
    insts = list(plan.installments.all())
    error = None
    if request.method == "POST":
        try:
            rows = []
            for i in insts:
                due = forms.DateField().clean(request.POST.get(f"due_{i.pk}"))
                amt = D(request.POST.get(f"amt_{i.pk}"))
                rows.append((i, due, amt))
            services.update_schedule(plan, request.user, rows)
            messages.success(request, "EMI schedule updated and audit-logged.")
            return redirect("emi:plan_detail", pk=pk)
        except (forms.ValidationError, InvalidOperation, services.EMIError) as exc:
            error = exc.messages[0] if hasattr(exc, "messages") else str(exc)
    return render(request, "emi/plan_edit.html", {"plan": plan, "installments": insts, "error": error, "title": f"Edit schedule - {plan.plan_code}"})


@role_required(*ROLES)
def installment_detail(request, pk):
    inst = get_object_or_404(_insts(request.user), pk=pk)
    inst.refresh()
    adm = inst.plan.admission
    user = request.user
    can_report = adm.status == Admission.APPROVED and inst.outstanding > 0 and inst.plan.status == EMIPlan.ACTIVE
    ctx = {"inst": inst, "plan": inst.plan, "adm": adm, "title": f"Installment #{inst.number} - {adm.student.full_name}",
           "payments": inst.payments.select_related("reported_by", "verified_by"), "reminders": inst.reminders.all(), "can_report": can_report,
           "can_verify": user.role in (R.FOUNDER, R.FINANCE)}
    return render(request, "emi/installment_detail.html", ctx)


@role_required(*ROLES)
def installment_report(request, pk):
    from finance.views import _report

    inst = get_object_or_404(_insts(request.user), pk=pk)
    adm = inst.plan.admission
    if adm.status != Admission.APPROVED or inst.outstanding <= 0:
        raise PermissionDenied
    return _report(request, adm, installment=inst)


def _inst_table(request, qs, title, subtitle, empty, order="due_date"):
    f = FilterForm.build(request.GET, {"q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Student name or ID"}))})
    if f.is_valid() and f.cleaned_data["q"]:
        q = f.cleaned_data["q"]
        qs = qs.filter(Q(plan__admission__student__full_name__icontains=q) | Q(plan__admission__student__student_id__icontains=q))
    qs = qs.order_by(order)
    total = sum((i.outstanding for i in qs), Decimal("0.00"))
    t = today()
    return render_table(
        request, title=title, subtitle=subtitle, filter_form=f, qs=qs, empty=empty,
        columns=["Student", "Course", "BDE", "Installment", "Due date", "Days", "Amount due", "Paid", "Outstanding", "Status", ""],
        row=lambda i: [cell(f"{i.plan.admission.student.student_id} {i.plan.admission.student.full_name}"), cell(i.plan.admission.course_name), cell(str(i.plan.admission.bde)),
                       cell(f"#{i.number} of {i.plan.installments_count}"), cell(f"{i.due_date:%d %b %Y}"),
                       cell(f"{(i.due_date - t).days:+d}d"), money_cell(i.amount_due), money_cell(i.amount_paid), money_cell(i.outstanding),
                       cell(i.get_status_display(), badge=i.status), cell("Open", f"/emi/installments/{i.pk}/")],
        totals=[("Outstanding in this list", f"Rs. {total}")])


@role_required(*ROLES)
def upcoming(request):
    t = today()
    qs = _insts(request.user).filter(plan__status="ACTIVE", due_date__gte=t, due_date__lte=t + timedelta(days=30)).exclude(status=EMIInstallment.PAID)
    return _inst_table(request, qs, "Upcoming EMI (next 30 days)", "Includes installments due today. Reminders go out automatically at the configured timings.",
                       "Nothing falls due in the next 30 days.")


@role_required(*ROLES)
def overdue(request):
    qs = _insts(request.user).filter(plan__status="ACTIVE", due_date__lt=today()).exclude(status=EMIInstallment.PAID)
    return _inst_table(request, qs, "Overdue EMI", "Past the due date with a verified balance still unpaid.", "No overdue installments.", order="due_date")


@role_required(R.FOUNDER, R.MANAGER, R.FINANCE)
def reminders(request):
    f = FilterForm.build(request.GET, {"outcome": forms.ChoiceField(required=False, choices=[("", "All outcomes"), ("SENT", "Sent"), ("SUPPRESSED", "Suppressed"), ("FAILED", "Failed")])})
    qs = ReminderLog.objects.select_related("installment__plan__admission__student")
    if f.is_valid() and f.cleaned_data["outcome"]:
        qs = qs.filter(outcome=f.cleaned_data["outcome"])
    return render_table(
        request, title="EMI Reminder History", subtitle="Every reminder, and every suppression (e.g. after a verified payment), is recorded here. One reminder per installment per timing - never duplicated.",
        filter_form=f, qs=qs, per_page=40, columns=["When", "Student", "Installment", "Timing", "Outcome", "Outstanding", "Detail"],
        row=lambda r: [cell(f"{timezone.localtime(r.created_at):%d %b %Y %I:%M %p}"), cell(f"{r.installment.plan.admission.student.student_id} {r.installment.plan.admission.student.full_name}"),
                       cell(f"#{r.installment.number}", f"/emi/installments/{r.installment_id}/"), cell(r.reminder_key), cell(r.get_outcome_display(), badge=r.outcome),
                       money_cell(r.amount_outstanding), cell(r.detail)])