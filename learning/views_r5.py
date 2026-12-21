"""Round 5 learning screens: validation tests (trainer + student), project submission / review, student leave."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Avg, Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from admissions.models import Student
from core import roles as R
from core.audit import log_audit
from core.permissions import role_required
from core.viewkit import FilterForm, action, cell, form_page, render_table
from . import r5_services as svc
from .forms import ProjectForm, ReviewForm, StudentLeaveForm, ValidationTestForm
from .models import (Batch, BatchStudent, ProjectReview, ProjectSubmission, ScoreRevision, StudentLeave, StudentProject, ValidationScore, ValidationTest)

trainers_only = role_required(*R.TRAINER_ROLES)
monitor_roles = (R.FOUNDER, R.MANAGER, R.HR)
learning_viewers = role_required(*R.TRAINER_ROLES, *monitor_roles)
student_only = role_required(R.STUDENT)
any_learning = role_required(*R.TRAINER_ROLES, *monitor_roles, R.STUDENT)

PROJECT_BADGE = {"SUBMITTED": "SUBMITTED", "CHANGES_REQUESTED": "REVISION", "REJECTED": "REJECTED", "APPROVED": "APPROVED", "COMPLETED": "COMPLETED"}
LEAVE_BADGE = {"PENDING": "SUBMITTED", "APPROVED": "APPROVED", "REJECTED": "REJECTED", "CANCELLED": "CANCELLED"}


def _my_student(request):
    st = getattr(request.user, "student_profile", None)
    if st is None:
        raise PermissionDenied
    return st


def _trainer_student_ids(user):
    """Students a trainer is responsible for (Trainers Lead: all)."""
    qs = BatchStudent.objects.filter(is_active=True)
    return None if user.role == R.TRAINER_LEAD else set(qs.filter(batch__trainer=user).values_list("student_id", flat=True))


# ==================================================================================== validation tests (trainer)
@learning_viewers
def test_list(request):
    qs = ValidationTest.objects.select_related("trainer", "batch").annotate(n=Count("scores"), graded=Count("scores", filter=Q(scores__status__in=("GRADED", "ABSENT")))).order_by("-test_date", "-id")
    if request.user.role == R.TRAINER:
        qs = qs.filter(trainer=request.user)
    f = FilterForm.build(request.GET, {"q": forms.CharField(required=False, label="Search title"), "published": forms.ChoiceField(required=False, label="Results", choices=[("", "All"), ("1", "Published"), ("0", "Not published")])})
    if f.is_valid():
        if f.cleaned_data["q"]:
            qs = qs.filter(title__icontains=f.cleaned_data["q"])
        if f.cleaned_data["published"]:
            qs = qs.filter(results_published=f.cleaned_data["published"] == "1")
    can_create = request.user.role in R.TRAINER_ROLES
    return render_table(request, title="Validation tests", columns=["Test", "Date", "Batch", "Trainer", "Marked", "Total marks", "Results"], qs=qs, filter_form=f,
                        row=lambda t: [cell(t.title, f"/learn/tests/{t.pk}/"), cell(f"{t.test_date:%d %b %Y}"), cell(t.batch.name if t.batch else "Individual"), cell(str(t.trainer)), cell(f"{t.graded}/{t.n}"), cell(f"{t.total_marks:g}"),
                                       cell("Published" if t.results_published else "Not published", badge="PUBLISHED" if t.results_published else "DRAFT")],
                        actions=[action("New validation test", "/learn/tests/new/", "btn-primary", "plus-circle")] if can_create else [],
                        subtitle="Trainers can run several tests every week for a batch or for individual students. Results are visible to students only after you publish them.", empty="No validation test yet.")


@trainers_only
def test_new(request):
    form = ValidationTestForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            t = svc.create_test(request.user, title=d["title"], total_marks=d["total_marks"], test_date=d["test_date"], description=d["description"], instructions=d["instructions"], batch=d["batch"], students=d["students"])
        except svc.LearningError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, "Test created and assigned. Students have been notified.")
            return redirect("learning:test_detail", pk=t.pk)
    return form_page(request, form, title="New validation test", submit="Create and assign", breadcrumbs=[("Validation tests", "/learn/tests/")], cancel_url="/learn/tests/")


def _test_or_404(request, pk):
    t = get_object_or_404(ValidationTest.objects.select_related("trainer", "batch"), pk=pk)
    if request.user.role == R.TRAINER and t.trainer_id != request.user.pk:
        raise PermissionDenied
    return t


@learning_viewers
def test_detail(request, pk):
    t = _test_or_404(request, pk)
    scores = list(t.scores.select_related("student").prefetch_related("revisions__changed_by"))
    return render(request, "learning/test_detail.html", {"test": t, "scores": scores, "can_edit": svc.can_edit_test(request.user, t), "title": t.title, "breadcrumbs": [("Validation tests", "/learn/tests/")],
                                                        "statuses": ValidationScore.STATUSES})


@learning_viewers
@require_POST
def test_save_marks(request, pk):
    t = _test_or_404(request, pk)
    if not svc.can_edit_test(request.user, t):
        raise PermissionDenied
    saved, errors = 0, []
    for s in t.scores.select_related("student"):
        status = request.POST.get(f"status_{s.pk}")
        if status is None:
            continue
        raw = (request.POST.get(f"marks_{s.pk}") or "").strip()
        try:
            marks = Decimal(raw) if raw else None
        except InvalidOperation:
            errors.append(f"{s.student.full_name}: marks must be a number.")
            continue
        if status == ValidationScore.ASSIGNED and marks is not None:
            status = ValidationScore.GRADED  # typing marks marks it graded
        before = (s.marks, s.status, s.feedback)
        try:
            svc.record_score(s, request.user, status=status, marks=marks, feedback=request.POST.get(f"feedback_{s.pk}", ""))
        except svc.LearningError as e:
            errors.append(f"{s.student.full_name}: {e}")
            continue
        saved += (s.marks, s.status, s.feedback) != before
    if errors:
        messages.error(request, " ".join(errors))
    messages.success(request, f"{saved} row(s) saved.") if saved else messages.info(request, "Nothing changed.")
    return redirect("learning:test_detail", pk=pk)


@learning_viewers
@require_POST
def test_publish(request, pk):
    t = _test_or_404(request, pk)
    try:
        svc.publish_results(t, request.user)
        messages.success(request, "Results published. Students can now see their marks and your feedback.")
    except svc.LearningError as e:
        messages.error(request, str(e))
    return redirect("learning:test_detail", pk=pk)


# ==================================================================================== validation history (student)
@student_only
def my_validations(request):
    st = _my_student(request)
    scores = list(ValidationScore.objects.filter(student=st).select_related("test", "test__trainer", "test__batch").order_by("-test__test_date", "-id"))
    shown, pending = [], 0
    for s in scores:
        if s.test.results_published:
            shown.append(s)
        else:
            pending += 1
    graded = [s for s in shown if s.status == ValidationScore.GRADED and s.percent is not None]
    summary = {"count": len(graded), "avg": round(sum(s.percent for s in graded) / len(graded), 1) if graded else None, "best": max((s.percent for s in graded), default=None),
               "latest": graded[0].percent if graded else None, "pending": pending}
    trend = [{"label": f"{s.test.test_date:%d %b}", "pct": s.percent} for s in reversed(graded[:12])]
    return render(request, "learning/my_validations.html", {"title": "My validation tests", "scores": shown, "summary": summary, "trend": trend})


# ==================================================================================== projects
def _project_scope(user):
    qs = StudentProject.objects.select_related("student", "trainer", "batch")
    if user.role == R.STUDENT:
        return qs.filter(student__user=user)
    if user.role in monitor_roles or user.role == R.TRAINER_LEAD:
        return qs
    if user.role == R.TRAINER:
        ids = _trainer_student_ids(user)
        return qs.filter(Q(trainer=user) | Q(student_id__in=ids))
    return qs.none()


@any_learning
def project_list(request):
    qs = _project_scope(request.user)
    f = FilterForm.build(request.GET, {"q": forms.CharField(required=False, label="Search title / student"), "status": forms.ChoiceField(required=False, choices=[("", "All statuses")] + StudentProject.STATUSES)})
    if f.is_valid():
        if f.cleaned_data["q"]:
            qs = qs.filter(Q(title__icontains=f.cleaned_data["q"]) | Q(student__full_name__icontains=f.cleaned_data["q"]))
        if f.cleaned_data["status"]:
            qs = qs.filter(status=f.cleaned_data["status"])
    student = request.user.role == R.STUDENT
    return render_table(request, title="My projects" if student else "Student projects", columns=(["Project", "Version", "Submitted", "Status"] if student else ["Project", "Student", "Batch", "Version", "Submitted", "Status"]), qs=qs, filter_form=f,
                        row=(lambda p: [cell(p.title, f"/learn/projects/{p.pk}/"), cell(f"v{p.version}"), cell(f"{timezone.localtime(p.submitted_at):%d %b %Y}"), cell(p.get_status_display(), badge=PROJECT_BADGE[p.status])]) if student else
                        (lambda p: [cell(p.title, f"/learn/projects/{p.pk}/"), cell(p.student.full_name), cell(p.batch.name if p.batch else "-"), cell(f"v{p.version}"), cell(f"{timezone.localtime(p.submitted_at):%d %b %Y}"),
                                    cell(p.get_status_display(), badge=PROJECT_BADGE[p.status])]),
                        actions=[action("Submit a project", "/learn/projects/new/", "btn-primary", "upload")] if student else [],
                        subtitle="Only your trainer can approve a project and mark it completed." if student else "Review submissions, request changes, approve or reject. Only trainers mark a project completed.",
                        empty="No project submitted yet.")


@student_only
def project_new(request):
    st = _my_student(request)
    form = ProjectForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        recent = StudentProject.objects.filter(student=st, title__iexact=d["title"], submitted_at__gte=timezone.now() - timedelta(minutes=2)).exists()
        if recent:  # double-click / refresh protection
            messages.info(request, "This project was just submitted.")
            return redirect("learning:project_list")
        p = svc.submit_project(st, title=d["title"], description=d["description"], notes=d["notes"], upload=d["attachment"])
        messages.success(request, "Project submitted. Your trainer has been notified.")
        return redirect("learning:project_detail", pk=p.pk)
    return form_page(request, form, title="Submit a project", submit="Submit project", multipart=True, breadcrumbs=[("My projects", "/learn/projects/")], cancel_url="/learn/projects/",
                     help_text="The submission date is recorded automatically. Your trainer reviews it; you cannot mark a project completed yourself.")


def _project_or_403(request, pk):
    p = get_object_or_404(_project_scope(request.user), pk=pk)
    return p


@any_learning
def project_detail(request, pk):
    p = _project_or_403(request, pk)
    is_trainer = svc.is_trainer_of(request.user, p.student)
    is_owner = p.student.user_id == request.user.pk
    return render(request, "learning/project_detail.html", {
        "p": p, "subs": p.submissions.all(), "reviews": p.reviews.select_related("reviewer"), "is_trainer": is_trainer, "is_owner": is_owner,
        "review_form": ReviewForm() if is_trainer else None, "resubmit_form": ProjectForm(with_title=False) if (is_owner and p.status == StudentProject.CHANGES) else None,
        "title": p.title, "breadcrumbs": [("Projects", "/learn/projects/")]})


@trainers_only
@require_POST
def project_review(request, pk):
    p = _project_or_403(request, pk)
    act = {"approve": ProjectReview.APPROVE, "changes": ProjectReview.CHANGES, "reject": ProjectReview.REJECT, "complete": ProjectReview.COMPLETE, "comment": ProjectReview.COMMENT}.get(request.POST.get("action"))
    if not act:
        raise PermissionDenied
    try:
        svc.review_project(p, request.user, act, request.POST.get("comment", ""))
        messages.success(request, "Saved. The student has been notified.")
    except svc.LearningError as e:
        messages.error(request, str(e))
    return redirect("learning:project_detail", pk=pk)


@student_only
@require_POST
def project_resubmit(request, pk):
    p = _project_or_403(request, pk)
    if p.student.user_id != request.user.pk:
        raise PermissionDenied
    form = ProjectForm(request.POST, request.FILES, with_title=False)
    if form.is_valid():
        try:
            svc.resubmit_project(p, description=form.cleaned_data["description"], notes=form.cleaned_data["notes"], upload=form.cleaned_data["attachment"])
            messages.success(request, "Resubmitted for review.")
        except svc.LearningError as e:
            messages.error(request, str(e))
    else:
        messages.error(request, "; ".join(str(e) for errs in form.errors.values() for e in errs))
    return redirect("learning:project_detail", pk=pk)


@any_learning
def project_file(request, pk, version):
    p = _project_or_403(request, pk)
    sub = get_object_or_404(ProjectSubmission, project=p, version=version)
    if not sub.file:
        raise Http404
    log_audit("PROJECT_FILE_ACCESSED", request=request, obj=p, comment=f"v{version}")
    resp = FileResponse(sub.file.open("rb"), content_type=sub.content_type or "application/octet-stream", as_attachment=True, filename=sub.original_name or f"project-{p.pk}-v{version}")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


# ==================================================================================== student leave / permission
def _leave_scope(user):
    qs = StudentLeave.objects.select_related("student", "trainer", "decided_by")
    if user.role == R.STUDENT:
        return qs.filter(student__user=user)
    if user.role in monitor_roles or user.role == R.TRAINER_LEAD:
        return qs
    if user.role == R.TRAINER:
        return qs.filter(Q(trainer=user) | Q(student_id__in=_trainer_student_ids(user)))
    return qs.none()


@any_learning
def leave_list(request):
    qs = _leave_scope(request.user)
    f = FilterForm.build(request.GET, {"status": forms.ChoiceField(required=False, choices=[("", "All statuses")] + StudentLeave.STATUSES), "q": forms.CharField(required=False, label="Student")})
    if f.is_valid():
        if f.cleaned_data["status"]:
            qs = qs.filter(status=f.cleaned_data["status"])
        if f.cleaned_data["q"] and request.user.role != R.STUDENT:
            qs = qs.filter(student__full_name__icontains=f.cleaned_data["q"])
    student = request.user.role == R.STUDENT
    cols = ["Type", "Dates", "Reason", "Status", "Trainer remarks"] if student else ["Student", "Type", "Dates", "Reason", "Status", "Decided by"]
    row = ((lambda r: [cell(r.get_kind_display(), f"/learn/leave/{r.pk}/"), cell(r.summary()), cell(r.reason[:50]), cell(r.get_status_display(), badge=LEAVE_BADGE[r.status]), cell(r.remarks[:60] or "-")]) if student else
           (lambda r: [cell(r.student.full_name, f"/learn/leave/{r.pk}/"), cell(r.get_kind_display()), cell(r.summary()), cell(r.reason[:50]), cell(r.get_status_display(), badge=LEAVE_BADGE[r.status]), cell(str(r.decided_by) if r.decided_by else "-")]))
    sub = ("Your request goes to your assigned trainer. HR is informed but does not need to approve." if student else
           ("Requests from your students. You decide; HR only monitors." if request.user.role in R.TRAINER_ROLES else "Monitoring view - decisions are made by the student's trainer."))
    return render_table(request, title="My leave & permission" if student else "Student leave & permission", columns=cols, qs=qs, row=row, filter_form=f, subtitle=sub,
                        actions=[action("Apply for leave / permission", "/learn/leave/new/", "btn-primary", "calendar2-x")] if student else [], empty="No request yet.")


@student_only
def leave_new(request):
    st = _my_student(request)
    form = StudentLeaveForm(request.POST or None, request.FILES or None, student=st)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        r = svc.apply_leave(st, kind=d["kind"], from_date=d["from_date"], to_date=d["to_date"], reason=d["reason"], start_time=d.get("start_time"), end_time=d.get("end_time"), proof=d.get("proof"))
        messages.success(request, "Request sent to your trainer.")
        return redirect("learning:leave_detail", pk=r.pk)
    return form_page(request, form, title="Apply for leave / permission", submit="Send request", multipart=True, breadcrumbs=[("My requests", "/learn/leave/")], cancel_url="/learn/leave/",
                     help_text="Student → your trainer → approved / rejected. HR is notified for monitoring only.")


@any_learning
def leave_detail(request, pk):
    r = get_object_or_404(_leave_scope(request.user), pk=pk)
    return render(request, "learning/leave_detail.html", {"r": r, "can_decide": r.status == StudentLeave.PENDING and svc.is_trainer_of(request.user, r.student), "can_cancel": r.status == StudentLeave.PENDING and r.student.user_id == request.user.pk,
                                                         "title": "Leave request", "breadcrumbs": [("Requests", "/learn/leave/")]})


@trainers_only
@require_POST
def leave_decide(request, pk):
    r = get_object_or_404(_leave_scope(request.user), pk=pk)
    decision = {"APPROVE": "APPROVE", "REJECT": "REJECT"}.get(request.POST.get("decision"))
    if not decision:
        raise PermissionDenied
    try:
        svc.decide_leave(r.pk, request.user, decision, request.POST.get("comment", ""))
        messages.success(request, "Approved." if decision == "APPROVE" else "Rejected.")
    except svc.LearningError as e:
        messages.error(request, str(e))
    return redirect("learning:leave_detail", pk=pk)


@student_only
@require_POST
def leave_cancel(request, pk):
    st = _my_student(request)
    try:
        svc.cancel_leave(pk, st)
        messages.success(request, "Request cancelled.")
    except (svc.LearningError, StudentLeave.DoesNotExist) as e:
        messages.error(request, str(e) if isinstance(e, svc.LearningError) else "Not found.")
    return redirect("learning:leave_list")


@any_learning
def leave_file(request, pk):
    r = get_object_or_404(_leave_scope(request.user), pk=pk)
    if not r.proof:
        raise Http404
    log_audit("STUDENT_LEAVE_PROOF_ACCESSED", request=request, obj=r)
    name = r.proof.name.lower()
    ctype = "application/pdf" if name.endswith(".pdf") else "image/png" if name.endswith(".png") else "image/jpeg"
    resp = FileResponse(r.proof.open("rb"), content_type=ctype)
    resp["Content-Disposition"] = f'inline; filename="leave-proof-{r.pk}{name[name.rfind("."):]}"'
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp
