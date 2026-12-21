"""Round 5 learning workflows: validation tests, project review, student leave and the consecutive-absence monitor."""
import hashlib
import uuid
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit, record_approval
from core.emailing import queue_email, site_url
from core.notifications import notify
from core.utils import today
from hr import services as hr_services
from hr.models import Holiday, HRSettings
from .models import (AbsenceAlert, Batch, BatchStudent, ProjectReview, ProjectSubmission, ScoreRevision, StudentAttendance, StudentLeave, StudentProject, ValidationScore, ValidationTest)


class LearningError(Exception):
    pass


# ------------------------------------------------------------------------------------------------ who is whose trainer
def student_batches(student):
    return [m.batch for m in BatchStudent.objects.filter(student=student, is_active=True).select_related("batch", "batch__trainer", "batch__course")]


def assigned_trainers(student):
    return [b.trainer for b in student_batches(student) if b.trainer_id and b.trainer.is_active]


def is_trainer_of(user, student):
    """The student's own trainer(s) or a Trainers Lead. These people hold the final say on projects and leave."""
    if not user.is_active:
        return False
    if user.role == R.TRAINER_LEAD:
        return True
    return user.role == R.TRAINER and BatchStudent.objects.filter(student=student, is_active=True, batch__trainer=user).exists()


def can_view_student(user, student):
    """Read access: the student, their trainer(s), Trainers Lead, HR, Manager, Founder."""
    if student.user_id == user.pk:
        return True
    return user.role in (R.FOUNDER, R.MANAGER, R.HR) or is_trainer_of(user, student)


def _student_users(student):
    return [student.user] if student.user_id and student.user.is_active else []


def _student_email(student, subject, heading, lines, url="", label="Open in ERP"):
    """Students may have no login yet; email goes to the address on the student record either way."""
    if student.email:
        queue_email(to=student.email, subject=subject, heading=heading, lines=lines, action_url=site_url(url) if url else "", action_label=label if url else "",
                    email_type="STUDENT_NOTICE", related_type="Student", related_id=student.pk, related_label=student.full_name[:100], student_facing=True)


def notify_student(student, title, message, url="", kind="LEARNING", email=True):
    users = _student_users(student)
    notify(users, title, message, url=url, kind=kind)  # in-app
    if email:
        _student_email(student, title, title, [message], url)


# ------------------------------------------------------------------------------------------------ validation tests
@transaction.atomic
def create_test(trainer, *, title, total_marks, test_date, description="", instructions="", batch=None, students=()):
    if total_marks is None or Decimal(total_marks) <= 0:
        raise LearningError("Total marks must be greater than zero.")
    test = ValidationTest.objects.create(title=title, description=description, instructions=instructions, test_date=test_date, total_marks=total_marks, trainer=trainer, batch=batch)
    targets = {}
    if batch is not None:
        for m in BatchStudent.objects.filter(batch=batch, is_active=True).select_related("student", "student__user"):
            targets[m.student_id] = m.student
    for st in students:
        targets[st.pk] = st
    if not targets:
        raise LearningError("Choose a batch or at least one student.")
    ValidationScore.objects.bulk_create([ValidationScore(test=test, student=st, updated_by=trainer) for st in targets.values()])
    log_audit("VALIDATION_TEST_CREATED", actor=trainer, obj=test, new={"title": title, "students": len(targets)})
    transaction.on_commit(lambda: [notify_student(st, f"New validation test: {title}", f"Scheduled on {test_date:%d %b %Y}, {total_marks:g} marks.", url="/learn/validations/") for st in targets.values()])
    return test


def can_edit_test(user, test):
    return user.is_active and (user.role == R.TRAINER_LEAD or (user.role == R.TRAINER and test.trainer_id == user.pk) or user.role in (R.FOUNDER, R.MANAGER))


@transaction.atomic
def record_score(score, user, *, status, marks=None, feedback=""):
    """Enter / change one student's marks and feedback. Every change is stored in ScoreRevision; after publication the student is told about the correction."""
    test = score.test
    if not can_edit_test(user, test):
        raise LearningError("You cannot edit marks for this test.")
    if status not in dict(ValidationScore.STATUSES):
        raise LearningError("Unknown status.")
    if status == ValidationScore.GRADED:
        if marks is None:
            raise LearningError("Enter the marks.")
        if marks < 0 or marks > test.total_marks:
            raise LearningError(f"Marks must be between 0 and {test.total_marks:g}.")
    else:
        marks = None
    changed = (score.marks, score.status, (score.feedback or "").strip()) != (marks, status, (feedback or "").strip())
    old = (score.marks, score.status)
    if not changed:
        return score
    score.marks, score.status, score.feedback, score.updated_by, score.updated_at = marks, status, (feedback or "").strip(), user, timezone.now()
    score.save()
    ScoreRevision.objects.create(score=score, old_marks=old[0], new_marks=marks, old_status=old[1], new_status=status, feedback=score.feedback, changed_by=user)
    log_audit("VALIDATION_SCORE_SAVED", actor=user, obj=score, previous={"marks": old[0], "status": old[1]}, new={"marks": marks, "status": status})
    if test.results_published:
        transaction.on_commit(lambda: notify_student(score.student, f"Validation result updated: {test.title}", "Your trainer corrected your marks / feedback.", url="/learn/validations/"))
    return score


@transaction.atomic
def publish_results(test, user):
    if not can_edit_test(user, test):
        raise LearningError("You cannot publish this test.")
    waiting = test.scores.filter(status=ValidationScore.ASSIGNED).count()
    if waiting:
        raise LearningError(f"{waiting} student(s) still have no marks. Enter marks (or mark them absent) first.")
    if test.results_published:
        raise LearningError("Results are already published.")
    test.results_published, test.published_at = True, timezone.now()
    test.save(update_fields=["results_published", "published_at"])
    log_audit("VALIDATION_PUBLISHED", actor=user, obj=test)
    scores = list(test.scores.select_related("student", "student__user"))
    transaction.on_commit(lambda: [notify_student(s.student, f"Result published: {test.title}", (f"You scored {s.marks:g} / {test.total_marks:g}." if s.status == ValidationScore.GRADED else "You were marked absent."), url="/learn/validations/") for s in scores])
    return test


# ------------------------------------------------------------------------------------------------ projects
ALLOWED_PROJECT_EXT = {".zip", ".pdf", ".png", ".jpg", ".jpeg", ".docx", ".pptx", ".xlsx", ".txt", ".csv", ".py", ".js", ".html", ".css", ".java", ".sql", ".md", ".json", ".ipynb"}
MAX_PROJECT_MB = 15


def validate_project_file(f):
    """Content checks (not just the extension). Returns (mime, ext). Raises django ValidationError."""
    import os
    import zipfile

    from django.core.exceptions import ValidationError

    from taskboard.uploads import sniff

    ext = os.path.splitext(f.name or "")[1].lower()
    if ext not in ALLOWED_PROJECT_EXT:
        raise ValidationError("Allowed files: ZIP, PDF, images, Word/Excel/PowerPoint and source files (py, js, html, css, java, sql, md, json, ipynb, txt, csv).")
    if f.size == 0:
        raise ValidationError("The file is empty.")
    if f.size > MAX_PROJECT_MB * 1024 * 1024:
        raise ValidationError(f"The file is too large (max {MAX_PROJECT_MB} MB).")
    if ext == ".zip":
        if not zipfile.is_zipfile(f):
            raise ValidationError("This is not a valid ZIP file.")
        f.seek(0)
        with zipfile.ZipFile(f) as z:
            names = z.namelist()
            if len(names) > 3000 or sum(i.file_size for i in z.infolist()) > 400 * 1024 * 1024:
                raise ValidationError("The ZIP is too large when unpacked.")
            if any(n.startswith(("/", "..")) or ".." in n.split("/") for n in names):
                raise ValidationError("The ZIP contains unsafe file paths.")
        f.seek(0)
        return "application/zip", ext
    if ext in (".txt", ".csv", ".py", ".js", ".html", ".css", ".java", ".sql", ".md", ".json", ".ipynb"):
        head = f.read(4096)
        f.seek(0)
        if b"\x00" in head:
            raise ValidationError("This does not look like a text/source file.")
        return "text/plain", ext
    kind, mime, ext2 = sniff(f)  # PDF, images, Office documents are checked by content
    return mime, ext


def _store_file(sub, f):
    mime, ext = validate_project_file(f)
    digest = hashlib.sha256()
    for chunk in f.chunks():
        digest.update(chunk)
    f.seek(0)
    sub.original_name, sub.content_type, sub.size, sub.sha256 = (f.name or "")[:200], mime, f.size, digest.hexdigest()
    f.name = f"{uuid.uuid4().hex}{ext}"
    sub.file = f


@transaction.atomic
def submit_project(student, *, title, description, notes="", upload=None, batch=None):
    batches = student_batches(student)
    batch = batch or (batches[0] if batches else None)
    project = StudentProject.objects.create(student=student, batch=batch, trainer=batch.trainer if batch else None, title=title)
    sub = ProjectSubmission(project=project, version=1, description=description, notes=notes)
    if upload:
        _store_file(sub, upload)
    sub.save()
    log_audit("PROJECT_SUBMITTED", actor=student.user, obj=project, new={"title": title})
    _tell_trainers(project, f"Project submitted: {title}", f"{student.full_name} submitted a project for review.")
    return project


@transaction.atomic
def resubmit_project(project, *, description, notes="", upload=None):
    project = StudentProject.objects.select_for_update().get(pk=project.pk)
    if project.status != StudentProject.CHANGES:
        raise LearningError("A project can be resubmitted only after the trainer asked for changes.")
    project.version += 1
    sub = ProjectSubmission(project=project, version=project.version, description=description, notes=notes)
    if upload:
        _store_file(sub, upload)
    sub.save()
    project.status, project.submitted_at = StudentProject.SUBMITTED, timezone.now()
    project.save(update_fields=["version", "status", "submitted_at"])
    log_audit("PROJECT_RESUBMITTED", actor=project.student.user, obj=project, new={"version": project.version})
    _tell_trainers(project, f"Project resubmitted: {project.title}", f"{project.student.full_name} resubmitted version {project.version}.")
    return project


def _tell_trainers(project, title, msg):
    people = {u.pk: u for u in ([project.trainer] if project.trainer_id else []) + assigned_trainers(project.student)}
    if not people:  # no trainer on the batch: the Trainers Lead sees it
        people = {u.pk: u for u in User.objects.filter(role=R.TRAINER_LEAD, is_active=True)}
    transaction.on_commit(lambda: notify(list(people.values()), title, msg, url=f"/learn/projects/{project.pk}/", kind="LEARNING", email=True))


@transaction.atomic
def review_project(project, user, action, comment=""):
    """Trainer decisions. Students can never reach this function (views gate it) and the check below repeats the rule."""
    project = StudentProject.objects.select_for_update().select_related("student", "student__user").get(pk=project.pk)
    if not is_trainer_of(user, project.student):
        raise LearningError("Only the student's trainer can review this project.")
    comment = (comment or "").strip()
    P = StudentProject
    rules = {ProjectReview.APPROVE: ({P.SUBMITTED}, P.APPROVED), ProjectReview.CHANGES: ({P.SUBMITTED}, P.CHANGES), ProjectReview.REJECT: ({P.SUBMITTED}, P.REJECTED),
             ProjectReview.COMPLETE: ({P.APPROVED}, P.COMPLETED)}
    if action == ProjectReview.COMMENT:
        if not comment:
            raise LearningError("Write a comment.")
        new_status = project.status
    elif action in rules:
        allowed, new_status = rules[action]
        if project.status not in allowed:
            raise LearningError("This step is not possible from the project's current status." + (" Approve the project before marking it completed." if action == ProjectReview.COMPLETE else ""))
        if action in (ProjectReview.CHANGES, ProjectReview.REJECT) and not comment:
            raise LearningError("Please explain what must change (feedback is required).")
    else:
        raise LearningError("Unknown action.")
    ProjectReview.objects.create(project=project, submission_version=project.version, reviewer=user, action=action, comment=comment)
    if action != ProjectReview.COMMENT:
        project.status, project.reviewed_by, project.reviewed_at = new_status, user, timezone.now()
        if action == ProjectReview.COMPLETE:
            project.completed_at = timezone.now()
        project.save(update_fields=["status", "reviewed_by", "reviewed_at", "completed_at"])
    log_audit("PROJECT_" + action, actor=user, obj=project, comment=comment)
    label = dict(ProjectReview.ACTIONS)[action]
    transaction.on_commit(lambda: notify_student(project.student, f"Project {label.lower()}: {project.title}", comment[:300] or f"Your trainer {label.lower()} your project.", url=f"/learn/projects/{project.pk}/"))
    return project


# ------------------------------------------------------------------------------------------------ student leave
def _hr_users():
    return list(User.objects.filter(role=R.HR, is_active=True))


@transaction.atomic
def apply_leave(student, *, kind, from_date, to_date, reason, start_time=None, end_time=None, proof=None):
    batches = student_batches(student)
    batch = batches[0] if batches else None
    trainer = batch.trainer if batch and batch.trainer_id else None
    req = StudentLeave(student=student, batch=batch, trainer=trainer, kind=kind, from_date=from_date, to_date=to_date, start_time=start_time, end_time=end_time, reason=reason)
    if proof:
        from core.documents import validate_upload

        _, ext = validate_upload(proof)
        proof.name = f"{uuid.uuid4().hex}{ext}"
        req.proof = proof
    req.save()
    record_approval("student_leave", req, student.user, "STUDENT", "SUBMIT", "", StudentLeave.PENDING, label=str(req)[:100])
    log_audit("STUDENT_LEAVE_SUBMITTED", actor=student.user, obj=req, new={"from": str(from_date), "to": str(to_date), "kind": kind})
    deciders = list({u.pk: u for u in ([trainer] if trainer else []) + assigned_trainers(student)}.values()) or list(User.objects.filter(role=R.TRAINER_LEAD, is_active=True))
    hr = _hr_users()
    transaction.on_commit(lambda: (notify(deciders, f"{req.get_kind_display()} request from {student.full_name}", f"{req.summary()} · {reason[:120]}", url=f"/learn/leave/{req.pk}/", kind="LEARNING", email=True),
                                   notify(hr, f"Student {req.get_kind_display().lower()} request (for monitoring)", f"{student.full_name}: {req.summary()}", url=f"/learn/leave/{req.pk}/", kind="LEARNING")))
    return req


@transaction.atomic
def decide_leave(req_id, user, decision, remarks=""):
    req = StudentLeave.objects.select_for_update().select_related("student", "student__user").get(pk=req_id)
    if req.status != StudentLeave.PENDING:
        raise LearningError("This request is no longer pending.")
    if not is_trainer_of(user, req.student):
        raise LearningError("Only the student's assigned trainer can decide this request.")
    remarks = (remarks or "").strip()
    if decision == "REJECT" and not remarks:
        raise LearningError("Please give a reason when rejecting.")
    req.status = StudentLeave.APPROVED if decision == "APPROVE" else StudentLeave.REJECTED
    req.decided_by, req.decided_at, req.remarks = user, timezone.now(), remarks
    req.save(update_fields=["status", "decided_by", "decided_at", "remarks"])
    record_approval("student_leave", req, user, "TRAINER", decision, StudentLeave.PENDING, req.status, remarks, label=str(req)[:100])
    log_audit("STUDENT_LEAVE_" + decision, actor=user, obj=req, comment=remarks)
    word = "approved" if decision == "APPROVE" else "rejected"
    hr = _hr_users()
    transaction.on_commit(lambda: (notify_student(req.student, f"Your {req.get_kind_display().lower()} request was {word}", f"{req.summary()}" + (f" · Trainer remarks: {remarks}" if remarks else ""), url=f"/learn/leave/{req.pk}/"),
                                   notify(hr, f"Student {req.get_kind_display().lower()} {word}", f"{req.student.full_name}: {req.summary()} ({user})", url=f"/learn/leave/{req.pk}/", kind="LEARNING")))
    return req


@transaction.atomic
def cancel_leave(req_id, student):
    req = StudentLeave.objects.select_for_update().get(pk=req_id, student=student)
    if req.status != StudentLeave.PENDING:
        raise LearningError("Only pending requests can be cancelled.")
    req.status, req.decided_at = StudentLeave.CANCELLED, timezone.now()
    req.save(update_fields=["status", "decided_at"])
    log_audit("STUDENT_LEAVE_CANCELLED", actor=student.user, obj=req)
    return req


# ------------------------------------------------------------------------------------------------ consecutive absence monitor
CONSECUTIVE_DAYS = 3
LOOKBACK_DAYS = 21


def _working_days(start, end, cfg, holidays):
    out, d = [], start
    while d <= end:
        if hr_services.is_working_day(d, cfg, holidays):
            out.append(d)
        d += timedelta(days=1)
    return out


def find_absence_runs(student, batch, *, end, cfg=None, holidays=None, lookback=LOOKBACK_DAYS):
    """Runs of >= 3 consecutive WORKING days marked ABSENT for the student in this batch.

    * weekends / configured holidays are skipped (they neither count nor break a run);
    * a day covered by APPROVED student leave is not an absence (and breaks the run);
    * a working day with no attendance mark, or marked present / late / excused, breaks the run;
    * a run that overlaps a PENDING leave request is held back until that request is decided.
    Returns [(start, end, days, held)] where held=True means 'wait, a leave request is pending'.
    """
    cfg = cfg or HRSettings.load()
    start = end - timedelta(days=lookback)
    holidays = holidays if holidays is not None else set(Holiday.objects.filter(date__gte=start, date__lte=end).values_list("date", flat=True))
    absent = set(StudentAttendance.objects.filter(student=student, batch=batch, date__gte=start, date__lte=end, status=StudentAttendance.ABSENT).values_list("date", flat=True))
    if not absent:
        return []
    leaves = list(StudentLeave.objects.filter(student=student, from_date__lte=end, to_date__gte=start, status__in=(StudentLeave.APPROVED, StudentLeave.PENDING)))

    def covered(d, status):
        return any(l.status == status and l.from_date <= d <= l.to_date for l in leaves)
    days = _working_days(start, end, cfg, holidays)
    runs, cur = [], []
    for d in days:
        if d in absent and not covered(d, StudentLeave.APPROVED):
            cur.append(d)
        else:
            if len(cur) >= CONSECUTIVE_DAYS:
                runs.append(cur)
            cur = []
    if len(cur) >= CONSECUTIVE_DAYS:
        runs.append(cur)
    return [(r[0], r[-1], len(r), any(covered(d, StudentLeave.PENDING) for d in r)) for r in runs]


def check_absences(on=None):
    """Scheduled job (idempotent): create + send ONE alert per absence run. Returns (alerts_created, held_for_pending_leave)."""
    on = on or today()
    cfg = HRSettings.load()
    holidays = set(Holiday.objects.filter(date__gte=on - timedelta(days=LOOKBACK_DAYS), date__lte=on).values_list("date", flat=True))
    created = held = 0
    members = BatchStudent.objects.filter(is_active=True, batch__is_active=True).select_related("student", "student__user", "batch", "batch__trainer")
    for m in members:
        for start, end, n, hold in find_absence_runs(m.student, m.batch, end=on, cfg=cfg, holidays=holidays):
            if hold:
                held += 1
                continue
            if AbsenceAlert.objects.filter(student=m.student, batch=m.batch, start_date=start).exists():
                continue
            try:
                with transaction.atomic():
                    alert = AbsenceAlert.objects.create(student=m.student, batch=m.batch, trainer=m.batch.trainer, start_date=start, end_date=end, working_days=n)
            except IntegrityError:
                continue
            _send_absence_alert(alert)
            created += 1
    return created, held


def _send_absence_alert(alert):
    st, batch = alert.student, alert.batch
    span = f"{alert.start_date:%d %b} to {alert.end_date:%d %b %Y}"
    emails = 0
    trainer = alert.trainer if alert.trainer_id and alert.trainer.is_active else None
    if trainer:
        notify([trainer], f"Absence alert: {st.full_name}", f"{st.full_name} ({batch.name}) has been absent {alert.working_days} working days in a row: {span}.", url=f"/learn/batches/{batch.pk}/", kind="LEARNING", email=True)
        alert.trainer_notified, emails = True, emails + (1 if trainer.email else 0)
    notify(_student_users(st), "You have been absent for 3 working days", f"Our records show you were absent on {span}. Please contact your trainer or apply for leave if this was planned.", url="/learn/leave/", kind="LEARNING")
    _student_email(st, "You have been absent for 3 consecutive working days", "Absence notice",
                   [f"Hello {st.full_name}, you were marked absent for {alert.working_days} consecutive working days ({span}) in {batch.name}.", "If you were unwell or had an approved reason, please apply for leave in the student portal or speak to your trainer."], "/learn/leave/")
    alert.student_notified, emails = True, emails + (1 if st.email else 0)
    alert.emails_queued = emails
    alert.save(update_fields=["trainer_notified", "student_notified", "emails_queued"])
    log_audit("STUDENT_ABSENCE_ALERT", obj=alert, new={"student": st.pk, "from": str(alert.start_date), "to": str(alert.end_date)})


def active_alerts(*, student=None, trainer_user=None, days=7):
    """Alerts still on dashboards: raised in the last `days` days."""
    qs = AbsenceAlert.objects.filter(end_date__gte=today() - timedelta(days=days)).select_related("student", "batch")
    if student is not None:
        qs = qs.filter(student=student)
    if trainer_user is not None and trainer_user.role == R.TRAINER:
        qs = qs.filter(Q(trainer=trainer_user) | Q(batch__trainer=trainer_user))
    return qs
