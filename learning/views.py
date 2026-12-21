import calendar
from datetime import date

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from admissions.models import Course
from core import roles as R
from core import changes
from core.audit import log_audit
from core.permissions import role_required
from core.utils import today
from core.viewkit import action, cell, form_page, render_table
from . import services
from .forms import AddStudentForm, BatchForm, ClassLogForm, TopicForm
from .models import Batch, BatchStudent, ClassLog, StudentAttendance, SyllabusTopic, TopicProgress

staff_learning = role_required(*R.LEARNING_STAFF)
student_only = role_required(R.STUDENT, founder_bypass=False)  # the student portal needs a real student profile
BATCH_EDITORS = R.LEARNING_EDITORS


def _scoped_batches(user):
    qs = Batch.objects.select_related("course", "trainer")
    return qs.filter(trainer=user) if user.role == R.TRAINER else qs  # trainers see their own batches; the Trainers Lead, HR, Manager and Founder see all


def _batch_or_404(request, pk):
    return get_object_or_404(_scoped_batches(request.user), pk=pk)


# ================================================================== staff: batches
@staff_learning
def batch_list(request):
    qs = _scoped_batches(request.user)
    editor = request.user.role in BATCH_EDITORS

    def row(b):
        return [cell(b.name, f"/learn/batches/{b.pk}/"), cell(b.course.name), cell(str(b.trainer) if b.trainer else "-"), cell(b.members.filter(is_active=True).count()),
                cell(f"{b.start_date:%d %b %Y}"), cell("Active" if b.is_active else "Closed", badge="ACTIVE" if b.is_active else "CANCELLED"),
                cell("Take attendance", f"/learn/batches/{b.pk}/attendance/")]

    return render_table(request, title="Batches", columns=["Batch", "Course", "Trainer", "Students", "Started", "Status", ""], qs=qs, row=row,
                        actions=[action("New batch", "/learn/batches/new/", "btn-primary", "plus-circle")] if editor else [],
                        subtitle="Student attendance and syllabus coverage are tracked per batch." + (" You see only your own batches." if request.user.role == R.TRAINER else ""))


@role_required(*BATCH_EDITORS)
def batch_form(request, pk=None):
    batch = get_object_or_404(Batch, pk=pk) if pk else None
    form = BatchForm(request.POST or None, instance=batch)
    if request.method == "POST" and form.is_valid():
        if changes.needs_approval(request.user):  # a Manager's change waits for the Founder
            changes.propose_form(request, "batch", form, instance=batch, title=f"{'Edit' if batch else 'Create'} batch: {form.cleaned_data['name']}")
            messages.info(request, "Sent to the Founder for approval. It goes live once approved (see Change approvals).")
            return redirect("learning:batch_list")
        b = form.save()
        log_audit("BATCH_SAVED", request=request, obj=b, new={"name": b.name, "trainer": b.trainer_id})
        messages.success(request, "Batch saved.")
        return redirect("learning:batch_detail", pk=b.pk)
    return form_page(request, form, title="Edit batch" if batch else "New batch", breadcrumbs=[("Batches", "/learn/batches/")], cancel_url="/learn/batches/")


@staff_learning
def batch_detail(request, pk):
    batch = _batch_or_404(request, pk)
    members = list(batch.members.select_related("student", "student__user").filter(is_active=True))
    for m in members:
        m.stats = services.attendance_stats(m.student, batch)
    syl = services.syllabus_status(batch)
    add_form = AddStudentForm(batch=batch) if request.user.role in BATCH_EDITORS else None
    return render(request, "learning/batch_detail.html", {"batch": batch, "members": members, "syl": syl, "add_form": add_form, "title": batch.name, "breadcrumbs": [("Batches", "/learn/batches/")],
                                                         "can_edit": request.user.role in BATCH_EDITORS, "can_make_login": request.user.role in R.USER_CREATORS,
                                                         "statuses": TopicProgress.STATUSES, "today": today(), "class_logs": batch.class_logs.all()[:8], "log_form": ClassLogForm()})


@staff_learning
@require_POST
def batch_classlog(request, pk):
    batch = _batch_or_404(request, pk)
    form = ClassLogForm(request.POST)
    if form.is_valid():
        log = form.save(commit=False)
        log.batch, log.created_by = batch, request.user
        log.save()
        log_audit("CLASS_LOG_ADDED", request=request, obj=batch, new={"title": log.title, "date": str(log.date)})
        messages.success(request, "Class note saved - students can see it in their portal.")
    else:
        messages.error(request, "; ".join(str(e) for errs in form.errors.values() for e in errs))
    return redirect("learning:batch_detail", pk=pk)


@role_required(*BATCH_EDITORS)
@require_POST
def batch_add_student(request, pk):
    batch = get_object_or_404(Batch, pk=pk)
    form = AddStudentForm(request.POST, batch=batch)
    if form.is_valid() and changes.needs_approval(request.user):
        st = form.cleaned_data["student"]
        changes.propose_custom(request, "batch_student_add", title=f"Add {st.full_name} to batch {batch.name}", summary=f"Add student {st.student_id} {st.full_name} to batch {batch.name}", data={"batch": batch.pk, "student": st.pk})
        messages.info(request, "Sent to the Founder for approval.")
        return redirect("learning:batch_detail", pk=pk)
    if form.is_valid():
        m, created = BatchStudent.objects.get_or_create(batch=batch, student=form.cleaned_data["student"], defaults={"is_active": True})
        log_audit("BATCH_STUDENT_ADDED", request=request, obj=batch, new={"student": m.student.student_id})
        messages.success(request, f"{m.student.full_name} added to {batch.name}.")
    else:
        messages.error(request, "Only students with an approved admission in this course can be added.")
    return redirect("learning:batch_detail", pk=pk)


@role_required(*BATCH_EDITORS)
@require_POST
def batch_remove_student(request, pk, student_pk):
    batch = get_object_or_404(Batch, pk=pk)
    m = get_object_or_404(BatchStudent, batch=batch, student_id=student_pk)
    if changes.needs_approval(request.user):
        changes.propose_custom(request, "batch_student_remove", title=f"Remove {m.student.full_name} from batch {batch.name}", summary=f"Remove student {m.student.student_id} from batch {batch.name}", data={"batch": batch.pk, "student": int(student_pk)})
        messages.info(request, "Sent to the Founder for approval.")
        return redirect("learning:batch_detail", pk=pk)
    m.is_active = False
    m.save(update_fields=["is_active"])
    log_audit("BATCH_STUDENT_REMOVED", request=request, obj=batch, new={"student": m.student.student_id})
    messages.success(request, "Student removed from the batch (past attendance is kept).")
    return redirect("learning:batch_detail", pk=pk)


@staff_learning
@require_POST
def topic_progress(request, pk, topic_pk):
    batch = _batch_or_404(request, pk)
    topic = get_object_or_404(SyllabusTopic, pk=topic_pk, course_id=batch.course_id)
    status = request.POST.get("status")
    if status not in dict(TopicProgress.STATUSES):
        raise PermissionDenied
    when = request.POST.get("covered_on") or ""
    try:
        covered = date.fromisoformat(when) if when else (today() if status == TopicProgress.COMPLETED else None)
    except ValueError:
        covered = today()
    p, _ = TopicProgress.objects.get_or_create(batch=batch, topic=topic)
    p.status, p.covered_on, p.updated_by = status, covered if status != TopicProgress.NOT_STARTED else None, request.user
    p.note = (request.POST.get("note") or "")[:200]
    p.save()
    log_audit("SYLLABUS_PROGRESS", request=request, obj=batch, new={"topic": topic.title, "status": status})
    messages.success(request, f"'{topic.title}' marked {p.get_status_display().lower()}.")
    return redirect("learning:batch_detail", pk=pk)


@staff_learning
def batch_attendance(request, pk):
    batch = _batch_or_404(request, pk)
    try:
        d = date.fromisoformat(request.GET.get("date") or request.POST.get("date") or "")
    except ValueError:
        d = today()
    members = list(batch.members.select_related("student").filter(is_active=True))
    existing = {a.student_id: a.status for a in StudentAttendance.objects.filter(batch=batch, date=d)}
    if request.method == "POST":
        if d > today():
            messages.error(request, "You cannot mark attendance for a future date.")
            return redirect(f"/learn/batches/{pk}/attendance/?date={d.isoformat()}")
        valid = dict(StudentAttendance.STATUSES)
        n = 0
        for m in members:
            st = request.POST.get(f"status_{m.student_id}")
            if st in valid:
                StudentAttendance.objects.update_or_create(batch=batch, student=m.student, date=d, defaults={"status": st, "marked_by": request.user})
                n += 1
        log_audit("STUDENT_ATTENDANCE_MARKED", request=request, obj=batch, new={"date": str(d), "students": n})
        messages.success(request, f"Attendance saved for {n} student(s) on {d:%d %b %Y}.")
        return redirect(f"/learn/batches/{pk}/attendance/?date={d.isoformat()}")
    for m in members:
        m.current = existing.get(m.student_id, "")
    return render(request, "learning/batch_attendance.html", {"batch": batch, "members": members, "date": d, "statuses": StudentAttendance.STATUSES, "title": f"Attendance - {batch.name}",
                                                             "breadcrumbs": [("Batches", "/learn/batches/"), (batch.name, f"/learn/batches/{batch.pk}/")], "today": today()})


# ================================================================== staff: syllabus
@staff_learning
def syllabus_courses(request):
    from django.db.models import Count

    qs = Course.objects.filter(is_active=True).annotate(n=Count("syllabus"))
    return render_table(request, title="Course syllabus", subtitle="Define the topics of each course once; every batch then tracks its own coverage.",
                        columns=["Course", "Topics", ""], qs=qs, row=lambda c: [cell(c.name, f"/learn/syllabus/{c.pk}/"), cell(c.n), cell("Manage topics", f"/learn/syllabus/{c.pk}/")])


@staff_learning
def syllabus_course(request, pk):
    course = get_object_or_404(Course, pk=pk)
    topics = course.syllabus.all()
    form = TopicForm(request.POST or None, initial={"order": (topics.last().order + 1) if topics.exists() else 1})
    if request.method == "POST" and form.is_valid():
        t = form.save(commit=False)
        t.course = course
        t.save()
        log_audit("SYLLABUS_TOPIC_ADDED", request=request, obj=t, new={"course": course.name, "title": t.title})
        messages.success(request, "Topic added.")
        return redirect("learning:syllabus_course", pk=pk)
    return render(request, "learning/syllabus_course.html", {"course": course, "topics": topics, "form": form, "title": f"Syllabus - {course.name}", "breadcrumbs": [("Course syllabus", "/learn/syllabus/")]})


@staff_learning
@require_POST
def syllabus_topic_delete(request, pk, topic_pk):
    t = get_object_or_404(SyllabusTopic, pk=topic_pk, course_id=pk)
    log_audit("SYLLABUS_TOPIC_DELETED", request=request, obj=t, previous={"title": t.title})
    t.delete()
    messages.success(request, "Topic removed.")
    return redirect("learning:syllabus_course", pk=pk)


# ================================================================== student portal (own data only)
def _me(request):
    st = getattr(request.user, "student_profile", None)
    if st is None:
        raise PermissionDenied
    return st


@student_only
def my_attendance(request):
    st = _me(request)
    try:
        y, m = (int(x) for x in (request.GET.get("month") or "").split("-"))
        if not (2000 <= y <= 2100 and 1 <= m <= 12):
            raise ValueError
    except ValueError:
        y, m = today().year, today().month
    start, end = date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    ny, nm = (y, m + 1) if m < 12 else (y + 1, 1)
    batches = []
    for e in services.student_enrollments(st):
        recs = {a.date: a.status for a in StudentAttendance.objects.filter(student=st, batch=e["batch"], date__gte=start, date__lte=end)}
        month_stats = services.attendance_stats(st, e["batch"], start, end)
        batches.append({**e, "records": sorted(recs.items()), "month": month_stats})
    return render(request, "learning/my_attendance.html", {"batches": batches, "month_label": f"{calendar.month_name[m]} {y}", "prev_month": f"{py}-{pm:02d}", "next_month": f"{ny}-{nm:02d}",
                                                          "title": "My attendance", "student": st})


@student_only
def my_syllabus(request):
    st = _me(request)
    return render(request, "learning/my_syllabus.html", {"enrollments": services.student_enrollments(st), "title": "My syllabus", "student": st})


# ================================================================== trainer hub
@role_required(*R.TRAINER_ROLES, R.FOUNDER, R.MANAGER, R.HR)
def trainer_hub(request):
    from .dashboards import trainer_ctx

    ctx = trainer_ctx(request)
    ctx.pop("template")
    ctx["title"] = "Trainer hub"
    return render(request, "learning/trainer_hub.html", ctx)