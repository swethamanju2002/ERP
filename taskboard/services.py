"""Task rules: the reporting person allocates tasks to their direct reports; the assignee updates progress; the assigner accepts or reopens."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.emailing import queue_email, site_url
from core.notifications import notify
from core.utils import today
from .models import Task, TaskAttachment, TaskUpdate
from .uploads import sniff


class TaskError(Exception):
    pass


def assignable_users(user):
    """Founder/Manager: any active staff member. Lead roles: their team (see LEAD_TASK_TARGETS). Everyone else: only the people who report to them."""
    base = User.objects.filter(is_active=True, role__in=R.STAFF).exclude(pk=user.pk)
    if user.role in (R.FOUNDER, R.MANAGER):
        return base.order_by("first_name", "username")
    if user.role in R.LEAD_TASK_TARGETS:  # every lead role: own reports (direct + indirect), teams they head, and their own line of work
        from hr.scope import department_ids, subordinate_ids

        return base.filter(Q(pk__in=subordinate_ids(user)) | Q(pk__in=department_ids(user)) | Q(reports_to=user) | Q(role__in=R.LEAD_TASK_TARGETS[user.role])).order_by("first_name", "username")
    return base.filter(reports_to=user).order_by("first_name", "username")


def visible_tasks(user):
    qs = Task.objects.select_related("assigned_to", "assigned_by")
    if user.role in (R.FOUNDER, R.MANAGER, R.HR):
        return qs
    if user.role == R.MARKETING_LEAD:
        return qs.filter(Q(is_marketing=True) | Q(assigned_to=user) | Q(assigned_by=user) | Q(assigned_to__reports_to=user))
    dept = R.DEPARTMENT_HEADS.get(user.role)
    if dept:  # department head (Technical Lead): every task of the whole department
        return qs.filter(Q(assigned_to=user) | Q(assigned_by=user) | Q(assigned_to__reports_to=user) | Q(assigned_to__role__in=dept))
    return qs.filter(Q(assigned_to=user) | Q(assigned_by=user) | Q(assigned_to__reports_to=user))


def can_view(user, task):
    return visible_tasks(user).filter(pk=task.pk).exists()


def _mail(to, task, subject, heading, line):
    if to:
        notify(to, subject, line, url=f"/tasks/{task.pk}/", kind="TASK")
    if to and to.email:
        queue_email(to=to.email, subject=subject, heading=heading, lines=[line], rows=[("Task", task.title), ("Due", (f"{task.due_date:%d %b %Y}" + (f", {task.due_time:%I:%M %p}" if task.due_time else "")) if task.due_date else "-"), ("Priority", task.get_priority_display())],
                    action_url=site_url(f"/tasks/{task.pk}/"), action_label="Open task", email_type="TASK", related_type="Task", related_id=task.pk, related_label=task.title[:100])


def save_attachments(task, user, files=(), voice=None, update=None):
    """Store already-validated uploads (the form ran sniff()). Returns the TaskAttachment rows."""
    import uuid

    saved = []
    for f in list(files or []) + ([voice] if voice else []):
        kind, mime, ext = sniff(f)
        att = TaskAttachment(task=task, update=update, kind=kind, original_name=(f.name or "file")[:200], content_type=mime, size=f.size, uploaded_by=user)
        att.file.save(f"{uuid.uuid4().hex}{ext}", f, save=False)
        att.save()
        saved.append(att)
    if saved:
        log_audit("TASK_ATTACHMENT_ADDED", actor=user, obj=task, new={"files": len(saved), "kinds": sorted({a.kind for a in saved})})
    return saved


@transaction.atomic
def add_attachments(task_id, user, files, voice, note=""):
    task = Task.objects.select_related("assigned_by", "assigned_to").get(pk=task_id)
    if not can_view(user, task) or user.role == R.HR:
        raise TaskError("You cannot add files to this task.")
    upd = TaskUpdate.objects.create(task=task, user=user, kind="FILES", status=task.status, progress=task.progress, note=(note or "").strip())
    saved = save_attachments(task, user, files, voice, upd)
    other = task.assigned_by if user.pk == task.assigned_to_id else task.assigned_to
    transaction.on_commit(lambda: _mail(other, task, f"{user} added files to: {task.title}", "New files on a task", f"{user} added {len(saved)} file(s)/voice note." + (f" Message: {note}" if note else "")))
    return saved


@transaction.atomic
def extend_due(task_id, user, new_date, note="", due_time=None):
    task = Task.objects.select_for_update().select_related("assigned_by", "assigned_to").get(pk=task_id)
    if user.pk != task.assigned_by_id and user.role not in (R.FOUNDER, R.MANAGER):
        raise TaskError("Only the person who allocated the task can change its due date.")
    if not task.is_open:
        raise TaskError("This task is closed.")
    old = task.due_date
    task.due_date, task.due_time, task.overdue_level, task.last_overdue_notice = new_date, due_time, 0, None
    task.save()
    TaskUpdate.objects.create(task=task, user=user, kind="DUE_CHANGED", status=task.status, progress=task.progress, note=f"Due date {old or '-'} → {new_date}{f' {due_time:%I:%M %p}' if due_time else ''}. {note}".strip())
    log_audit("TASK_DUE_CHANGED", actor=user, obj=task, previous={"due": str(old)}, new={"due": str(new_date)}, comment=note)
    transaction.on_commit(lambda: _mail(task.assigned_to, task, f"Due date changed: {task.title}", "Task due date changed", f"{user} moved the due date to {new_date:%d %b %Y}{f', {due_time:%I:%M %p}' if due_time else ''}."))
    return task


@transaction.atomic
def create(assigner, form):
    task = form.save(commit=False)
    if not assignable_users(assigner).filter(pk=task.assigned_to_id).exists():
        raise TaskError("You can only allocate tasks to people who report to you.")
    task.assigned_by = assigner
    task.save()
    upd = TaskUpdate.objects.create(task=task, user=assigner, kind="CREATED", status=task.status, progress=0, note=f"Allocated to {task.assigned_to}")
    save_attachments(task, assigner, form.cleaned_data.get("attachments"), form.cleaned_data.get("voice_note"), upd)
    log_audit("TASK_CREATED", actor=assigner, obj=task, new={"to": task.assigned_to.username})
    transaction.on_commit(lambda: _mail(task.assigned_to, task, f"New task from {assigner}: {task.title}", "A task was allocated to you", f"{assigner} allocated this task to you."))
    return task


@transaction.atomic
def progress_update(task_id, user, status, progress, note="", files=None, voice=None):
    task = Task.objects.select_for_update().select_related("assigned_by", "assigned_to").get(pk=task_id)
    if task.assigned_to_id != user.pk:
        raise TaskError("Only the person the task is allocated to can update its progress.")
    if task.status in (Task.DONE, Task.CANCELLED):
        raise TaskError("This task is closed.")
    if task.status == Task.SUBMITTED:
        raise TaskError("This task is waiting for review by the person who allocated it.")
    if status not in (Task.TODO, Task.IN_PROGRESS, Task.BLOCKED, Task.SUBMITTED):
        raise TaskError("Invalid status.")
    progress = int(progress)
    if not 0 <= progress <= 100:
        raise TaskError("Progress must be between 0 and 100.")
    note = (note or "").strip()
    if status == Task.BLOCKED and not note:
        raise TaskError("Say what is blocking you.")
    if status == Task.SUBMITTED:
        progress = 100
    elif status == Task.TODO and progress > 0:
        status = Task.IN_PROGRESS
    if progress == 100 and status != Task.SUBMITTED:
        raise TaskError("At 100% use 'Submit for review' so the person who allocated the task can accept it.")
    task.status, task.progress = status, progress
    task.save()
    upd = TaskUpdate.objects.create(task=task, user=user, kind="UPDATE", status=status, progress=progress, note=note)
    save_attachments(task, user, files, voice, upd)
    log_audit("TASK_PROGRESS", actor=user, obj=task, new={"status": status, "progress": progress})
    if status in (Task.SUBMITTED, Task.BLOCKED):
        verb = "submitted the task for review" if status == Task.SUBMITTED else "marked the task as blocked"
        transaction.on_commit(lambda: _mail(task.assigned_by, task, f"{user} {verb}: {task.title}", f"Task {status.lower().replace('_', ' ')}", f"{user} {verb}." + (f" Note: {note}" if note else "")))
    return task


@transaction.atomic
def review(task_id, user, decision, note=""):
    """Assigner (or Founder/Manager) accepts a submitted task or sends it back."""
    task = Task.objects.select_for_update().select_related("assigned_by", "assigned_to").get(pk=task_id)
    if user.pk != task.assigned_by_id and user.role not in (R.FOUNDER, R.MANAGER):
        raise TaskError("Only the person who allocated the task can review it.")
    if task.assigned_to_id == user.pk:
        raise TaskError("You cannot review your own task.")
    note = (note or "").strip()
    if decision == "ACCEPT":
        if task.status != Task.SUBMITTED:
            raise TaskError("Only a submitted task can be accepted.")
        task.status, task.progress, task.completed_at = Task.DONE, 100, timezone.now()
        kind = "ACCEPTED"
    elif decision == "REOPEN":
        if task.status not in (Task.SUBMITTED, Task.DONE):
            raise TaskError("Only submitted or finished tasks can be sent back.")
        if not note:
            raise TaskError("Tell the employee what still needs to change.")
        task.status, task.progress, task.completed_at = (Task.REVISION if task.is_marketing else Task.IN_PROGRESS), min(task.progress, 90), None
        task.overdue_level, task.last_overdue_notice = 0, None
        kind = "REOPENED"
    elif decision == "CANCEL":
        if not task.is_open:
            raise TaskError("This task is already closed.")
        task.status = Task.CANCELLED
        kind = "CANCELLED"
    else:
        raise TaskError("Unknown action.")
    task.save()
    TaskUpdate.objects.create(task=task, user=user, kind=kind, status=task.status, progress=task.progress, note=note)
    log_audit("TASK_" + kind, actor=user, obj=task, comment=note)
    transaction.on_commit(lambda: _mail(task.assigned_to, task, f"Task {kind.lower()}: {task.title}", f"Your task was {kind.lower()}", f"{user} {kind.lower()} this task." + (f" Note: {note}" if note else "")))
    return task


# ---------------------------------------------------------------------------- overdue notices
def _dedupe(users):
    seen, out = set(), []
    for u in users:
        if u and u.pk not in seen and u.is_active and u.email:
            seen.add(u.pk)
            out.append(u)
    return out


def _overdue_mail(task, recipients, level, days_over):
    esc = level == 2
    subject = f"{'ESCALATION - ' if esc else 'OVERDUE - '}{task.title} ({days_over} day(s) late)"
    lines = [f"The task '{task.title}' allocated to {task.assigned_to} was due on {task.due_date:%d %b %Y} and is still {task.get_status_display().lower()} at {task.progress}%."]
    lines.append("This is an escalation because it has stayed overdue." if esc else "Please update the progress or ask the reporting person to extend the due date.")
    notify(recipients, subject, lines[0], url=f"/tasks/{task.pk}/", kind="TASK", once_per_day=True)
    for u in recipients:
        queue_email(to=u.email, subject=subject, heading="Task overdue - escalated" if esc else "Task overdue", lines=lines,
                    rows=[("Employee", str(task.assigned_to)), ("Allocated by", str(task.assigned_by)), ("Due", f"{task.due_date:%d %b %Y}"), ("Days overdue", str(days_over)), ("Progress", f"{task.progress}%")],
                    action_url=site_url(f"/tasks/{task.pk}/"), action_label="Open task", email_type="TASK_OVERDUE", related_type="Task", related_id=task.pk, related_label=task.title[:100])


def send_overdue_notices(on=None):
    """Daily job. Day 1+: employee, allocator and reporting person. After `task_escalate_after_days`: also HR, Manager and Founder, repeated every 3 days
    while the task stays overdue. Returns (level1_sent, escalations_sent)."""
    from hr.models import HRSettings

    on = on or today()
    escalate_after = HRSettings.load().task_escalate_after_days
    n1 = n2 = 0
    qs = (Task.objects.filter(status__in=Task.WORKING, due_date__lt=on)
          .select_related("assigned_to", "assigned_to__reports_to", "assigned_by"))
    for t in qs:
        days_over = (on - t.due_date).days
        if t.last_overdue_notice == on:
            continue
        base = _dedupe([t.assigned_to, t.assigned_by, t.assigned_to.reports_to])
        if days_over >= escalate_after and (t.overdue_level < 2 or (on - (t.last_overdue_notice or on)).days >= 3):
            top = list(User.objects.filter(role__in=((R.MANAGER, R.FOUNDER) if t.is_marketing else (R.HR, R.MANAGER, R.FOUNDER)), is_active=True))
            _overdue_mail(t, _dedupe(base + top), 2, days_over)
            level, n2 = 2, n2 + 1
        elif t.overdue_level < 2:
            _overdue_mail(t, base, 1, days_over)
            level, n1 = max(t.overdue_level, 1), n1 + 1
        else:
            continue
        Task.objects.filter(pk=t.pk).update(overdue_level=level, last_overdue_notice=on)
        TaskUpdate.objects.create(task=t, user=None, kind="OVERDUE", status=t.status, progress=t.progress, note=f"Overdue reminder (level {level}) sent - {days_over} day(s) late")
    return n1, n2


def can_delete_attachment(user, att):
    """The uploader, the person who allocated the task, and the Founder / Manager may remove a file (HR is read-only)."""
    return user.role != R.HR and (att.uploaded_by_id == user.pk or att.task.assigned_by_id == user.pk or user.role in (R.FOUNDER, R.MANAGER))


@transaction.atomic
def delete_attachment(att_id, user):
    att = TaskAttachment.objects.select_related("task").get(pk=att_id)
    if not can_view(user, att.task) or not can_delete_attachment(user, att):
        raise TaskError("You cannot delete this file.")
    name, task = att.original_name, att.task
    storage, path = att.file.storage, att.file.name
    att.delete()
    TaskUpdate.objects.create(task=task, user=user, kind="REMOVED", status=task.status, progress=task.progress, note=f"Removed file: {name}")
    log_audit("TASK_FILE_DELETED", actor=user, obj=task, previous={"file": name})
    transaction.on_commit(lambda: storage.delete(path))
    return name


@transaction.atomic
def update_task(task_id, user, form):
    """Edit an open task's title / description / assignee / priority / due date. Allocator, Founder and Manager only."""
    task = Task.objects.select_for_update().select_related("assigned_by", "assigned_to").get(pk=task_id)
    if user.pk != task.assigned_by_id and user.role not in (R.FOUNDER, R.MANAGER):
        raise TaskError("Only the person who allocated the task can edit it.")
    if not task.is_open:
        raise TaskError("A closed task cannot be edited.")
    old_to, old = task.assigned_to, {"title": task.title, "priority": task.priority, "due": str(task.due_date), "to": task.assigned_to.username}
    new = form.save(commit=False)
    if new.assigned_to_id != old_to.pk and not assignable_users(user).filter(pk=new.assigned_to_id).exists():
        raise TaskError("You can only allocate tasks to people who report to you.")
    if "due_date" in form.changed_data or "due_time" in form.changed_data:
        new.overdue_level, new.last_overdue_notice = 0, None
    new.save()
    changed = ", ".join(f for f in form.changed_data if f in ("title", "description", "assigned_to", "priority", "due_date", "due_time")) or "details"
    TaskUpdate.objects.create(task=new, user=user, kind="EDITED", status=new.status, progress=new.progress, note=f"Task edited ({changed}).")
    log_audit("TASK_EDITED", actor=user, obj=new, previous=old, new={"title": new.title, "priority": new.priority, "due": str(new.due_date), "to": new.assigned_to.username}, comment=changed)
    if new.assigned_to_id != old_to.pk:
        transaction.on_commit(lambda: _mail(new.assigned_to, new, f"Task allocated to you: {new.title}", "A task was allocated to you", f"{user} moved this task to you (was with {old_to})."))
        transaction.on_commit(lambda: _mail(old_to, new, f"Task reassigned: {new.title}", "A task was reassigned", f"{user} reassigned this task to {new.assigned_to}."))
    else:
        transaction.on_commit(lambda: _mail(new.assigned_to, new, f"Task updated: {new.title}", "A task was updated", f"{user} edited this task ({changed})."))
    return new