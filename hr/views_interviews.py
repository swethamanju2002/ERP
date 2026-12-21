"""Interview coordination (HR dashboard): candidates, interview schedule and where each one stands."""
from datetime import timedelta

from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import roles as R
from core.audit import log_audit
from core.notifications import notify
from core.permissions import role_required
from core.utils import paginate, today
from core.viewkit import form_page

from .forms import InterviewCandidateForm
from .models import InterviewCandidate as C

hr_viewers = role_required(*R.HR_VIEWERS)


def counts():
    got = dict(C.objects.values_list("status").annotate(n=Count("id")))
    return [{"code": code, "label": label, "n": got.get(code, 0)} for code, label in C.STATUSES]


def upcoming(limit=6):
    return C.objects.filter(status=C.SCHEDULED, interview_at__gte=timezone.now() - timedelta(hours=2)).select_related("interviewer").order_by("interview_at")[:limit]


def _tell_interviewer(c, actor, verb):
    if c.interviewer_id and c.interviewer_id != actor.pk and c.interview_at:
        notify(c.interviewer, f"Interview {verb}: {c.name}", f"{c.name} for {c.position} - {timezone.localtime(c.interview_at):%d %b %Y, %I:%M %p} ({c.get_mode_display()}).", kind="HR")


@hr_viewers
def interviews(request):
    qs = C.objects.select_related("interviewer")
    status = request.GET.get("status") or ""
    q = (request.GET.get("q") or "").strip()
    if status in dict(C.STATUSES):
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(phone__icontains=q) | Q(email__icontains=q) | Q(position__icontains=q))
    qs = qs.order_by("interview_at", "-created_at") if status == C.SCHEDULED else qs
    page = paginate(request, qs, 15)
    return render(request, "hr/interviews.html", {"title": "Interview coordination", "page_obj": page, "rows": list(page.object_list), "chips": counts(), "status": status, "q": q,
                                                  "statuses": C.STATUSES, "can_delete": request.user.role in R.HR_EDITORS, "total": C.objects.count(), "today": today()})


@hr_viewers
def interview_new(request):
    form = InterviewCandidateForm(request.POST or None, initial={"status": C.SCHEDULED if request.GET.get("scheduled") else C.PENDING})
    if request.method == "POST" and form.is_valid():
        c = form.save(commit=False)
        c.created_by, c.status_changed_by, c.status_changed_at = request.user, request.user, timezone.now()
        c.save()
        log_audit("INTERVIEW_ADDED", request=request, obj=c, new={"name": c.name, "status": c.status})
        _tell_interviewer(c, request.user, "scheduled")
        messages.success(request, f"{c.name} added.")
        return redirect("hr:interviews")
    return form_page(request, form, title="Add candidate", breadcrumbs=[("Interview coordination", "/hr/interviews/")], cancel_url="/hr/interviews/")


@hr_viewers
def interview_edit(request, pk):
    c = get_object_or_404(C, pk=pk)
    old = (c.status, c.interview_at, c.interviewer_id)
    form = InterviewCandidateForm(request.POST or None, instance=c)
    if request.method == "POST" and form.is_valid():
        c = form.save(commit=False)
        if c.status != old[0]:
            c.status_changed_by, c.status_changed_at = request.user, timezone.now()
        c.save()
        log_audit("INTERVIEW_UPDATED", request=request, obj=c, new={"status": c.status})
        if (c.interview_at, c.interviewer_id) != old[1:]:
            _tell_interviewer(c, request.user, "scheduled")
        messages.success(request, "Candidate updated.")
        return redirect("hr:interviews")
    return form_page(request, form, title=f"Edit {c.name}", breadcrumbs=[("Interview coordination", "/hr/interviews/")], cancel_url="/hr/interviews/")


@hr_viewers
@require_POST
def interview_status(request, pk):
    c = get_object_or_404(C, pk=pk)
    new = request.POST.get("status")
    if new not in dict(C.STATUSES):
        messages.error(request, "Choose a valid status.")
    elif new == C.SCHEDULED and not c.interview_at:
        messages.error(request, f"Set the interview date and time for {c.name} first (Edit), then mark as Scheduled.")
    else:
        old, c.status = c.status, new
        c.status_changed_by, c.status_changed_at = request.user, timezone.now()
        c.save(update_fields=["status", "status_changed_by", "status_changed_at", "updated_at"])
        log_audit("INTERVIEW_STATUS", request=request, obj=c, previous={"status": old}, new={"status": new})
        messages.success(request, f"{c.name}: {c.get_status_display()}.")
    return redirect(request.POST.get("next") if (request.POST.get("next") or "").startswith("/hr/interviews/") else "hr:interviews")


@role_required(*R.HR_EDITORS)
@require_POST
def interview_delete(request, pk):
    c = get_object_or_404(C, pk=pk)
    log_audit("INTERVIEW_DELETED", request=request, obj=c, previous={"name": c.name, "status": c.status})
    c.delete()
    messages.success(request, "Candidate removed.")
    return redirect("hr:interviews")