from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse
from django.utils.http import content_disposition_header
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from hr.scope import subordinate_ids
from core import roles as R
from core.permissions import role_required
from core.utils import today
from core.viewkit import FilterForm, action, form_page
from . import services
from .forms import AttachForm, ExtendDueForm, ProgressForm, ReviewForm, TaskForm
from .models import Task, TaskAttachment, TaskUpdate

staff_only = role_required(*R.STAFF)


def _filtered(request, qs):
    f = FilterForm.build(request.GET, {
        "status": forms.ChoiceField(required=False, choices=[("", "All statuses"), ("open", "Open (not closed)")] + Task.STATUSES),
        "priority": forms.ChoiceField(required=False, choices=[("", "All priorities")] + Task.PRIORITIES),
        "overdue": forms.ChoiceField(required=False, label="Due", choices=[("", "Any"), ("1", "Overdue only")]),
    })
    if f.is_valid():
        d = f.cleaned_data
        if d["status"] == "open":
            qs = qs.filter(status__in=Task.OPEN)
        elif d["status"]:
            qs = qs.filter(status=d["status"])
        if d["priority"]:
            qs = qs.filter(priority=d["priority"])
        if d["overdue"]:
            qs = qs.filter(Task.overdue_q())
    return f, qs


def _list(request, qs, *, title, subtitle, show_person, tab):
    f, qs = _filtered(request, qs.order_by("due_date", "-created_at"))
    from core.utils import paginate

    page = paginate(request, qs, 20)
    can_assign = services.assignable_users(request.user).exists()
    return render(request, "taskboard/list.html", {"title": title, "subtitle": subtitle, "page_obj": page, "tasks": list(page.object_list), "filter_form": f, "show_person": show_person,
                                                   "tab": tab, "can_assign": can_assign, "today": today()})


@staff_only
def my_tasks(request):
    qs = Task.objects.filter(assigned_to=request.user).select_related("assigned_by", "assigned_to")
    return _list(request, qs, title="My tasks", subtitle="Tasks allocated to you. Update your progress as you work; the person who allocated the task reviews it.", show_person="by", tab="mine")


OVERVIEW_ROLES = (R.FOUNDER, R.MANAGER, R.HR)


def _team_stats(person_ids, leader):
    """Counts for one reporting person's team (the person + everyone below them)."""
    from django.utils import timezone as tz

    qs = Task.objects.filter(assigned_to_id__in=person_ids)
    agg = qs.aggregate(open=Count("id", filter=Q(status__in=Task.OPEN)), overdue=Count("id", filter=Task.overdue_q()), review=Count("id", filter=Q(status=Task.SUBMITTED)),
                       done=Count("id", filter=Q(status=Task.DONE)), total=Count("id"))
    agg["assigned_today"] = Task.objects.filter(assigned_by=leader, created_at__date=tz.localdate()).count()
    return agg


def _reporting_persons():
    """Everyone who has at least one active person reporting to them (or heads a team), with their team ids."""
    leaders = User.objects.filter(is_active=True, role__in=R.STAFF).exclude(role=R.FOUNDER).filter(Q(direct_reports__is_active=True) | Q(headed_teams__members__is_active=True)).distinct().order_by("first_name", "username")
    return leaders


@staff_only
def team_tasks(request):
    if request.user.role in OVERVIEW_ROLES:
        return _team_overview(request)
    return _team_flat(request)


@staff_only
def team_tasks_all(request):
    """Every task in the organisation as one flat list (Founder / Manager / HR)."""
    if request.user.role not in OVERVIEW_ROLES:
        return redirect("taskboard:team")
    return _team_flat(request)


def _team_overview(request):
    from core.utils import paginate

    q = (request.GET.get("q") or "").strip().lower()
    rows = []
    for u in _reporting_persons():
        if q and q not in f"{u} {u.username} {u.employee_code} {u.designation}".lower():
            continue
        members = subordinate_ids(u)
        rows.append({"user": u, "size": len(members), "stats": _team_stats(members | {u.pk}, u)})
    rows.sort(key=lambda r: (-r["stats"]["overdue"], -r["stats"]["review"], str(r["user"])))
    totals = {k: sum(r["stats"][k] for r in rows) for k in ("open", "overdue", "review", "done")}
    totals["no_assign_today"] = sum(1 for r in rows if not r["stats"]["assigned_today"])
    totals["persons"] = len(rows)
    page = paginate(request, rows, 15)
    return render(request, "taskboard/team_overview.html", {"title": "Team tasks", "page_obj": page, "rows": list(page.object_list), "totals": totals, "q": q, "today": today(),
                                                           "can_assign": services.assignable_users(request.user).exists()})


@staff_only
def team_person(request, pk):
    if request.user.role not in OVERVIEW_ROLES:
        raise PermissionDenied
    from core.utils import paginate

    person = get_object_or_404(User.objects.select_related("reports_to").exclude(role=R.FOUNDER), pk=pk, is_active=True)
    members = subordinate_ids(person)
    ids = members | {person.pk}
    qs = Task.objects.filter(assigned_to_id__in=ids).select_related("assigned_by", "assigned_to")
    member = request.GET.get("member")
    if member and member.isdigit() and int(member) in ids:
        qs = qs.filter(assigned_to_id=int(member))
    else:
        member = ""
    f, qs = _filtered(request, qs.order_by("due_date", "due_time", "-created_at"))
    stats = _team_stats(ids, person)
    per = {r["assigned_to"]: r for r in Task.objects.filter(assigned_to_id__in=ids).values("assigned_to").annotate(
        open=Count("id", filter=Q(status__in=Task.OPEN)), overdue=Count("id", filter=Task.overdue_q()), review=Count("id", filter=Q(status=Task.SUBMITTED)), done=Count("id", filter=Q(status=Task.DONE)))}
    zero = {"open": 0, "overdue": 0, "review": 0, "done": 0}
    people = list(User.objects.filter(pk__in=ids).order_by("first_name", "username"))
    workload = [{"user": u, "self": u.pk == person.pk, **per.get(u.pk, zero)} for u in people]
    given_today = Task.objects.filter(assigned_by=person, created_at__date=timezone.localdate()).select_related("assigned_to").order_by("-created_at")
    page = paginate(request, qs, 15)
    return render(request, "taskboard/team_person.html", {"title": f"{person}'s team", "person": person, "stats": stats, "size": len(members), "workload": workload, "member": member,
                                                         "page_obj": page, "tasks": list(page.object_list), "filter_form": f, "given_today": list(given_today[:8]), "today": today(),
                                                         "breadcrumbs": [("Team tasks", "/tasks/team/")]})


def _team_flat(request):
    user = request.user
    if user.role in OVERVIEW_ROLES:
        qs = Task.objects.exclude(assigned_to=user).select_related("assigned_by", "assigned_to")
        sub = "All tasks across the organisation."
    else:
        dept = R.DEPARTMENT_HEADS.get(user.role)
        if dept:  # Technical Lead: the whole technical department, not just one team
            qs = Task.objects.filter(Q(assigned_by=user) | Q(assigned_to__reports_to=user) | Q(assigned_to__role__in=dept)).exclude(assigned_to=user).select_related("assigned_by", "assigned_to")
            sub = "Tasks of everyone in the whole department (all teams), plus tasks you allocated."
        else:
            qs = Task.objects.filter(Q(assigned_by=user) | Q(assigned_to__reports_to=user)).exclude(assigned_to=user).select_related("assigned_by", "assigned_to")
            sub = "Tasks you allocated and tasks of the people who report to you."
    member = request.GET.get("member")
    if member and member.isdigit():
        qs = qs.filter(assigned_to_id=int(member))
    # per-person workload strip
    people = services.assignable_users(user) if user.role not in (R.FOUNDER, R.MANAGER, R.HR) else User.objects.filter(is_active=True, role__in=R.STAFF).exclude(pk=user.pk)
    stats = (Task.objects.filter(assigned_to__in=people).values("assigned_to").annotate(open=Count("id", filter=Q(status__in=Task.OPEN)), overdue=Count("id", filter=Task.overdue_q()),
                                                                                 review=Count("id", filter=Q(status=Task.SUBMITTED)), done=Count("id", filter=Q(status=Task.DONE))))
    by_id = {s["assigned_to"]: s for s in stats}
    workload = [{"user": p, **by_id.get(p.pk, {"open": 0, "overdue": 0, "review": 0, "done": 0})} for p in people.order_by("first_name", "username")]
    return _with_workload(request, qs, workload, sub)


def _with_workload(request, qs, workload, sub):
    f, qs = _filtered(request, qs.order_by("due_date", "-created_at"))
    from core.utils import paginate

    page = paginate(request, qs, 20)
    return render(request, "taskboard/list.html", {"title": "Team tasks", "subtitle": sub, "page_obj": page, "tasks": list(page.object_list), "filter_form": f, "show_person": "to", "tab": "team",
                                                   "can_assign": services.assignable_users(request.user).exists(), "today": today(), "workload": workload})


@staff_only
def task_new(request):
    if not services.assignable_users(request.user).exists():
        raise PermissionDenied
    form = TaskForm(request.POST or None, request.FILES or None, assigner=request.user, initial={"assigned_to": request.GET.get("to") or None})
    if request.method == "POST" and form.is_valid():
        try:
            task = services.create(request.user, form)
        except services.TaskError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, f"Task allocated to {task.assigned_to}.")
            return redirect("taskboard:detail", pk=task.pk)
    return render(request, "taskboard/task_form.html", {"form": form, "title": "Allocate a task", "breadcrumbs": [("Team tasks", "/tasks/team/")],
                                                       "help_text": "Founder and Manager can allocate to any employee." if request.user.role in (R.FOUNDER, R.MANAGER) else "You can allocate to your team: people who report to you and the roles you lead." if request.user.role in R.LEAD_TASK_TARGETS else "Only people who report to you appear in the list."})


@staff_only
def task_edit(request, pk):
    task = get_object_or_404(Task.objects.select_related("assigned_to", "assigned_by"), pk=pk)
    if not services.can_view(request.user, task):
        raise PermissionDenied
    if not (request.user.pk == task.assigned_by_id or request.user.role in (R.FOUNDER, R.MANAGER)):
        raise PermissionDenied
    if not task.is_open:
        messages.error(request, "A closed task cannot be edited.")
        return redirect("taskboard:detail", pk=pk)
    form = TaskForm(request.POST or None, instance=task, assigner=request.user)
    if task.assigned_to_id not in set(form.fields["assigned_to"].queryset.values_list("pk", flat=True)):
        form.fields["assigned_to"].queryset = form.fields["assigned_to"].queryset | User.objects.filter(pk=task.assigned_to_id)
    for f in ("voice_note", "attachments"):
        form.fields.pop(f, None)
    if request.method == "POST" and form.is_valid():
        try:
            services.update_task(pk, request.user, form)
        except services.TaskError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, "Task updated.")
            return redirect("taskboard:detail", pk=pk)
    return render(request, "taskboard/task_form.html", {"form": form, "title": f"Edit task - {task.title}", "is_edit": True, "breadcrumbs": [("Team tasks", "/tasks/team/")],
                                                       "help_text": "Change the details, the person it is allocated to or the due date. The assignee is notified."})


def _timeline(task):
    """Newest first; every entry that carries a progress figure also gets `delta` = how many points it moved the task (60% after 40% = +20)."""
    items = list(task.updates.select_related("user").prefetch_related("attachments").order_by("created_at", "id"))
    prev = 0
    for u in items:
        u.delta = None
        if u.progress is not None:
            if u.kind in ("UPDATE", "REOPENED", "ACCEPTED") and u.progress != prev:
                u.delta = u.progress - prev
            prev = u.progress
    items.reverse()
    return items


@staff_only
def task_detail(request, pk):
    task = get_object_or_404(Task.objects.select_related("assigned_to", "assigned_by"), pk=pk)
    if not services.can_view(request.user, task):
        raise PermissionDenied
    user = request.user
    is_assignee = task.assigned_to_id == user.pk
    can_review = (user.pk == task.assigned_by_id or user.role in (R.FOUNDER, R.MANAGER)) and not is_assignee
    progress_form = ProgressForm(initial={"status": Task.IN_PROGRESS if task.status in (Task.TODO, Task.BLOCKED, Task.REVISION) else task.status, "progress": task.progress}) if is_assignee and task.status in Task.WORKING else None
    can_modify = user.role != R.HR and (is_assignee or can_review)
    return render(request, "taskboard/detail.html", {"task": task, "updates": _timeline(task), "progress_form": progress_form, "review_form": ReviewForm(),
                                                    "attachments": [(a, services.can_delete_attachment(request.user, a)) for a in task.attachments.select_related("uploaded_by", "task")], "attach_form": AttachForm() if can_modify else None,
                                                    "extend_form": ExtendDueForm(initial={"due_date": task.due_date, "due_time": task.due_time}) if can_review and task.is_open else None,
                                                    "can_review": can_review, "can_edit": task.is_open and (user.pk == task.assigned_by_id or user.role in (R.FOUNDER, R.MANAGER)), "title": task.title, "breadcrumbs": [("My tasks" if is_assignee else "Team tasks", "/tasks/" if is_assignee else "/tasks/team/")]})


@staff_only
@require_POST
def task_progress(request, pk):
    form = ProgressForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "; ".join(str(e) for errs in form.errors.values() for e in errs) or "Please check the progress form.")
        return redirect("taskboard:detail", pk=pk)
    d = form.cleaned_data
    try:
        services.progress_update(pk, request.user, d["status"], d["progress"], d["note"], d["attachments"], d["voice_note"])
        messages.success(request, "Progress saved.")
    except services.TaskError as e:
        messages.error(request, str(e))
    return redirect("taskboard:detail", pk=pk)


@staff_only
@require_POST
def task_review(request, pk):
    try:
        services.review(pk, request.user, request.POST.get("decision", ""), request.POST.get("note", ""))
        messages.success(request, "Done.")
    except services.TaskError as e:
        messages.error(request, str(e))
    return redirect("taskboard:detail", pk=pk)


@staff_only
@require_POST
def task_attach(request, pk):
    form = AttachForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "; ".join(str(e) for errs in form.errors.values() for e in errs))
        return redirect("taskboard:detail", pk=pk)
    d = form.cleaned_data
    try:
        saved = services.add_attachments(pk, request.user, d["attachments"], d["voice_note"], d["note"])
        messages.success(request, f"Added {len(saved)} file(s)." if saved else "Message added.")
    except services.TaskError as e:
        messages.error(request, str(e))
    return redirect("taskboard:detail", pk=pk)


@staff_only
@require_POST
def task_extend(request, pk):
    form = ExtendDueForm(request.POST)
    if form.is_valid():
        try:
            services.extend_due(pk, request.user, form.cleaned_data["due_date"], form.cleaned_data["note"], form.cleaned_data.get("due_time"))
            messages.success(request, "Due date updated.")
        except services.TaskError as e:
            messages.error(request, str(e))
    else:
        messages.error(request, "Enter a valid date.")
    return redirect("taskboard:detail", pk=pk)


@staff_only
def attachment(request, pk):
    att = get_object_or_404(TaskAttachment.objects.select_related("task"), pk=pk)
    if not services.can_view(request.user, att.task):
        raise PermissionDenied
    inline = att.kind in (TaskAttachment.VOICE, TaskAttachment.IMAGE)  # audio/images are safe to play inline; documents always download
    resp = FileResponse(att.file.open("rb"), content_type=att.content_type)
    resp["Content-Disposition"] = content_disposition_header(not inline, att.original_name)
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


@staff_only
@require_POST
def attachment_delete(request, pk):
    att = get_object_or_404(TaskAttachment.objects.select_related("task"), pk=pk)
    task_pk = att.task_id
    try:
        name = services.delete_attachment(pk, request.user)
        messages.success(request, f"Removed {name}.")
    except services.TaskError as e:
        messages.error(request, str(e))
    return redirect("taskboard:detail", pk=task_pk)