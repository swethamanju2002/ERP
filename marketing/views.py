"""Marketing: dashboard, content, approvals, publishing, calendar, files."""
import calendar
import json
from datetime import date, datetime

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST

from core import roles as R
from core.audit import log_audit
from core.permissions import role_required
from core.utils import today
from core.viewkit import FilterForm, action, cell, form_page, render_table
from . import access, publishers, publishing, stats, uploads, workflow
from .forms import AttachForm, ContentForm, DecisionForm, FailedForm, PublishedForm, ScheduleForm
from .models import PLATFORMS, ApprovalRequired, ApprovalStep, Campaign, ContentItem, MarketingActivity, MarketingFile, PublishingRecord, STAGES

viewer = role_required(*R.MARKETING_VIEWERS)
creator_only = role_required(*R.MARKETING_CREATORS)
STATUS_BADGE = {"DRAFT": "secondary", "IN_REVIEW": "warning", "REVISION": "info", "REJECTED": "danger", "APPROVED": "success", "SCHEDULED": "primary", "PUBLISHED": "success", "FAILED": "danger"}


def _friendly(request, exc):
    messages.error(request, str(exc) or "Not allowed.")


# ================================================================== dashboard
@viewer
def dashboard(request):
    data = stats.dashboard(request.user)
    charts = {"status": {"labels": [l for _, l in ContentItem.STATUSES], "data": [data["status_counts"].get(c, 0) for c, _ in ContentItem.STATUSES]},
              "tasks": {"labels": ["To do", "In progress", "Submitted", "Revision", "Done"], "data": [data["task_counts"].get(k, 0) for k in ("TODO", "IN_PROGRESS", "SUBMITTED", "REVISION", "DONE")]},
              "weeks": {"labels": [w for w, _ in data["weeks"]], "data": [n for _, n in data["weeks"]]}}
    return render(request, "marketing/dashboard.html", {"title": "Marketing dashboard", "d": data, "charts_json": json.dumps(charts), "cards": data["cards"], "can_create": request.user.role in R.MARKETING_CREATORS,
                                                       "can_approve": request.user.role in (R.TEAM_LEAD, R.MARKETING_LEAD, R.MANAGER, R.FOUNDER), "can_plan": access.can_plan(request.user)})


# ================================================================== content
@viewer
def content_list(request):
    qs = access.visible_content(request.user)
    f = FilterForm.build(request.GET, {"q": forms.CharField(required=False, label="Search"),
                                      "platform": forms.ChoiceField(required=False, choices=[("", "All platforms")] + ContentItem._meta.get_field("platform").choices),
                                      "status": forms.ChoiceField(required=False, choices=[("", "All statuses")] + ContentItem.STATUSES),
                                      "type": forms.ChoiceField(required=False, choices=[("", "All types")] + ContentItem._meta.get_field("content_type").choices)})
    if f.is_valid():
        d = f.cleaned_data
        if d["q"]:
            qs = qs.filter(title__icontains=d["q"]) | qs.filter(campaign__name__icontains=d["q"])
        if d["platform"]:
            qs = qs.filter(platform=d["platform"])
        if d["status"]:
            qs = qs.filter(status=d["status"])
        if d["type"]:
            qs = qs.filter(content_type=d["type"])

    def row(c):
        return [cell(c.title, f"/marketing/content/{c.pk}/"), cell(c.get_platform_display()), cell(c.get_content_type_display()), cell(str(c.campaign) if c.campaign else "-"),
                cell(c.get_status_display() + (f" · {c.awaiting_label}" if c.status == "IN_REVIEW" else ""), badge=c.status), cell(str(c.created_by) if c.created_by else "-"),
                cell(f"{c.planned_date:%d %b %Y}" if c.planned_date else "-")]

    acts = [action("New content", "/marketing/content/new/", "btn-primary", "plus-circle")] if request.user.role in R.MARKETING_CREATORS else []
    return render_table(request, title="Social media content", subtitle="Posts, reels and videos for Instagram, Facebook, LinkedIn and YouTube. Nothing is published without the full approval chain.",
                        columns=["Title", "Platform", "Type", "Campaign", "Status", "Created by", "Planned"], qs=qs.order_by("-created_at"), row=row, filter_form=f, actions=acts, empty="No content yet.")


def _store_files(item, user, creatives, documents):
    for f in creatives or []:
        uploads.store(f, user, content=item, is_creative=True)
    for f in documents or []:
        uploads.store(f, user, content=item, is_creative=False)


@creator_only
def content_new(request):
    form = ContentForm(request.POST or None, request.FILES or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        platforms = [c for c, _ in PLATFORMS if c in form.cleaned_data["platforms"]]  # keeps the fixed platform order
        made = []
        with transaction.atomic():
            for code in platforms:
                item = form.save(commit=False) if not made else ContentItem(**{f: getattr(made[0], f) for f in ("title", "content_type", "campaign", "caption", "hashtags", "description", "target_audience", "planned_date", "assigned_to")})
                item.platform = code
                item.created_by = request.user
                item.assigned_to = item.assigned_to or request.user
                item.save()
                for f in list(form.cleaned_data["creatives"] or []) + list(form.cleaned_data["documents"] or []):
                    f.seek(0)  # the same uploaded file is stored once per platform draft
                _store_files(item, request.user, form.cleaned_data["creatives"], form.cleaned_data["documents"])
                MarketingActivity.objects.create(actor=request.user, verb="CREATED", text=f"{request.user} created '{item}' for {item.get_platform_display()}", url=f"/marketing/content/{item.pk}/", content=item)
                log_audit("MARKETING_CONTENT_CREATED", request=request, obj=item, new={"platform": item.platform, "type": item.content_type})
                made.append(item)
        if len(made) == 1:
            messages.success(request, "Draft saved. Submit it for approval when it is ready.")
            return redirect("marketing:content_detail", pk=made[0].pk)
        messages.success(request, f"{len(made)} drafts saved ({', '.join(i.get_platform_display() for i in made)}). Each one is approved and published separately - open each and submit it for approval.")
        return redirect("marketing:content_list")
    return form_page(request, form, title="New social media content", submit="Save draft", multipart=True, breadcrumbs=[("Content", "/marketing/content/")], cancel_url="/marketing/content/",
                     help_text="Save as a draft first, then submit for approval: Team Lead → Marketing Team Lead → Manager → Founder. Tick more than one platform to create a draft for each.")


@viewer
def content_detail(request, pk):
    item = access.get_content_or_403(request.user, pk)
    user = request.user
    rounds = {}
    for s in item.approval_steps.select_related("acted_by", "designated"):
        rounds.setdefault(s.round, []).append(s)
    current = rounds.get(item.approval_round, [])
    history = [(r, st) for r, st in sorted(rounds.items(), reverse=True) if r != item.approval_round]
    my_step = workflow.can_decide(user, item)
    fully = item.is_fully_approved()
    can_pub = access.can_publish(user) and fully
    return render(request, "marketing/content_detail.html", {
        "item": item, "title": item.title, "breadcrumbs": [("Content", "/marketing/content/")], "files": item.files.select_related("uploaded_by"), "current_steps": current, "history": history,
        "my_step": my_step, "decision_form": DecisionForm(), "can_edit": access.can_edit_content(user, item), "can_delete": access.can_delete_content(user, item),
        "can_submit": user.pk == item.created_by_id and item.status in (ContentItem.DRAFT, ContentItem.REVISION, ContentItem.REJECTED), "attach_form": AttachForm(),
        "records": item.publishing.select_related("published_by"), "fully_approved": fully, "can_publish": can_pub, "schedule_form": ScheduleForm(), "published_form": PublishedForm(), "failed_form": FailedForm(),
        "integration": publishers.integration_status(item.platform), "activities": MarketingActivity.objects.filter(content=item).select_related("actor")[:15],
        "frozen": item.status in ContentItem.FROZEN, "stages": STAGES})


@creator_only
def content_edit(request, pk):
    item = access.get_content_or_403(request.user, pk)
    access.require(access.can_edit_content(request.user, item))
    was = item.status
    form = ContentForm(request.POST or None, request.FILES or None, instance=item, user=request.user)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            obj = form.save(commit=False)
            _store_files(obj, request.user, form.cleaned_data["creatives"], form.cleaned_data["documents"])
            obj.save()  # the model compares the fingerprint with the submitted one and cancels approvals if frozen content changed
            log_audit("MARKETING_CONTENT_EDITED", request=request, obj=obj, previous={"status": was})
        if obj.status == ContentItem.DRAFT and was in ContentItem.FROZEN:
            messages.warning(request, "You changed content that was already in approval/approved: all earlier approvals were cancelled. Submit it again.")
        else:
            messages.success(request, "Saved.")
        return redirect("marketing:content_detail", pk=item.pk)
    warn = "This content is in approval / approved / scheduled. Any change cancels every approval and it must be approved again." if item.status in ContentItem.FROZEN else ""
    return form_page(request, form, title=f"Edit - {item.title}", multipart=True, breadcrumbs=[("Content", "/marketing/content/"), (item.title, f"/marketing/content/{item.pk}/")],
                     cancel_url=f"/marketing/content/{item.pk}/", help_text=warn)


@viewer
@require_POST
def content_submit(request, pk):
    item = access.get_content_or_403(request.user, pk)
    try:
        workflow.submit(item, request.user)
        messages.success(request, "Submitted. The Team Lead has been notified.")
    except workflow.WorkflowError as e:
        _friendly(request, e)
    return redirect("marketing:content_detail", pk=pk)


@viewer
@require_POST
def content_decide(request, pk, step_pk):
    item = access.get_content_or_403(request.user, pk)
    step = get_object_or_404(ApprovalStep, pk=step_pk, content=item)
    decision = {"approve": "APPROVE", "revision": "REVISION", "reject": "REJECT"}.get(request.POST.get("decision"))
    if not decision:
        raise PermissionDenied
    try:
        workflow.decide(step.pk, request.user, decision, request.POST.get("comment", ""))
        messages.success(request, {"APPROVE": "Approved.", "REVISION": "Sent back for revision.", "REJECT": "Rejected - the creator has your feedback."}[decision])
    except workflow.WorkflowError as e:
        _friendly(request, e)
    return redirect("marketing:content_detail", pk=pk)


@viewer
@require_POST
def content_files(request, pk):
    item = access.get_content_or_403(request.user, pk)
    access.require(access.can_edit_content(request.user, item))
    form = AttachForm(request.POST, request.FILES)
    if form.is_valid():
        with transaction.atomic():
            _store_files(item, request.user, form.cleaned_data["creatives"], form.cleaned_data["documents"])
            item.save()  # adding a creative to frozen content cancels its approvals
        messages.success(request, "Files added." if item.status != ContentItem.DRAFT or item.approval_round == 0 else "Files added - approvals were cancelled, submit again.")
    else:
        messages.error(request, "; ".join(str(e) for errs in form.errors.values() for e in errs))
    return redirect("marketing:content_detail", pk=pk)


@viewer
@require_POST
def file_remove(request, pk, file_pk):
    item = access.get_content_or_403(request.user, pk)
    access.require(access.can_edit_content(request.user, item))
    mf = get_object_or_404(MarketingFile, pk=file_pk, content=item)
    with transaction.atomic():
        log_audit("MARKETING_FILE_REMOVED", request=request, obj=item, previous={"file": mf.original_name})
        mf.delete()
        item.save()  # removing a creative from frozen content cancels approvals
    messages.success(request, "File removed.")
    return redirect("marketing:content_detail", pk=pk)


@viewer
@require_POST
def content_delete(request, pk):
    item = access.get_content_or_403(request.user, pk)
    access.require(access.can_delete_content(request.user, item))
    log_audit("MARKETING_CONTENT_DELETED", request=request, obj=item, previous={"title": item.title, "status": item.status})
    try:
        item.delete()
    except PermissionDenied as e:
        _friendly(request, e)
        return redirect("marketing:content_detail", pk=pk)
    messages.success(request, "Content deleted.")
    return redirect("marketing:content_list")


# ================================================================== files (protected, with Range support for video)
def _range_stream(f, start, length, chunk=64 * 1024):
    f.seek(start)
    left = length
    while left > 0:
        data = f.read(min(chunk, left))
        if not data:
            break
        left -= len(data)
        yield data
    f.close()


def serve_file(request, mf):
    inline = mf.kind in (MarketingFile.IMAGE, MarketingFile.VIDEO)
    f = mf.file.open("rb")
    rng = request.headers.get("Range", "")
    if rng.startswith("bytes=") and mf.kind == MarketingFile.VIDEO:
        try:
            a, b = rng[6:].split("-", 1)
            size = mf.size
            start = int(a) if a else max(size - int(b), 0)
            end = min(int(b), size - 1) if (a and b) else size - 1
            if start > end or start >= size:
                raise ValueError
            resp = StreamingHttpResponse(_range_stream(f, start, end - start + 1), status=206, content_type=mf.content_type)
            resp["Content-Range"] = f"bytes {start}-{end}/{size}"
            resp["Content-Length"] = str(end - start + 1)
        except (ValueError, TypeError):
            f.close()
            resp = StreamingHttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{mf.size}"
            return resp
    else:
        resp = FileResponse(f, content_type=mf.content_type)
    resp["Accept-Ranges"] = "bytes"
    resp["Content-Disposition"] = content_disposition_header(not inline, mf.original_name)
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


@viewer
def file_view(request, pk):
    mf = get_object_or_404(MarketingFile, pk=pk)
    if mf.content_id:
        access.get_content_or_403(request.user, mf.content_id)
    elif mf.library_category:
        pass  # the asset library is open to every marketing role
    elif mf.campaign_id:
        access.get_campaign_or_403(request.user, mf.campaign_id)
    else:
        raise PermissionDenied
    return serve_file(request, mf)


# ================================================================== approval management dashboard
@viewer
def approvals(request):
    user = request.user
    if user.role not in (R.TEAM_LEAD, R.MARKETING_LEAD, R.MANAGER, R.FOUNDER):
        raise PermissionDenied
    pending = workflow.pending_for(user)
    pipeline = [c for c in list(access.visible_content(user).filter(status=ContentItem.IN_REVIEW).order_by("submitted_at")[:40])]
    camp_pipeline = list(access.visible_campaigns(user).filter(status=Campaign.IN_REVIEW)[:20])
    mine = ApprovalStep.objects.filter(acted_by=user).select_related("content", "campaign").order_by("-acted_at")[:20]
    from .models import MarketingSettings

    hours = MarketingSettings.load().approval_reminder_hours
    now = timezone.now()
    delayed = [s for s, st in pending if st.activated_at and (now - st.activated_at).total_seconds() / 3600 >= hours]
    return render(request, "marketing/approvals.html", {"title": "Approval management", "pending": pending, "pipeline": pipeline, "camp_pipeline": camp_pipeline, "mine": mine, "delayed": delayed, "hours": hours,
                                                       "stage_labels": dict(STAGES)})


# ================================================================== calendar & publishing
@viewer
def calendar_view(request):
    try:
        y, m = (int(x) for x in (request.GET.get("month") or "").split("-"))
        date(y, m, 1)
    except ValueError:
        y, m = today().year, today().month
    first = date(y, m, 1)
    last = date(y, m, calendar.monthrange(y, m)[1])
    visible = access.visible_content(request.user)
    planned = visible.filter(planned_date__gte=first, planned_date__lte=last)
    sched = PublishingRecord.objects.filter(content__in=visible, scheduled_for__date__gte=first, scheduled_for__date__lte=last).exclude(status="CANCELLED").select_related("content")
    by_day = {}
    for c in planned:
        by_day.setdefault(c.planned_date, []).append({"title": c.title, "url": f"/marketing/content/{c.pk}/", "platform": c.platform, "status": c.status, "kind": "planned"})
    for r in sched:
        by_day.setdefault(timezone.localtime(r.scheduled_for).date(), []).append({"title": r.content.title, "url": f"/marketing/content/{r.content_id}/", "platform": r.platform, "status": r.status,
                                                                                    "kind": "scheduled", "time": timezone.localtime(r.scheduled_for).strftime("%I:%M %p")})
    cells = [{"date": None}] * first.weekday()
    for n in range(1, last.day + 1):
        d = date(y, m, n)
        cells.append({"date": d, "items": by_day.get(d, []), "today": d == today()})
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    ny, nm = (y, m + 1) if m < 12 else (y + 1, 1)
    return render(request, "marketing/calendar.html", {"title": "Content calendar", "cells": cells, "month_label": f"{calendar.month_name[m]} {y}", "prev": f"{py}-{pm:02d}", "next": f"{ny}-{nm:02d}",
                                                      "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]})


@viewer
def publishing_page(request):
    visible = access.visible_content(request.user)
    ready = visible.filter(status=ContentItem.APPROVED).order_by("planned_date")
    records = PublishingRecord.objects.filter(content__in=visible).select_related("content", "published_by").order_by("-scheduled_for")
    st = request.GET.get("status")
    if st in dict(PublishingRecord.STATUSES):
        records = records.filter(status=st)
    from core.utils import paginate

    page = paginate(request, records, 20)
    return render(request, "marketing/publishing.html", {"title": "Publishing", "ready": ready[:30], "page_obj": page, "records": list(page.object_list), "status": st or "",
                                                        "statuses": PublishingRecord.STATUSES, "integrations": [(label, publishers.integration_status(code)) for code, label in ContentItem._meta.get_field("platform").choices],
                                                        "can_publish": access.can_publish(request.user)})


def _pub_action(request, fn, *args, ok="Done.", back=None):
    try:
        fn(*args)
        messages.success(request, ok)
    except (publishing.PublishError, ApprovalRequired, PermissionDenied) as e:
        _friendly(request, e)
    return redirect(back or "marketing:publishing")


@viewer
@require_POST
def publish_schedule(request, pk):
    item = access.get_content_or_403(request.user, pk)
    form = ScheduleForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a valid date and time.")
        return redirect("marketing:content_detail", pk=pk)
    when = timezone.make_aware(form.cleaned_data["when"]) if timezone.is_naive(form.cleaned_data["when"]) else form.cleaned_data["when"]
    return _pub_action(request, publishing.schedule, item.pk, request.user, when, ok="Scheduled. It is now in the publishing queue.", back=f"/marketing/content/{pk}/")


@viewer
@require_POST
def publish_reschedule(request, rec_pk):
    rec = get_object_or_404(PublishingRecord.objects.select_related("content"), pk=rec_pk)
    access.get_content_or_403(request.user, rec.content_id)
    form = ScheduleForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a valid date and time.")
        return redirect("marketing:content_detail", pk=rec.content_id)
    when = timezone.make_aware(form.cleaned_data["when"]) if timezone.is_naive(form.cleaned_data["when"]) else form.cleaned_data["when"]
    return _pub_action(request, publishing.reschedule, rec.pk, request.user, when, ok="Rescheduled.", back=f"/marketing/content/{rec.content_id}/")


@viewer
@require_POST
def publish_done(request, rec_pk):
    rec = get_object_or_404(PublishingRecord.objects.select_related("content"), pk=rec_pk)
    access.get_content_or_403(request.user, rec.content_id)
    form = PublishedForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "Enter the published URL or upload proof.")
        return redirect("marketing:content_detail", pk=rec.content_id)
    proof = None
    files = form.cleaned_data["proof"]
    if files:
        if not access.can_publish(request.user):
            raise PermissionDenied
        proof = uploads.store(files[0], request.user, content=rec.content, is_creative=False, title="Publishing proof")
    return _pub_action(request, publishing.mark_published, rec.pk, request.user, form.cleaned_data["published_url"], proof, ok="Recorded as published (manual).", back=f"/marketing/content/{rec.content_id}/")


@viewer
@require_POST
def publish_failed(request, rec_pk):
    rec = get_object_or_404(PublishingRecord.objects.select_related("content"), pk=rec_pk)
    access.get_content_or_403(request.user, rec.content_id)
    form = FailedForm(request.POST)
    reason = form.cleaned_data["reason"] if form.is_valid() else ""
    return _pub_action(request, publishing.mark_failed, rec.pk, request.user, reason, ok="Marked as failed. You can reschedule it.", back=f"/marketing/content/{rec.content_id}/")


@viewer
@require_POST
def publish_cancel(request, rec_pk):
    rec = get_object_or_404(PublishingRecord.objects.select_related("content"), pk=rec_pk)
    access.get_content_or_403(request.user, rec.content_id)
    return _pub_action(request, publishing.cancel, rec.pk, request.user, ok="Schedule cancelled.", back=f"/marketing/content/{rec.content_id}/")